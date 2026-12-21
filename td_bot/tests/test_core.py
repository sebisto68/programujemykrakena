import os, sys, json, multiprocessing, time
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import pytest
from td_bot import config as C, risk, state as S, strategy
from td_bot.lock import InstanceLock, AlreadyRunning
from td_bot.broker import LiveBroker, make_cid


def cfg():
    return C.Config()


# ---------- sizing ----------
def test_risk_per_trade_is_1pct_of_allocation():
    c = cfg(); sz = risk.size_position(c, 100.0, 0.05, 0.0)
    assert abs(sz["risk"] - 2.5) < 1e-9 and abs(sz["notional"] - 50.0) < 1e-9


def test_notional_cap_150():
    c = cfg(); sz = risk.size_position(c, 100.0, 0.005, 0.0)
    assert sz["notional"] <= 150.0 and sz["risk"] <= 2.5


def test_total_leverage_cap():
    c = cfg(); sz = risk.size_position(c, 100.0, 0.005, 700.0)
    assert sz["notional"] <= 50.0 + 1e-9
    assert risk.size_position(c, 100.0, 0.005, 750.0) is None


def test_round_down_never_inflates():
    c = cfg(); sz = risk.size_position(c, 100.0, 0.05, 0.0, amount_step=0.3)
    assert sz["qty"] == pytest.approx(0.3) and sz["notional"] <= 50.0


def test_min_size_above_risk_skips():
    c = cfg()
    # min 1 contract @ 1000 with 5% stop = 50 USD risk > 2.5 -> skip
    assert risk.size_position(c, 1000.0, 0.05, 0.0, amount_step=1, amount_min=1) is None


def test_min_size_within_risk_used():
    c = cfg()
    sz = risk.size_position(c, 10.0, 0.05, 0.0, amount_step=1, amount_min=4)
    assert sz["qty"] == 5 and sz["risk"] <= 2.5
    assert risk.size_position(c, 10.0, 0.05, 0.0, amount_step=1, amount_min=6) is None


def test_tiny_stop_skipped():
    assert risk.size_position(cfg(), 100.0, 0.001, 0.0) is None


def test_env_caps_cannot_exceed_hard_limits(monkeypatch, tmp_path):
    monkeypatch.setenv("TD_ALLOCATION_USD", "5000"); monkeypatch.setenv("TD_RISK_PCT", "0.05")
    monkeypatch.setenv("TD_MAX_POSITIONS", "9"); monkeypatch.setenv("TD_LEVERAGE_MAX", "10"); monkeypatch.setenv("TD_NOTIONAL_CAP_USD", "999")
    c = C.from_env(str(tmp_path))
    assert (c.allocation_usd, c.risk_per_trade_pct, c.max_positions, c.leverage_max, c.notional_cap_usd) == (250, 0.01, 2, 3, 150)


def test_his_symbols_excluded(tmp_path):
    p = tmp_path / "his.env"; p.write_text("API_KEY=x\nSYMBOLS=ETH/USD:USD,ZEC/USD:USD\n")
    assert C.his_symbols_from_env_file(str(p)) == ["ETH", "ZEC"]
    c = cfg(); c.excluded = c.excluded + ["ZEC"]
    assert "ZEC" not in c.tradable() and "ETH" not in c.tradable()


# ---------- risk gates ----------
def test_max_positions_and_duplicates():
    c = cfg(); st = S.load("/nonexistent")
    st["positions"] = {"A/USD:USD": {}, "B/USD:USD": {}}
    assert risk.can_open(c, st, "C/USD:USD", "d") == (False, "max_positions")
    st["positions"] = {"A/USD:USD": {}}
    assert risk.can_open(c, st, "A/USD:USD", "d") == (False, "already_open")


def test_daily_loss_halts_until_next_day():
    c = cfg(); st = S.load("/nonexistent")
    risk.update_risk_flags(c, st, 0.0, "2026-12-15")
    st["realized"] = -7.6
    ev = risk.update_risk_flags(c, st, 0.0, "2026-12-15")
    assert "daily_halt" in ev and risk.can_open(c, st, "X", "2026-12-15")[1] == "daily_loss_halt"
    risk.update_risk_flags(c, st, 0.0, "2026-12-16")
    assert risk.can_open(c, st, "X", "2026-12-16")[0]


def test_kill_switch_at_minus_12pct_is_permanent():
    c = cfg(); st = S.load("/nonexistent")
    st["realized"] = -25.0
    ev = risk.update_risk_flags(c, st, -5.1, "2026-12-15")
    assert "kill_switch" in ev and st["killed"]
    st["realized"] = 100.0
    risk.update_risk_flags(c, st, 0.0, "2026-12-20")
    assert risk.can_open(c, st, "X", "2026-12-20") == (False, "kill_switch")


# ---------- persistence ----------
def test_state_persists_kill_and_halt(tmp_path):
    p = str(tmp_path / "s.json"); st = S.load(p)
    st["killed"] = True; st["halt_day"] = "2026-12-15"; st["realized"] = -31.0
    S.save(p, st); st2 = S.load(p)
    assert st2["killed"] and st2["halt_day"] == "2026-12-15" and st2["realized"] == -31.0
    assert not [f for f in os.listdir(tmp_path) if f.startswith(".state.")]


# ---------- idempotency ----------
class FakeTimeout(Exception):
    pass


