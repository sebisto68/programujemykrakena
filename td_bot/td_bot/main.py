"""td-bot main loop. Default mode is PAPER (shadow): real market data, simulated orders.
LIVE requires TD_MODE=live AND TD_LIVE_CONFIRM=NO_INTERFERENCE_FIX_DEPLOYED (owner's bot must
stop adopting foreign positions first - see docs/INTERFERENCE.md)."""
import json, logging, os, sys, time, datetime as dt
from logging.handlers import RotatingFileHandler
try:
    from ccxt.base.errors import NetworkError as CcxtNetworkError
except Exception:  # pragma: no cover - fallback when ccxt is absent
    class CcxtNetworkError(Exception):
        pass
from . import config as C, risk, state as S, strategy
from .broker import PaperBroker, LiveBroker, make_cid
from .lock import InstanceLock, AlreadyRunning

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
log = logging.getLogger("tdbot")
TF_MS = 4 * 3600 * 1000
FETCH_TICKERS_BACKOFF_SEC = (1, 2, 4)


def setup_logging(cfg):
    os.makedirs(cfg.log_dir, exist_ok=True)
    h = RotatingFileHandler(os.path.join(cfg.log_dir, "tdbot.log"), maxBytes=5_000_000, backupCount=5)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    h.setFormatter(fmt); log.addHandler(h)
    sh = logging.StreamHandler(sys.stdout); sh.setFormatter(fmt); log.addHandler(sh)
    log.setLevel(logging.INFO)


def utc_day(ts=None):
    return dt.datetime.fromtimestamp(ts or time.time(), dt.timezone.utc).strftime("%Y-%m-%d")


def journal(cfg, rec):
    rec["at"] = dt.datetime.now(dt.timezone.utc).isoformat()
    with open(os.path.join(cfg.log_dir, "trades.jsonl"), "a") as fh:
        fh.write(json.dumps(rec) + "\n")


