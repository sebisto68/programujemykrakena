"""Adversarial & regression unit tests for Pakiet 4 + QRM-7 remediation:
- Default flag NATIVE_SL_SYNC_ENABLED=False (Item 8) & unified EMERGENCY_SL_MULTIPLIER=2.5 (F8)
- Catastrophic buffered native SL + mark-price trigger (Item 7)
- F1: Specific new_sl_id presence verified in open orders before cancelling old stop
- F2: Adoption place-new-then-cancel-old, SL vs TP classification, tagged stop reuse, cancel tracking
- F3: sync_native_sl(force=True) on every op.size change (TP1 partial & reconcile) + clear on close
- F4: Cancel native_sl_id in close_all and full TP1 close
- F5: Bot writes bot.pid at startup; watchdog startup grace works even without bot.pid
- F6: Strict watchdog process matching (cwd in work_dir, excludes py_compile/pytest/-c)
- F7: Failed old_sl_id cancel queued and retried to prevent duplicate stops
- F9: Watchdog last_kill_ts persisted to state file across restarts
"""
import json
import os
import signal
import pytest

import live_bot_v20 as bot
import watchdog as wd


# ===========================================================================
# Part A: Watchdog tests (F5, F6, F9)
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
        state_file=str(logs_dir / "watchdog_state.json"),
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
        pid_cmdline_fn=lambda pid: f"/venv/bin/python {tmp_path}/live_bot_v20.py" if pid == 4242 else "",
        pid_cwd_fn=lambda pid: str(tmp_path),
        pid_start_time_fn=lambda pid: now - 1000,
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
        pid_cmdline_fn=lambda pid: f"/venv/bin/python {tmp_path}/live_bot_v20.py",
        pid_cwd_fn=lambda pid: str(tmp_path),
        pid_start_time_fn=lambda pid: now - 1000,
        find_pids_fn=lambda pat: [4242],
    )
    assert w.check_once() == "healthy"
    assert kills == []


def test_watchdog_stale_kills_only_target_pid_and_persists_cooldown_f9(tmp_path):
    clock = [1_700_000_000.0]
    cfg = _make_wd_cfg(tmp_path, kill_grace_sec=3, cooldown_sec=300)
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
        pid_cmdline_fn=lambda pid: f"/venv/bin/python {tmp_path}/live_bot_v20.py" if pid == 4242 else "other",
        pid_cwd_fn=lambda pid: str(tmp_path),
        pid_start_time_fn=lambda pid: clock[0] - 2000,
        find_pids_fn=lambda pat: [4242],
    )
    assert w.check_once() == "killed:sigkill"
    assert kills == [(4242, signal.SIGTERM), (4242, signal.SIGKILL)]

    alerts = [json.loads(line) for line in (tmp_path / "logs" / "watchdog_alerts.jsonl").read_text().splitlines()]
    assert len(alerts) == 1 and alerts[0]["pid"] == 4242 and alerts[0]["method"] == "sigkill"

    # F9: Brand new watchdog instance (simulating restart) loads persisted last_kill_ts and stays in cooldown
    alive[0] = True
    clock[0] += 30.0
    w_restarted = wd.BotWatchdog(
        cfg,
        now_fn=lambda: clock[0],
        sleep_fn=fake_sleep,
        kill_fn=fake_kill,
        pid_alive_fn=lambda pid: alive[0] and pid == 4242,
        pid_cmdline_fn=lambda pid: f"/venv/bin/python {tmp_path}/live_bot_v20.py",
        pid_cwd_fn=lambda pid: str(tmp_path),
        pid_start_time_fn=lambda pid: clock[0] - 2000,
        find_pids_fn=lambda pat: [4242],
    )
    assert w_restarted.check_once() == "cooldown"
    assert len(kills) == 2


