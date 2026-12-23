"""Unit tests for Pakiet 4:
A) External watchdog (LIVE/watchdog.py): bot_status.json & log mtime freshness (NO DB heartbeat),
   startup grace, cooldown, STOP_LOOP, kill-only-target-PID, JSONL alert logging.
B) Native SL sync (LIVE/live_bot_v20.py): entry SL placement + fallback, place-before-cancel
   on BE/trailing, wrong-side-of-market guard, rate-limit & min-delta, emergency fallback,
   reduceOnly + opposite side verification.
"""
import json
import os
import signal
import pytest

import live_bot_v20 as bot
import watchdog as wd


# ===========================================================================
# Part A: Watchdog tests
# ===========================================================================

def _make_wd_cfg(tmp_path, **overrides):
    logs_dir = tmp_path / "logs"
    logs_dir.mkdir(exist_ok=True)
    kwargs = dict(
        work_dir=str(tmp_path),
        status_file=str(tmp_path / "bot_status.json"),
        log_glob=str(logs_dir / "bot_stdout_*.log"),
        pid_file=str(tmp_path / "bot.pid"),
        stop_file=str(tmp_path / "STOP_LOOP"),
        alert_file=str(logs_dir / "watchdog_alerts.jsonl"),
        watchdog_log=str(logs_dir / "watchdog.log"),
        check_interval_sec=60,
        max_stale_sec=600,
        startup_grace_sec=180,
        cooldown_sec=300,
        kill_grace_sec=5,
        process_pattern="live_bot_v20.py",
    )
    kwargs.update(overrides)
    return wd.WatchdogConfig(**kwargs)


def test_watchdog_fresh_status_json_no_kill(tmp_path):
    now = 1_700_000_000.0
    cfg = _make_wd_cfg(tmp_path)
    (tmp_path / "bot.pid").write_text("4242\n")
    os.utime(tmp_path / "bot.pid", (now - 1000, now - 1000))
    (tmp_path / "bot_status.json").write_text(json.dumps({"timestamp": now - 30, "iteration_count": 12}))
    os.utime(tmp_path / "bot_status.json", (now - 30, now - 30))

    kills = []
    w = wd.BotWatchdog(
        cfg,
        now_fn=lambda: now,
        sleep_fn=lambda s: None,
        kill_fn=lambda pid, sig: kills.append((pid, sig)),
        pid_alive_fn=lambda pid: pid == 4242,
        pid_cmdline_fn=lambda pid: "/venv/bin/python /dir/live_bot_v20.py" if pid == 4242 else "",
        find_pids_fn=lambda pat: [4242],
    )
    assert w.check_once() == "healthy"
    assert kills == []
    assert w.last_iteration_count == 12


def test_watchdog_fresh_log_mtime_prevents_false_kill(tmp_path):
    now = 1_700_000_000.0
    cfg = _make_wd_cfg(tmp_path)
    (tmp_path / "bot.pid").write_text("4242\n")
    os.utime(tmp_path / "bot.pid", (now - 1000, now - 1000))
    # Stale status JSON, but fresh stdout log (bot is actively running)
    (tmp_path / "bot_status.json").write_text(json.dumps({"timestamp": now - 1200}))
    os.utime(tmp_path / "bot_status.json", (now - 1200, now - 1200))
    log_file = tmp_path / "logs" / "bot_stdout_20261223.log"
    log_file.write_text("iteration ok\n")
    os.utime(log_file, (now - 45, now - 45))

    kills = []
    w = wd.BotWatchdog(
        cfg,
        now_fn=lambda: now,
        sleep_fn=lambda s: None,
        kill_fn=lambda pid, sig: kills.append((pid, sig)),
        pid_alive_fn=lambda pid: pid == 4242,
        pid_cmdline_fn=lambda pid: "/venv/bin/python /dir/live_bot_v20.py",
        find_pids_fn=lambda pat: [4242],
    )
    assert w.check_once() == "healthy"
    assert kills == []


