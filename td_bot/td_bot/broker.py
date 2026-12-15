"""Brokers: PaperBroker (simulated) and LiveBroker (Kraken Futures via ccxt).
LiveBroker rules: only its own symbols, only orders whose clientOrderId starts with the td prefix,
never cancel_all / close_all on the account, idempotent order placement."""
import time, logging

log = logging.getLogger("tdbot")


def make_cid(prefix, symbol, kind, ts_ms=None):
    base = symbol.split("/")[0].lower()
    return f"{prefix}-{base}-{kind}-{int(ts_ms or time.time()*1000)}"


def _cid_of(o):
    info = o.get("info") or {}
    return o.get("clientOrderId") or info.get("cliOrdId") or info.get("cli_ord_id") or ""


class PaperBroker:
    live = False

    def __init__(self, cfg):
        self.cfg = cfg

    def open(self, symbol, d, qty, price, sl, tp, cid):
        fill = price * (1 + d * self.cfg.slippage)
        fee = self.cfg.taker_fee * fill * qty
        return {"fill": fill, "fee": fee, "sl_id": cid + "-sl", "tp_id": cid + "-tp", "qty": qty}

    def check_exit(self, pos, last):
        d = pos["dir"]
        if (d == 1 and last <= pos["sl"]) or (d == -1 and last >= pos["sl"]):
            px = last * (1 - d * self.cfg.slippage)
            return px, "sl", self.cfg.taker_fee
        if (d == 1 and last >= pos["tp"]) or (d == -1 and last <= pos["tp"]):
            return pos["tp"], "tp", self.cfg.maker_fee
        return None


class LiveBroker:
    live = True

    def __init__(self, cfg, exchange):
        self.cfg, self.x = cfg, exchange

    # --- idempotent order placement -------------------------------------
    def find_by_cid(self, symbol, cid):
        try:
            for o in self.x.fetch_open_orders(symbol) or []:
                if _cid_of(o) == cid:
                    return o
        except Exception as e:
            log.warning("find_by_cid open orders failed: %s", e)
        try:
            for t in self.x.fetch_my_trades(symbol, int(time.time()*1000) - 3600_000) or []:
                info = t.get("info") or {}
                if info.get("cliOrdId") == cid or t.get("clientOrderId") == cid:
                    return {"id": t.get("order"), "status": "filled", "clientOrderId": cid}
        except Exception as e:
            log.warning("find_by_cid trades failed: %s", e)
        return None

    def place(self, symbol, type_, side, qty, price, params, cid, retries=2):
        assert cid.startswith(self.cfg.order_prefix + "-"), "foreign cid"
        params = dict(params or {}); params["clientOrderId"] = cid
        last_err = None
        for attempt in range(retries + 1):
            try:
                return self.x.create_order(symbol, type_, side, qty, price, params)
            except Exception as e:  # network/timeout -> check before retry
                last_err = e
                log.warning("order %s attempt %d failed: %s", cid, attempt + 1, type(e).__name__)
                time.sleep(1.5)
                found = self.find_by_cid(symbol, cid)
                if found:
                    log.info("order %s found on exchange after error -> not retrying", cid)
                    return found
                if not _is_retryable(e):
                    break
        raise last_err

    def open(self, symbol, d, qty, price, sl, tp, cid):
        side = "buy" if d == 1 else "sell"
        close_side = "sell" if d == 1 else "buy"
        o = self.place(symbol, "market", side, qty, None, {}, cid + "-in")
        fill = float(o.get("average") or o.get("price") or price)
        try:
            slo = self.place(symbol, "market", close_side, qty, None, {"stopLossPrice": self.x.price_to_precision(symbol, sl), "reduceOnly": True}, cid + "-sl")
        except Exception as e:
            log.error("SL placement FAILED for %s: %s -> closing immediately", symbol, e)
            self.place(symbol, "market", close_side, qty, None, {"reduceOnly": True}, cid + "-xx")
            raise RuntimeError("sl_failed_position_closed")
        tp_id = None
        try:
            tpo = self.place(symbol, "market", close_side, qty, None, {"takeProfitPrice": self.x.price_to_precision(symbol, tp), "reduceOnly": True}, cid + "-tp")
            tp_id = tpo.get("id")
        except Exception as e:
            log.error("TP placement failed for %s: %s (SL is in place)", symbol, e)
        fee = self.cfg.taker_fee * fill * qty
        return {"fill": fill, "fee": fee, "sl_id": slo.get("id"), "tp_id": tp_id, "qty": qty}

    def my_open_orders(self, symbol):
        return [o for o in (self.x.fetch_open_orders(symbol) or []) if _cid_of(o).startswith(self.cfg.order_prefix + "-")]

    def position_size(self, symbol):
        for p in self.x.fetch_positions([symbol]) or []:
            if p.get("symbol") == symbol:
                return float(p.get("contracts") or 0)
        return 0.0

    def cancel_own(self, symbol):
        """Cancel ONLY td-bot orders on ONE symbol (e.g. leftover TP after SL hit)."""
        for o in self.my_open_orders(symbol):
            try:
                self.x.cancel_order(o["id"], symbol)
            except Exception as e:
                log.warning("cancel %s failed: %s", o.get("id"), e)


def _is_retryable(e):
    try:
        import ccxt
        return isinstance(e, (ccxt.NetworkError, ccxt.RequestTimeout)) and not isinstance(e, ccxt.InvalidOrder)
    except Exception:
        return False