def test_watchdog_f5_bot_pid_write_and_grace_without_pid_file(tmp_path):
    # Bot writes bot.pid at startup
    pid_path = tmp_path / "bot.pid"
    bot._write_bot_pid_file(str(pid_path))
    assert pid_path.read_text().strip() == str(os.getpid())

    # Even if bot.pid is missing, startup grace uses OS process start time (F5)
    pid_path.unlink()
    now = 1_700_000_000.0
    cfg = _make_wd_cfg(tmp_path, startup_grace_sec=180)
    (tmp_path / "bot_status.json").write_text(json.dumps({"timestamp": now - 900}))
    os.utime(tmp_path / "bot_status.json", (now - 900, now - 900))

    kills = []
    w = wd.BotWatchdog(
        cfg,
        now_fn=lambda: now,
        sleep_fn=lambda s: None,
        kill_fn=lambda pid, sig: kills.append((pid, sig)),
        pid_alive_fn=lambda pid: pid == 9999,
        pid_cmdline_fn=lambda pid: f"/venv/bin/python {tmp_path}/live_bot_v20.py",
        pid_cwd_fn=lambda pid: str(tmp_path),
        pid_start_time_fn=lambda pid: now - 30,  # started 30s ago (< 180s grace)
        find_pids_fn=lambda pat: [9999],
    )
    assert w.check_once() == "startup_grace"
    assert kills == []


def test_watchdog_f6_strict_process_matching_excludes_non_bot_and_other_dirs(tmp_path):
    other_dir = tmp_path / "other_checkout"
    other_dir.mkdir()
    work = str(tmp_path / "live")
    os.makedirs(work, exist_ok=True)

    # Excluded invocations MUST NOT match
    assert wd.is_matching_bot_process(f"/usr/bin/python3 -m py_compile {work}/live_bot_v20.py", work, work) is False
    assert wd.is_matching_bot_process(f"/usr/bin/python3 -m pytest {work}/live_bot_v20.py", work, work) is False
    assert wd.is_matching_bot_process("/usr/bin/python3 -c 'import live_bot_v20.py'", work, work) is False
    assert wd.is_matching_bot_process(f"/venv/bin/python {other_dir}/live_bot_v20.py", str(other_dir), work) is False
    assert wd.is_matching_bot_process("/usr/bin/python3 live_bot_v20.py", str(other_dir), work) is False
    assert wd.is_matching_bot_process("/usr/bin/vim live_bot_v20.py", work, work) is False

    # Real bot in work_dir DOES match
    assert wd.is_matching_bot_process(f"/venv/bin/python {work}/live_bot_v20.py", work, work) is True
    assert wd.is_matching_bot_process("/venv/bin/python live_bot_v20.py", work, work) is True

    # STOP_LOOP respected
    cfg = _make_wd_cfg(tmp_path)
    (tmp_path / "STOP_LOOP").write_text("1\n")
    w = wd.BotWatchdog(cfg)
    assert w.check_once() == "stopped_by_flag"


# ===========================================================================
# Part B: Native SL Sync & QRM-7 Adversarial Tests (F1-F4, F7, F8, Items 7 & 8)
# ===========================================================================