class Bot:
    def __init__(self, cfg, exchange, broker, state_path):
        self.cfg, self.x, self.broker, self.state_path = cfg, exchange, broker, state_path
        self.st = S.load(state_path)
        if not self.st.get("started_at"):
            self.st["started_at"] = dt.datetime.now(dt.timezone.utc).isoformat()
        self.symbols = {}
        for base in cfg.tradable():
            sym = f"{base}/USD:USD"
            m = exchange.markets.get(sym)
            if m and m.get("active", True) and m.get("swap"):
                self.symbols[base] = sym
        log.info("mode=%s symbols=%s excluded=%s alloc=%.0f risk=%.2f", cfg.mode, list(self.symbols), cfg.excluded, cfg.allocation_usd, cfg.risk_usd)

    def save(self):
        S.save(self.state_path, self.st)

    def unrealized(self, prices):
        u = 0.0
        for sym, p in self.st["positions"].items():
            last = prices.get(sym)
            if last:
                u += p["dir"] * (last - p["entry"]) * p["qty"] * p.get("cs", 1.0)
        return u

    def open_notional(self):
        return sum(p["notional"] for p in self.st["positions"].values())

    def close_paper(self, sym, px, how, fee_r):
        p = self.st["positions"].pop(sym)
        gross = p["dir"] * (px - p["entry"]) * p["qty"] * p.get("cs", 1.0)
        fee = p["fee_in"] + fee_r * px * p["qty"] * p.get("cs", 1.0)
        net = gross - fee
        self.st["realized"] += net; self.st["fees"] += fee; self.st["trades"] += 1
        self.st["wins"] += 1 if net > 0 else 0
        journal(self.cfg, {"ev": "close", "mode": self.cfg.mode, "sym": sym, "how": how, "exit": px, "gross": round(gross, 4), "fee": round(fee, 4), "net": round(net, 4), "realized": round(self.st["realized"], 4)})
        log.info("CLOSE %s %s @%.6g net=%.2f realized=%.2f", sym, how, px, net, self.st["realized"])

    def sync_live(self, prices):
        """Live: a position is closed when the exchange shows zero size; then cancel only our own leftovers."""
        for sym in list(self.st["positions"]):
            try:
                if self.broker.position_size(sym) == 0:
                    last = prices.get(sym) or self.st["positions"][sym]["entry"]
                    p = self.st["positions"][sym]
                    how = "tp" if p["dir"] * (last - p["entry"]) > 0 else "sl"
                    self.close_paper(sym, p["tp"] if how == "tp" else p["sl"], how, self.cfg.maker_fee if how == "tp" else self.cfg.taker_fee)
                    self.broker.cancel_own(sym)
            except Exception as e:
                log.warning("sync %s failed: %s", sym, e)

    def _fetch_tickers_with_retry(self, syms):
        attempts = len(FETCH_TICKERS_BACKOFF_SEC) + 1
        for attempt in range(attempts):
            try:
                return self.x.fetch_tickers(syms)
            except CcxtNetworkError as e:
                if attempt < len(FETCH_TICKERS_BACKOFF_SEC):
                    delay = FETCH_TICKERS_BACKOFF_SEC[attempt]
                    log.warning(
                        "fetch_tickers NetworkError (attempt %d/%d, retry in %ds): %s",
                        attempt + 1, attempts, delay, e,
                    )
                    time.sleep(delay)
                else:
                    log.warning(
                        "fetch_tickers failed after %d retries (skipping iteration): %s",
                        len(FETCH_TICKERS_BACKOFF_SEC), e,
                    )
                    return None

    def step(self, now_ms=None):
        now_ms = now_ms or int(time.time() * 1000)
        syms = list(self.symbols.values())
        tick = self._fetch_tickers_with_retry(syms)
        if tick is None:
            return
        prices = {s: float(t.get("last") or t.get("close") or 0) for s, t in tick.items() if (t.get("last") or t.get("close"))}
        # exits
        if self.broker.live:
            self.sync_live(prices)
        else:
            for sym in list(self.st["positions"]):
                if sym in prices:
                    r = self.broker.check_exit(self.st["positions"][sym], prices[sym])
                    if r:
                        self.close_paper(sym, *r)
        ev = risk.update_risk_flags(self.cfg, self.st, self.unrealized(prices), utc_day(now_ms / 1000))
        for e in ev:
            if e != "new_day":
                log.critical("RISK EVENT %s own_equity=%.2f", e, self.st["own_equity"]); journal(self.cfg, {"ev": e, "own_equity": self.st["own_equity"]})
        # entries at 4h bar close
        last_closed_start = (now_ms // TF_MS) * TF_MS - TF_MS
        for base, sym in self.symbols.items():
            if self.st["last_bar_ts"].get(sym, 0) >= last_closed_start:
                continue
            if now_ms - (last_closed_start + TF_MS) < 30_000:
                continue  # give the exchange 30 s to finalise the candle
            try:
                bars = self.x.fetch_ohlcv(sym, self.cfg.timeframe, since=now_ms - 1200 * TF_MS, limit=1200)
            except Exception as e:
                log.warning("ohlcv %s failed: %s", sym, e); continue
            bars = [b for b in bars if b[0] + TF_MS <= now_ms]
            if not bars or bars[-1][0] < last_closed_start:
                continue
            self.st["last_bar_ts"][sym] = bars[-1][0]
            if now_ms - (bars[-1][0] + TF_MS) > 15 * 60_000:
                continue  # stale bar (e.g. after a restart): backtest enters at the next open only
            sig = strategy.signal(bars, self.cfg.donchian_n, self.cfg.ema_n, self.cfg.atr_n)
            if not sig:
                continue
            ok, why = risk.can_open(self.cfg, self.st, sym, utc_day(now_ms / 1000))
            journal(self.cfg, {"ev": "signal", "sym": sym, "dir": sig["dir"], "close": sig["close"], "atr": sig["atr"], "taken": ok, "why": why})
            if not ok:
                continue
            self.try_open(sym, sig, prices.get(sym) or sig["close"])
        self.st["heartbeat"] = dt.datetime.now(dt.timezone.utc).isoformat()
        self.st["prices_unrealized"] = round(self.unrealized(prices), 4)
        self.save()

    def try_open(self, sym, sig, price):
        d = sig["dir"]
        sl, tp, stop_pct = strategy.brackets(price, d, sig["atr"], self.cfg.k_sl, self.cfg.tp_r)
        m = self.x.markets[sym]
        step = (m.get("precision") or {}).get("amount") or 0.0
        amin = ((m.get("limits") or {}).get("amount") or {}).get("min") or 0.0
        cs = float(m.get("contractSize") or 1.0)
        sz = risk.size_position(self.cfg, price, stop_pct, self.open_notional(), float(step or 0), float(amin or 0), cs)
        if not sz:
            journal(self.cfg, {"ev": "skip", "sym": sym, "why": "size/min/risk", "stop_pct": stop_pct}); return
        cid = make_cid(self.cfg.order_prefix, sym, "e")
        self.st["pending"][sym] = cid; self.save()  # crash-safe marker before sending
        try:
            r = self.broker.open(sym, d, sz["qty"], price, sl, tp, cid)
        except Exception as e:
            log.error("OPEN %s failed: %s", sym, e); journal(self.cfg, {"ev": "open_failed", "sym": sym, "err": str(e)})
            self.st["pending"].pop(sym, None); self.save(); return
        self.st["pending"].pop(sym, None)
        self.st["positions"][sym] = {"dir": d, "entry": r["fill"], "qty": r["qty"], "cs": cs, "sl": sl, "tp": tp,
                                     "notional": sz["notional"], "fee_in": r["fee"], "cid": cid, "sl_id": r["sl_id"], "tp_id": r["tp_id"],
                                     "opened": dt.datetime.now(dt.timezone.utc).isoformat()}
        journal(self.cfg, {"ev": "open", "mode": self.cfg.mode, "sym": sym, "dir": d, "entry": r["fill"], "qty": r["qty"], "sl": sl, "tp": tp, "notional": round(sz["notional"], 2), "risk": round(sz["risk"], 2), "cid": cid})
        log.info("OPEN %s dir=%d @%.6g qty=%s SL=%.6g TP=%.6g notional=%.2f", sym, d, r["fill"], r["qty"], sl, tp, sz["notional"])
        self.save()


def build_exchange(cfg, private):
    import ccxt
    opts = {"enableRateLimit": True, "timeout": 20000}
    if private:
        opts["apiKey"] = os.getenv("KRAKENF_API_KEY") or os.getenv("KRAKEN_FUTURES_API_KEY") or os.getenv("API_KEY") or os.getenv("KRAKEN_API_KEY")
        opts["secret"] = os.getenv("KRAKENF_SECRET") or os.getenv("KRAKEN_FUTURES_API_SECRET") or os.getenv("API_SECRET") or os.getenv("KRAKEN_API_SECRET")
    x = ccxt.krakenfutures(opts)
    x.load_markets()
    return x


def main():
    cfg = C.from_env(BASE)
    setup_logging(cfg)
    lock = InstanceLock(os.path.join(cfg.state_dir, "tdbot.lock"))
    try:
        lock.acquire()
    except AlreadyRunning as e:
        log.error("%s - exiting", e); sys.exit(0)  # exit 0: launchd must NOT respawn a duplicate
    live = cfg.mode == "live"
    if live and cfg.live_confirm != "NO_INTERFERENCE_FIX_DEPLOYED":
        log.critical("TD_MODE=live refused: owner's bot still adopts foreign positions (docs/INTERFERENCE.md). Running PAPER.")
        cfg.mode, live = "paper", False
    x = build_exchange(cfg, private=live)
    broker = LiveBroker(cfg, x) if live else PaperBroker(cfg)
    bot = Bot(cfg, x, broker, os.path.join(cfg.state_dir, f"state_{cfg.mode}.json"))
    log.info("td-bot started pid=%d mode=%s", os.getpid(), cfg.mode)
    stop_file = os.path.join(BASE, "STOP")
    while True:
        if os.path.exists(stop_file):
            log.info("STOP file present -> exiting cleanly (positions/orders untouched)")
            break
        try:
            bot.step()
        except Exception as e:
            log.exception("step failed: %s", e)
        time.sleep(cfg.loop_seconds)
    lock.release()


if __name__ == "__main__":
    main()