def test_watchdog_stale_kills_only_target_pid_and_writes_alert(tmp_path):
    clock = [1_700_000_000.0]
    cfg = _make_wd_cfg(tmp_path, kill_grace_sec=3)
    (tmp_path / "bot.pid").write_text("4242\n")
    os.utime(tmp_path / "bot.pid", (clock[0] - 2000, clock[0] - 2000))
    (tmp_path / "bot_status.json").write_text(json.dumps({"timestamp": clock[0] - 750, "iteration_count": 99}))
    os.utime(tmp_path / "bot_status.json", (clock[0] - 750, clock[0] - 750))

    kills = []
    alive = [True]

    def fake_kill(pid, sig):
        kills.append((pid, sig))
        if sig == signal.SIGKILL:
            alive[0] = False

    def fake_sleep(sec):
        clock[0] += sec

    w = wd.BotWatchdog(
        cfg,
        now_fn=lambda: clock[0],
        sleep_fn=fake_sleep,
        kill_fn=fake_kill,
        pid_alive_fn=lambda pid: alive[0] and pid == 4242,
        pid_cmdline_fn=lambda pid: "/venv/bin/python /dir/live_bot_v20.py" if pid == 4242 else "other",
        find_pids_fn=lambda pat: [4242],
    )
    res = w.check_once()
    assert res == "killed:sigkill"
    assert kills == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]

    # Alert file has structured JSONL record
    alerts = [json.loads(line) for line in (tmp_path / "logs" / "watchdog_alerts.jsonl").read_text().splitlines()]
    assert len(alerts) == 1
    assert alerts[0]["event"] == "watchdog_kill"
    assert alerts[0]["pid"] == 4242
    assert alerts[0]["method"] == "sigkill"
    assert alerts[0]["iteration_count"] == 99

    # Immediate re-check is blocked by cooldown
    alive[0] = True
    assert w.check_once() == "cooldown"
    assert len(kills) == 2


def test_watchdog_startup_grace_stop_flag_and_pid_verification(tmp_path):
    now = 1_700_000_000.0
    cfg = _make_wd_cfg(tmp_path, startup_grace_sec=180)
    (tmp_path / "bot.pid").write_text("4242\n")
    os.utime(tmp_path / "bot.pid", (now - 30, now - 30))  # started 30s ago
    (tmp_path / "bot_status.json").write_text(json.dumps({"timestamp": now - 900}))
    os.utime(tmp_path / "bot_status.json", (now - 900, now - 900))

    kills = []
    w = wd.BotWatchdog(
        cfg,
        now_fn=lambda: now,
        sleep_fn=lambda s: None,
        kill_fn=lambda pid, sig: kills.append((pid, sig)),
        pid_alive_fn=lambda pid: pid == 4242,
        pid_cmdline_fn=lambda pid: "/venv/bin/python /dir/live_bot_v20.py",
        find_pids_fn=lambda pat: [4242],
    )
    assert w.check_once() == "startup_grace"
    assert kills == []

    # PID pointing to a non-bot process is never killed
    os.utime(tmp_path / "bot.pid", (now - 1000, now - 1000))
    w_other = wd.BotWatchdog(
        cfg,
        now_fn=lambda: now,
        sleep_fn=lambda s: None,
        kill_fn=lambda pid, sig: kills.append((pid, sig)),
        pid_alive_fn=lambda pid: pid == 4242,
        pid_cmdline_fn=lambda pid: "/usr/bin/ssh-agent",
        find_pids_fn=lambda pat: [],
    )
    assert w_other.check_once() == "no_process"
    assert kills == []

    # STOP_LOOP file keeps watchdog idle
    (tmp_path / "STOP_LOOP").write_text("1\n")
    assert w.check_once() == "stopped_by_flag"
    assert kills == []


# ===========================================================================
# Part B: Native SL Sync tests
# ===========================================================================

def _make_sync_trader(monkeypatch, last_price: float = 100.0):
    tr = bot.Trader.__new__(bot.Trader)
    tr._native_sl_sync_meta = {}
    events = []

    class _MockCCXT:
        def cancel_order(self, oid, sym):
            events.append(("cancel", oid, sym))

    class _MockEx:
        def __init__(self):
            self.x = _MockCCXT()
            self.fail_on_sl = None
            self.counter = 0
        def fetch_last_price(self, sym):
            return last_price
        def try_native_brackets(self, sym, side, size, tp=None, sl=None):
            events.append(("place", sym, side, size, tp, sl))
            if self.fail_on_sl is not None and self.fail_on_sl(sl):
                return (False, "", "")
            self.counter += 1
            return (True, "", f"sl-{self.counter}")

    tr.ex = _MockEx()
    monkeypatch.setattr(bot, "db_log", lambda *a, **kw: None)
    return tr, events