def _make_sync_trader(monkeypatch, last_price: float = 100.0):
    tr = bot.Trader.__new__(bot.Trader)
    tr._native_sl_sync_meta = {}
    tr._pending_cancel_sl_ids = {}
    tr.open = {}
    tr.adaptive = None
    tr.symbol_stats = {}
    tr.symbol_last_close_time = {}
    tr.symbol_cooldowns = {}
    events = []
    open_orders = {}

    class _MockCCXT:
        def __init__(self):
            self.fail_cancel = False
        def fetch_open_orders(self, sym):
            return list(open_orders.get(sym, []))
        def cancel_order(self, oid, sym):
            events.append(("cancel", oid, sym))
            if self.fail_cancel:
                raise RuntimeError("cancel network timeout")
            open_orders[sym] = [o for o in open_orders.get(sym, []) if str(o.get("id")) != str(oid)]

    class _MockEx:
        def __init__(self):
            self.x = _MockCCXT()
            self.rules = {
                "BTC/USD:USD": bot.MarketRule(contractSize=1.0, step=0.001),
                "ETH/USD:USD": bot.MarketRule(contractSize=1.0, step=0.01),
                "XRP/USD:USD": bot.MarketRule(contractSize=1.0, step=1.0),
                "SOL/USD:USD": bot.MarketRule(contractSize=1.0, step=0.1),
            }
            self.fail_on_sl = None
            self.vanish_new_order = False
            self.counter = 0
        def fetch_last_price(self, sym):
            return last_price
        def verify_order_open(self, sym, oid):
            return any(str(o.get("id")) == str(oid) for o in open_orders.get(sym, []))
        def try_native_brackets(self, sym, side, size, tp=None, sl=None, sl_trigger=None, client_order_id=None):
            events.append(("place", sym, side, size, tp, sl, sl_trigger, client_order_id))
            if self.fail_on_sl is not None and self.fail_on_sl(sl):
                return (False, "", "")
            self.counter += 1
            oid = f"sl-{self.counter}"
            if self.vanish_new_order:
                return (False, "", oid)  # real try_native_brackets: verify failed -> (False, "", sl_id)
            if True:
                open_orders.setdefault(sym, []).append({
                    "id": oid, "reduceOnly": True, "type": "stop",
                    "side": "sell" if side == "buy" else "buy",
                    "stopPrice": sl, "amount": size, "clientOrderId": client_order_id or "",
                })
            return (True, "", oid)

    tr.ex = _MockEx()
    monkeypatch.setattr(bot, "db_log", lambda *a, **kw: None)
    return tr, events, open_orders


def test_item8_default_flag_false_and_f8_unified_emergency_multiplier():
    assert bot.NATIVE_SL_SYNC_ENABLED is False
    assert bot.EMERGENCY_SL_MULTIPLIER == pytest.approx(2.5)
    assert bot.NATIVE_SL_BUFFER_PCT == pytest.approx(0.003)
    assert bot.NATIVE_SL_MIN_DIST_MULT == pytest.approx(1.25)
    assert bot.NATIVE_SL_TRIGGER == "mark"


def test_item7_catastrophic_buffer_formula_and_mark_trigger(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_BUFFER_PCT", 0.003)
    monkeypatch.setattr(bot, "NATIVE_SL_MIN_DIST_MULT", 1.25)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)

    # Narrow SL (1%): bot_dist=1.0, 1.25*1.0=1.25 vs 1.0 + 99*0.003=1.297 -> buffer wins
    assert bot.Trader._compute_buffered_native_sl(100.0, "buy", 99.0) == pytest.approx(98.703)
    # Wider SL (4%): bot_dist=4.0, 1.25*4.0=5.0 vs 4.0 + 96*0.003=4.288 -> 1.25x min mult wins
    assert bot.Trader._compute_buffered_native_sl(100.0, "buy", 96.0) == pytest.approx(95.0)
    # SHORT wider SL (4%): 100 + 5.0 = 105.0
    assert bot.Trader._compute_buffered_native_sl(100.0, "sell", 104.0) == pytest.approx(105.0)
    # BE / profit side: 0.3% buffer away from market so software SL stays primary
    assert bot.Trader._compute_buffered_native_sl(100.0, "buy", 100.15) == pytest.approx(100.15 * 0.997)
    assert bot.Trader._compute_buffered_native_sl(100.0, "sell", 99.85) == pytest.approx(99.85 * 1.003)

    # Verify Exchange.try_native_brackets sends trigger="mark", reduceOnly=True, clientOrderId
    ex = bot.Exchange.__new__(bot.Exchange)
    ex.rules = {"XRP/USD:USD": bot.MarketRule(step=1.0, minAmt=1.0, precisionAmt=1.0)}
    sent = []

    class _Raw:
        def create_order(self, sym, typ, side, amt, price, params):
            sent.append((sym, typ, side, amt, params))
            return {"id": "k-mark-1"}
        def fetch_open_orders(self, sym):
            return [{"id": "k-mark-1", "reduceOnly": True, "type": "stop"}]

    ex.x = _Raw()
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    ok, _, sl_id = ex.try_native_brackets(
        "XRP/USD:USD", "sell", 50.0, tp=None, sl=2.55,
        sl_trigger="mark", client_order_id="v20nsl-XRP-1",
    )
    assert ok is True and sl_id == "k-mark-1"
    assert sent[0][2] == "buy"
    assert sent[0][4]["reduceOnly"] is True
    assert sent[0][4]["triggerSignal"] == "mark"
    assert "trigger" not in sent[0][4]
    assert "stopPrice" not in sent[0][4]
    assert "triggerPrice" in sent[0][4]
    assert sent[0][4]["clientOrderId"] == "v20nsl-XRP-1"