class FakeEx:
    def __init__(self, fail_after_send=True):
        self.orders, self.calls, self.fail = [], 0, fail_after_send
    def create_order(self, sym, t, side, qty, px, params):
        self.calls += 1
        self.orders.append({"id": str(self.calls), "clientOrderId": params["clientOrderId"], "info": {"cliOrdId": params["clientOrderId"]}})
        if self.fail and self.calls == 1:
            raise FakeTimeout("timeout after send")
        return self.orders[-1]
    def fetch_open_orders(self, sym):
        return list(self.orders)
    def fetch_my_trades(self, sym, since):
        return []


def test_timeout_does_not_double_order(monkeypatch):
    import td_bot.broker as B
    monkeypatch.setattr(B.time, "sleep", lambda s: None)
    monkeypatch.setattr(B, "_is_retryable", lambda e: True)
    x = FakeEx(); b = LiveBroker(cfg(), x)
    o = b.place("ZEC/USD:USD", "market", "buy", 1, None, {}, "tdb-zec-e-1-in")
    assert x.calls == 1 and o["clientOrderId"] == "tdb-zec-e-1-in"


def test_foreign_cid_refused():
    b = LiveBroker(cfg(), FakeEx(False))
    with pytest.raises(AssertionError):
        b.place("ZEC/USD:USD", "market", "buy", 1, None, {}, "other-123")


def test_own_orders_filter():
    x = FakeEx(False); x.orders = [{"id": "1", "clientOrderId": "tdb-zec-e-1-sl"}, {"id": "2", "clientOrderId": "1737-ETH"}, {"id": "3", "info": {}}]
    b = LiveBroker(cfg(), x)
    assert [o["id"] for o in b.my_open_orders("ZEC/USD:USD")] == ["1"]


def test_cid_prefix():
    assert make_cid("tdb", "ZEC/USD:USD", "e", 5) == "tdb-zec-e-5"


# ---------- lock ----------
def _try_lock(path, q):
    try:
        InstanceLock(path).acquire(); q.put("acquired")
    except AlreadyRunning:
        q.put("blocked")


def test_single_instance_lock(tmp_path):
    p = str(tmp_path / "l.lock"); l = InstanceLock(p).acquire()
    q = multiprocessing.Queue(); pr = multiprocessing.Process(target=_try_lock, args=(p, q)); pr.start(); pr.join(10)
    assert q.get(timeout=5) == "blocked"
    l.release()


# ---------- strategy parity with backtest ----------
def test_signal_matches_backtest_logic():
    bars = [[i, 100, 101, 99, 100, 1] for i in range(250)]
    bars.append([250, 100, 110, 100, 109, 1])
    s = strategy.signal(bars, 20, 200, 14)
    assert s and s["dir"] == 1
    sl, tp, sp = strategy.brackets(100.0, 1, 2.0, 2.0, 3.0)
    assert (sl, tp) == (96.0, 112.0) and sp == pytest.approx(0.04)


# ---------- fetch_tickers NetworkError retry ----------
def test_step_fetch_tickers_retries_and_recovers(monkeypatch, tmp_path):
    from ccxt.base.errors import NetworkError
    from td_bot import main as M
    from td_bot.broker import PaperBroker

    c = cfg()
    c.log_dir = str(tmp_path)
    c.state_dir = str(tmp_path)

    class FlakyEx:
        markets = {"ZEC/USD:USD": {"active": True, "swap": True}}
        def __init__(self):
            self.calls = 0
        def fetch_tickers(self, syms):
            self.calls += 1
            if self.calls <= 3:
                raise NetworkError(f"transient timeout #{self.calls}")
            return {"ZEC/USD:USD": {"last": 50.0}}
        def fetch_ohlcv(self, *a, **kw):
            return []

    sleeps = []
    monkeypatch.setattr(M.time, "sleep", lambda s: sleeps.append(s))

    ex = FlakyEx()
    bot = M.Bot(c, ex, PaperBroker(c), str(tmp_path / "state.json"))
    now_ms = 1_700_000_000_000
    bot.step(now_ms=now_ms)

    assert ex.calls == 4
    assert sleeps == [1, 2, 4]
    assert bot.st.get("heartbeat") is not None


def test_step_fetch_tickers_exhausted_skips_iteration_with_warning(monkeypatch, tmp_path, caplog):
    import logging
    from ccxt.base.errors import NetworkError
    from td_bot import main as M
    from td_bot.broker import PaperBroker

    c = cfg()
    c.log_dir = str(tmp_path)
    c.state_dir = str(tmp_path)

    class BrokenEx:
        markets = {"ZEC/USD:USD": {"active": True, "swap": True}}
        def __init__(self):
            self.calls = 0
        def fetch_tickers(self, syms):
            self.calls += 1
            raise NetworkError("connection reset")

    sleeps = []
    monkeypatch.setattr(M.time, "sleep", lambda s: sleeps.append(s))

    ex = BrokenEx()
    bot = M.Bot(c, ex, PaperBroker(c), str(tmp_path / "state.json"))
    with caplog.at_level(logging.WARNING, logger="tdbot"):
        bot.step(now_ms=1_700_000_000_000)

    assert ex.calls == 4
    assert sleeps == [1, 2, 4]
    assert bot.st.get("heartbeat") is None
    assert any(r.levelno == logging.WARNING and "skipping iteration" in r.message for r in caplog.records)