def test_initial_algo_entry_places_bot_sl_and_falls_back_to_emergency(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "EMERGENCY_SL_MULTIPLIER", 2.5)

    # Normal entry: places exact bot SL (not 2.5x emergency SL)
    tr, events = _make_sync_trader(monkeypatch, last_price=50000.0)
    sl_id = tr._place_initial_algo_sl("BTC/USD:USD", "buy", 0.01, fill_price=50000.0, bot_sl=49000.0, last_price=50000.0)
    assert sl_id == "sl-1"
    assert events == [("place", "BTC/USD:USD", "buy", 0.01, None, 49000.0)]

    # Entry failure on bot_sl -> falls back to emergency SL (50000 - 1000*2.5 = 47500)
    tr2, events2 = _make_sync_trader(monkeypatch, last_price=50000.0)
    tr2.ex.fail_on_sl = lambda sl: abs(sl - 49000.0) < 1e-6
    sl_id2 = tr2._place_initial_algo_sl("BTC/USD:USD", "buy", 0.01, fill_price=50000.0, bot_sl=49000.0, last_price=50000.0)
    assert sl_id2 == "sl-1"
    assert [e[5] for e in events2] == [49000.0, 47500.0]

    # Feature flag OFF -> legacy emergency SL only
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", False)
    tr3, events3 = _make_sync_trader(monkeypatch, last_price=50000.0)
    sl_id3 = tr3._place_initial_algo_sl("BTC/USD:USD", "buy", 0.01, fill_price=50000.0, bot_sl=49000.0, last_price=50000.0)
    assert sl_id3 == "sl-1"
    assert [e[5] for e in events3] == [47500.0]


def test_sync_native_sl_place_before_cancel_and_updates_id(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_MIN_INTERVAL_S", 30)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_MIN_DELTA_PCT", 0.0005)

    tr, events = _make_sync_trader(monkeypatch, last_price=102.0)
    op = bot.OpenPos(
        symbol="ETH/USD:USD", side="buy", entry=100.0, size=1.0,
        tp=115.0, sl=100.15, native_brackets=False, native_sl_id="old-sl-1",
    )
    ok = tr.sync_native_sl(op, target_sl=100.15, last_price=102.0, reason="breakeven", force=True)
    assert ok is True
    assert op.native_sl_id == "sl-1"
    # Critical: NEW stop placed BEFORE old stop cancelled
    assert events[0][0] == "place" and events[0][5] == pytest.approx(100.15)
    assert events[1] == ("cancel", "old-sl-1", "ETH/USD:USD")


def test_sync_native_sl_rejects_wrong_side_of_market(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)

    # LONG: target_sl >= last_price must be rejected locally
    tr_long, events_long = _make_sync_trader(monkeypatch, last_price=100.0)
    op_long = bot.OpenPos(
        symbol="BTC/USD:USD", side="buy", entry=100.0, size=0.1,
        tp=110.0, sl=98.0, native_brackets=False, native_sl_id="keep-long-sl",
    )
    assert tr_long.sync_native_sl(op_long, target_sl=100.5, last_price=100.0, reason="trail", force=True) is False
    assert events_long == []
    assert op_long.native_sl_id == "keep-long-sl"

    # SHORT: target_sl <= last_price must be rejected locally
    tr_short, events_short = _make_sync_trader(monkeypatch, last_price=100.0)
    op_short = bot.OpenPos(
        symbol="XRP/USD:USD", side="sell", entry=100.0, size=10.0,
        tp=90.0, sl=102.0, native_brackets=False, native_sl_id="keep-short-sl",
    )
    assert tr_short.sync_native_sl(op_short, target_sl=99.5, last_price=100.0, reason="trail", force=True) is False
    assert events_short == []
    assert op_short.native_sl_id == "keep-short-sl"