def test_f1_adversarial_vanished_new_sl_never_cancels_old_stop(monkeypatch):
    """F1: Even when old stop exists (count=1>=1), if new_sl_id is NOT in open orders, old stop MUST NOT be cancelled."""
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    tr, events, open_orders = _make_sync_trader(monkeypatch, last_price=102.0)
    open_orders["BTC/USD:USD"] = [{"id": "sl-old", "reduceOnly": True, "type": "stop", "stopPrice": 98.0}]
    tr.ex.vanish_new_order = True  # Exchange returns new ID, but order does NOT appear in open orders

    op = bot.OpenPos(
        symbol="BTC/USD:USD", side="buy", entry=100.0, size=1.0,
        tp=115.0, sl=99.0, native_brackets=False, native_sl_id="sl-old",
    )
    ok = tr.sync_native_sl(op, target_sl=100.15, last_price=102.0, reason="breakeven", force=True)
    assert ok is False
    assert op.native_sl_id == "sl-old"
    assert not any(e[0] == "cancel" for e in events)
    assert [o["id"] for o in open_orders["BTC/USD:USD"]] == ["sl-old"]

    # Also test Exchange.try_native_brackets directly with vanished order
    ex = bot.Exchange.__new__(bot.Exchange)
    ex.rules = {"BTC/USD:USD": bot.MarketRule(step=0.001, minAmt=0.001, precisionAmt=0.001)}

    class _VanishRaw:
        def create_order(self, *a, **kw):
            return {"id": "sl-vanished"}
        def fetch_open_orders(self, sym):
            return [{"id": "sl-old", "reduceOnly": True, "type": "stop"}]

    ex.x = _VanishRaw()
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    placed, _, returned_id = ex.try_native_brackets("BTC/USD:USD", "buy", 1.0, tp=None, sl=98.0)
    assert placed is False and returned_id == "sl-vanished"


def test_f2_adversarial_adoption_sl_vs_tp_reuse_place_before_cancel_and_flag(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "BRACKET_MODE", "algo")

    # 1. Classify SL vs TP accurately (TP must NEVER be mistaken for SL)
    tp_order = {"id": "tp-1", "reduceOnly": True, "side": "sell", "type": "takeProfit", "stopPrice": 110.0}
    sl_order = {"id": "sl-1", "reduceOnly": True, "side": "sell", "type": "stop", "stopPrice": 98.0}
    assert bot.Trader._classify_reduce_only_order(tp_order, "buy", 100.0) == "tp"
    assert bot.Trader._classify_reduce_only_order(sl_order, "buy", 100.0) == "sl"

    # 2. Place-new-then-cancel-old: if placement fails on adoption, existing stop is NEVER cancelled!
    tr, events, open_orders = _make_sync_trader(monkeypatch, last_price=100.0)
    open_orders["BTC/USD:USD"] = [
        {"id": "tp-1", "reduceOnly": True, "side": "sell", "type": "takeProfit", "stopPrice": 110.0},
        {"id": "sl-existing", "reduceOnly": True, "side": "sell", "type": "stop", "stopPrice": 98.5, "amount": 1.0},
    ]
    tr.ex.fail_on_sl = lambda sl: True
    kept_id, eff_sl = tr._adopt_algo_native_sl("BTC/USD:USD", "buy", 1.0, entry=100.0, bot_sl=99.0, last_price=100.0)
    assert kept_id == "sl-existing"
    assert not any(e[0] == "cancel" for e in events)
    assert any(o["id"] == "sl-existing" for o in open_orders["BTC/USD:USD"])

    # 3. Reuse matching tagged SL order (no duplicate placed!)
    tr2, events2, open_orders2 = _make_sync_trader(monkeypatch, last_price=100.0)
    expected_native = bot.Trader._compute_buffered_native_sl(100.0, "buy", 99.0)
    open_orders2["BTC/USD:USD"] = [{
        "id": "sl-tagged-1", "reduceOnly": True, "side": "sell", "type": "stop",
        "stopPrice": expected_native, "amount": 1.0, "clientOrderId": "v20nsl-BTC-123",
    }]
    reused_id, _ = tr2._adopt_algo_native_sl("BTC/USD:USD", "buy", 1.0, entry=100.0, bot_sl=99.0, last_price=100.0)
    assert reused_id == "sl-tagged-1"
    assert events2 == []  # Zero new orders placed, zero cancels!

    # 4. Respect NATIVE_SL_SYNC_ENABLED=False (keeps existing SL without placing new one)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", False)
    tr3, events3, open_orders3 = _make_sync_trader(monkeypatch, last_price=100.0)
    open_orders3["BTC/USD:USD"] = [{"id": "sl-legacy", "reduceOnly": True, "side": "sell", "type": "stop", "stopPrice": 97.5}]
    legacy_id, _ = tr3._adopt_algo_native_sl("BTC/USD:USD", "buy", 1.0, entry=100.0, bot_sl=99.0, last_price=100.0)
    assert legacy_id == "sl-legacy"
    assert events3 == []


def test_f3_f4_f7_size_sync_close_all_cancel_and_retry_pending_cancels(monkeypatch):
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)

    # F7: Cancel failure queues old_sl_id and retry_pending_sl_cancels() cleans it up later
    tr, events, open_orders = _make_sync_trader(monkeypatch, last_price=103.0)
    open_orders["ETH/USD:USD"] = [{"id": "sl-old-stuck", "reduceOnly": True, "type": "stop", "stopPrice": 98.0}]
    tr.ex.x.fail_cancel = True
    op = bot.OpenPos(
        symbol="ETH/USD:USD", side="buy", entry=100.0, size=10.0,
        tp=115.0, sl=100.15, native_brackets=False, native_sl_id="sl-old-stuck",
    )
    assert tr.sync_native_sl(op, target_sl=100.15, last_price=103.0, reason="breakeven", force=True) is True
    assert op.native_sl_id == "sl-1"
    assert tr._pending_cancel_sl_ids.get("ETH/USD:USD") == ["sl-old-stuck"]

    # Next cycle: cancel recovers and cleans up duplicate
    tr.ex.x.fail_cancel = False
    assert tr.retry_pending_sl_cancels() == 1
    assert "ETH/USD:USD" not in tr._pending_cancel_sl_ids
    assert [o["id"] for o in open_orders["ETH/USD:USD"]] == ["sl-1"]

    # F3: TP1 partial close shrinks op.size even when op.sl == be_sl -> force sync resizes stop to 5.0
    op.size = 5.0
    assert tr.sync_native_sl(op, target_sl=op.sl, last_price=103.0, reason="tp1_size_sync", force=True) is True
    last_place = [e for e in events if e[0] == "place"][-1]
    assert last_place[3] == pytest.approx(5.0)

    # F4: close_all cancels native_sl_id and clears it
    tr.open[1] = op
    tr.ex.x.fetch_positions = lambda syms=None: [{"symbol": "ETH/USD:USD", "contracts": 5.0}]
    tr.ex.create_reduce_market = lambda *a, **kw: {"id": "close-mkt-1"}
    tr.fetch_recent_trade_costs = lambda *a, **kw: {"fee": 0.0, "funding": 0.0, "fee_source": "test", "fills_count": 0}
    tracked_sl_before_close = op.native_sl_id
    tr.close_all(1)
    assert 1 not in tr.open
    assert op.native_sl_id == ""
    assert ("cancel", tracked_sl_before_close, "ETH/USD:USD") in events
    assert open_orders["ETH/USD:USD"] == []