def test_sync_native_sl_rate_limit_and_min_delta(monkeypatch):
    now_box = [10_000.0]
    monkeypatch.setattr(bot.time, "time", lambda: now_box[0])
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_MIN_INTERVAL_S", 30)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_MIN_DELTA_PCT", 0.001)  # 0.1%

    tr, events = _make_sync_trader(monkeypatch, last_price=105.0)
    op = bot.OpenPos(
        symbol="SOL/USD:USD", side="buy", entry=100.0, size=2.0,
        tp=120.0, sl=101.0, native_brackets=False, native_sl_id="init-sl",
    )
    # First trailing sync succeeds
    assert tr.sync_native_sl(op, target_sl=101.0, last_price=105.0, reason="trail", force=False) is True
    assert op.native_sl_id == "sl-1"

    # Within 30s -> rate-limited
    now_box[0] += 10.0
    assert tr.sync_native_sl(op, target_sl=102.0, last_price=105.0, reason="trail", force=False) is False

    # After 30s, but delta too small (0.02% < 0.1%) -> skipped
    now_box[0] += 25.0
    assert tr.sync_native_sl(op, target_sl=101.02, last_price=105.0, reason="trail", force=False) is False

    # After 30s and delta >= 0.1% -> succeeds
    assert tr.sync_native_sl(op, target_sl=102.0, last_price=105.0, reason="trail", force=False) is True
    assert op.native_sl_id == "sl-2"


def test_sync_native_sl_failure_preserves_old_stop_or_falls_back_to_emergency(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "EMERGENCY_SL_MULTIPLIER", 2.5)

    # Case 1: old stop exists, new stop fails -> old stop NEVER cancelled
    tr1, events1 = _make_sync_trader(monkeypatch, last_price=105.0)
    tr1.ex.fail_on_sl = lambda sl: True
    op1 = bot.OpenPos(
        symbol="BTC/USD:USD", side="buy", entry=100.0, size=0.1,
        tp=115.0, sl=102.0, native_brackets=False, native_sl_id="existing-sl",
    )
    assert tr1.sync_native_sl(op1, target_sl=102.0, last_price=105.0, reason="trail", force=True) is False
    assert op1.native_sl_id == "existing-sl"
    assert not any(e[0] == "cancel" for e in events1)

    # Case 2: NO existing stop, target_sl fails -> falls back to emergency SL so position is protected
    tr2, events2 = _make_sync_trader(monkeypatch, last_price=98.0)
    tr2.ex.fail_on_sl = lambda sl: abs(sl - 99.85) < 1e-6
    op2 = bot.OpenPos(
        symbol="XRP/USD:USD", side="sell", entry=100.0, size=50.0,
        tp=90.0, sl=99.85, native_brackets=False, native_sl_id="",
    )
    assert tr2.sync_native_sl(op2, target_sl=99.85, last_price=98.0, reason="breakeven", force=True) is False
    assert op2.native_sl_id == "sl-1"  # fallback emergency stop placed!
    assert len(events2) == 2 and events2[1][5] > 100.0


def test_try_native_brackets_uses_reduce_only_and_opposite_side(monkeypatch):
    ex = bot.Exchange.__new__(bot.Exchange)
    ex.rules = {"XRP/USD:USD": bot.MarketRule(step=1.0, minAmt=1.0, precisionAmt=1.0)}
    orders_sent = []

    class _FakeRaw:
        def create_order(self, sym, typ, side, amt, price, params):
            orders_sent.append((sym, typ, side, amt, params))
            return {"id": "kraken-sl-1"}
        def fetch_open_orders(self, sym):
            return [{"id": "kraken-sl-1", "reduceOnly": True, "type": "stop"}]

    ex.x = _FakeRaw()
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)

    # SHORT position -> stop order must be BUY + reduceOnly=True
    ok, tp_id, sl_id = ex.try_native_brackets("XRP/USD:USD", "sell", 50.0, tp=None, sl=2.55)
    assert ok is True
    assert sl_id == "kraken-sl-1"
    assert orders_sent[0][2] == "buy"
    assert orders_sent[0][4]["reduceOnly"] is True
    assert orders_sent[0][4]["stopPrice"] == pytest.approx(2.55)