def test_wrong_side_and_rate_limit_and_emergency_fallback(monkeypatch):
    now_box = [10_000.0]
    monkeypatch.setattr(bot.time, "time", lambda: now_box[0])
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_MIN_INTERVAL_S", 30)
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_MIN_DELTA_PCT", 0.001)
    monkeypatch.setattr(bot, "EMERGENCY_SL_MULTIPLIER", 2.5)

    # Wrong side rejected locally
    tr, events, _ = _make_sync_trader(monkeypatch, last_price=100.0)
    op = bot.OpenPos(
        symbol="SOL/USD:USD", side="buy", entry=100.0, size=2.0,
        tp=120.0, sl=98.0, native_brackets=False, native_sl_id="keep-sl",
    )
    assert tr.sync_native_sl(op, target_sl=101.0, last_price=100.0, reason="trail", force=True) is False
    assert events == [] and op.native_sl_id == "keep-sl"

    # Rate limit + min delta
    assert tr.sync_native_sl(op, target_sl=100.5, last_price=105.0, reason="trail", force=False) is True
    now_box[0] += 10.0
    assert tr.sync_native_sl(op, target_sl=102.0, last_price=105.0, reason="trail", force=False) is False
    now_box[0] += 25.0
    assert tr.sync_native_sl(op, target_sl=100.52, last_price=105.0, reason="trail", force=False) is False
    assert tr.sync_native_sl(op, target_sl=102.0, last_price=105.0, reason="trail", force=False) is True

    # No existing stop + buffered SL fails -> emergency SL fallback (2.5x)
    tr2, events2, _ = _make_sync_trader(monkeypatch, last_price=98.0)
    buffered = bot.Trader._compute_buffered_native_sl(100.0, "sell", 99.85)
    tr2.ex.fail_on_sl = lambda sl: abs(sl - buffered) < 1e-6
    op2 = bot.OpenPos(
        symbol="XRP/USD:USD", side="sell", entry=100.0, size=50.0,
        tp=90.0, sl=99.85, native_brackets=False, native_sl_id="",
    )
    assert tr2.sync_native_sl(op2, target_sl=99.85, last_price=98.0, reason="breakeven", force=True) is False
    assert op2.native_sl_id == "sl-1"
    assert len(events2) == 2 and events2[1][5] > 100.0


# ========== QRM-7 Re-test Fixes (NF1-NF5) ==========

def test_nf1_ccxt_krakenfutures_create_order_request_mark_trigger(monkeypatch):
    """NF1 [BLOCKER]: Real offline ccxt.krakenfutures().create_order_request must send triggerSignal='mark',
    formatted triggerPrice, reduceOnly=True, and NO stray 'trigger' or raw 'stopPrice' key in ALL attempts.
    """
    import ccxt

    kf = ccxt.krakenfutures()
    kf.markets = {
        "BTC/USD:USD": {
            "id": "PF_XBTUSD",
            "symbol": "BTC/USD:USD",
            "base": "BTC",
            "quote": "USD",
            "settle": "USD",
            "type": "swap",
            "swap": True,
            "precision": {"amount": 0.001, "price": 0.1},
            "limits": {"amount": {"min": 0.001}, "price": {"min": 0.1}},
        }
    }
    kf.markets_by_id = {"PF_XBTUSD": [kf.markets["BTC/USD:USD"]]}

    ex = bot.Exchange.__new__(bot.Exchange)
    ex.rules = {"BTC/USD:USD": bot.MarketRule(pstep=0.1, step=0.001, minAmt=0.001, precisionAmt=0.001)}

    captured = []

    class _OfflineWrapper:
        def price_to_precision(self, sym, px):
            return kf.price_to_precision(sym, px)

        def create_order(self, sym, typ, side, amt, price, params):
            req = kf.create_order_request(sym, typ, side, amt, price, dict(params))
            captured.append((typ, dict(params), req))
            # Force fallback to second attempt ('stop_loss') on first call so BOTH attempts are tested
            if len(captured) == 1:
                raise RuntimeError("simulate first attempt fallback")
            return {"id": "kf-mark-2"}

        def fetch_open_orders(self, sym):
            return [{"id": "kf-mark-2", "reduceOnly": True, "type": "stop"}]

    ex.x = _OfflineWrapper()
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)

    cid = bot.Trader._make_native_sl_cid("BTC/USD:USD")
    ok, _, sl_id = ex.try_native_brackets(
        "BTC/USD:USD", "buy", 1.0, tp=None, sl=98765.4321,
        sl_trigger="mark", client_order_id=cid,
    )
    assert ok is True and sl_id == "kf-mark-2"
    assert len(captured) == 2  # Both 'stop' and 'stop_loss' attempts verified!
    for typ, params, req in captured:
        assert "trigger" not in params, f"{typ} must not pass stray 'trigger'"
        assert "stopPrice" not in params, f"{typ} must not pass raw 'stopPrice'"
        assert params["triggerSignal"] == "mark"
        assert params["reduceOnly"] is True
        assert params["triggerPrice"] == "98765.4"
        assert req["triggerSignal"] == "mark", f"ccxt request for {typ} must send triggerSignal='mark'"
        assert "trigger" not in req, f"ccxt request for {typ} must not include stray 'trigger'"
        assert req["reduceOnly"] is True
        assert req["cliOrdId"] == cid


def test_nf2_pending_cancel_ordernotfound_variants_max_attempts_and_ttl(monkeypatch):
    """NF2: Pending cancel queue removes OrderNotFound / orderNotFound / notFound / 'does not exist',
    and enforces max_attempts & TTL so entries cannot retry forever.
    """
    import ccxt

    tr = bot.Trader.__new__(bot.Trader)
    tr._pending_cancel_sl_ids = {}
    tr._pending_cancel_meta = {}

    class _MockX:
        def __init__(self):
            self.err = None
        def cancel_order(self, oid, sym):
            raise self.err

    class _MockEx:
        def __init__(self):
            self.x = _MockX()

    tr.ex = _MockEx()

    for idx, exc in enumerate([
        ccxt.OrderNotFound("order gone"),
        RuntimeError("krakenfutures orderNotFound"),
        RuntimeError("API error: notFound"),
        RuntimeError("Order does not exist on book"),
    ]):
        oid = f"sl-gone-{idx}"
        tr._enqueue_pending_cancel("BTC/USD:USD", oid)
        tr.ex.x.err = exc
        cleaned = tr.retry_pending_sl_cancels("BTC/USD:USD")
        assert cleaned == 1
        assert oid not in tr._pending_cancel_sl_ids.get("BTC/USD:USD", [])

    # Max attempts bound: persistent 503 error drops after max_attempts=3
    tr._enqueue_pending_cancel("BTC/USD:USD", "sl-stuck")
    tr.ex.x.err = RuntimeError("503 service unavailable")
    assert tr.retry_pending_sl_cancels("BTC/USD:USD", max_attempts=3, ttl_sec=3600.0) == 0
    assert tr.retry_pending_sl_cancels("BTC/USD:USD", max_attempts=3, ttl_sec=3600.0) == 0
    assert tr.retry_pending_sl_cancels("BTC/USD:USD", max_attempts=3, ttl_sec=3600.0) == 1
    assert "sl-stuck" not in tr._pending_cancel_sl_ids.get("BTC/USD:USD", [])

    # TTL bound: expired entry is dropped without looping forever
    tr._enqueue_pending_cancel("ETH/USD:USD", "sl-expired")
    tr._pending_cancel_meta[("ETH/USD:USD", "sl-expired")]["first_ts"] = bot.time.time() - 4000.0
    assert tr.retry_pending_sl_cancels("ETH/USD:USD", max_attempts=10, ttl_sec=3600.0) == 1
    assert "sl-expired" not in tr._pending_cancel_sl_ids.get("ETH/USD:USD", [])


def test_nf3_verify_false_negative_enqueues_cancel_and_no_duplicate_verify(monkeypatch):
    """NF3: When create_order succeeded but verify_order_open timed out (false negative),
    new_sl_id is enqueued for cancel/recheck (never orphaned), and Trader has no duplicate _verify_sl_order_open.
    """
    import ccxt

    assert not hasattr(bot.Trader, "_verify_sl_order_open")

    ex = bot.Exchange.__new__(bot.Exchange)
    ex.rules = {"BTC/USD:USD": bot.MarketRule(pstep=0.1, step=0.001, minAmt=0.001, precisionAmt=0.001)}
    live_orders = [{"id": "sl-old", "reduceOnly": True, "type": "stop", "stopPrice": 99.0}]

    class _TimeoutVerifyRaw:
        def create_order(self, sym, typ, side, amt, price, params):
            live_orders.append({"id": "sl-new-live", "reduceOnly": True, "type": "stop"})
            return {"id": "sl-new-live"}
        def fetch_open_orders(self, sym):
            raise ccxt.RequestTimeout("timeout")
        def cancel_order(self, oid, sym):
            live_orders[:] = [o for o in live_orders if o["id"] != oid]

    ex.x = _TimeoutVerifyRaw()
    ex.fetch_last_price = lambda sym: 101.0

    tr = bot.Trader.__new__(bot.Trader)
    tr.ex = ex
    tr._native_sl_sync_meta = {}
    tr._pending_cancel_sl_ids = {}
    tr._pending_cancel_meta = {}

    op = bot.OpenPos(
        symbol="BTC/USD:USD", side="buy", entry=100.0, size=10.0,
        tp=110.0, sl=99.0, native_brackets=False, native_sl_id="sl-old",
    )
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    monkeypatch.setattr(bot, "db_log", lambda *a, **kw: None)
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)

    ok = tr.sync_native_sl(op, target_sl=100.1, last_price=101.0, reason="breakeven", force=True)
    assert ok is False
    assert op.native_sl_id == "sl-old"
    assert "sl-new-live" in tr._pending_cancel_sl_ids.get("BTC/USD:USD", [])

    # Subsequent pending-cancel sweep cleans up the orphaned stop
    cleaned = tr.retry_pending_sl_cancels("BTC/USD:USD")
    assert cleaned == 1
    assert [o["id"] for o in live_orders] == ["sl-old"]


def test_nf4_adopt_reuse_requires_positive_amount(monkeypatch):
    """NF4: Existing tagged v20nsl- stop with amount=0/missing MUST NOT be reused."""
    monkeypatch.setattr(bot, "NATIVE_SL_SYNC_ENABLED", True)
    tr, events, open_orders = _make_sync_trader(monkeypatch, last_price=100.0)
    target_sl = tr._compute_buffered_native_sl(100.0, "buy", 99.0)
    open_orders["BTC/USD:USD"] = [
        {
            "id": "sl-zero-amt", "clientOrderId": "v20nsl-BTCUSD-123456-abcd",
            "reduceOnly": True, "side": "sell", "type": "stop",
            "stopPrice": target_sl, "amount": 0,
        }
    ]
    sl_id, _ = tr._adopt_algo_native_sl("BTC/USD:USD", "buy", 10.0, 100.0, 99.0, last_price=100.0)
    assert sl_id != "sl-zero-amt"
    assert any(e[0] == "place" for e in events)


def test_nf5_cliordid_uuid_and_max_len_27():
    """NF5: cliOrdId uses uuid4().hex[:4], total length <= 27, and stays unique within same millisecond."""
    cids = [bot.Trader._make_native_sl_cid("FARTCOIN/USD:USD") for _ in range(20)]
    for cid in cids:
        assert cid.startswith(bot.NATIVE_SL_CLIENT_ORDER_PREFIX)
        assert len(cid) <= 27
        parts = cid.split("-")
        assert len(parts[-1]) == 4
        int(parts[-1], 16)  # valid 4-char hex from uuid4
    assert len(set(cids)) == 20
