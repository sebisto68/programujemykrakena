"""Regression tests for Pakiet 3:
1. SHORT trailing fixes (breakeven_set guard, peak_price min, op.trailing_active wiring)
2. BREAKEVEN_BUFFER_PCT (+0.15% profitable-side BE SL for LONG and SHORT)
3. Timeout disabling when TP1_TIMEOUT_MINUTES=0 / MAX_HOLD_TIME_MINUTES=0 + MAX_POSITION_AGE_HOURS=48
4. Neutral loss_streak / High loss streak on breakeven / scratch exits
"""
import logging
import pytest
import live_bot_v20 as bot
from adaptive_universe import AdaptiveUniverseTrader


def _make_trader(monkeypatch, last_price: float, open_pos: bot.OpenPos, exchange_positions=None):
    tr = bot.Trader.__new__(bot.Trader)
    tr.open = {1: open_pos}
    tr.adaptive = None
    tr.trailing_updates = 0
    tr.breakeven_triggers = 0
    tr.pnl_today = 0.0
    tr.streak_losses = 0
    tr.recovery_mode = False
    tr.recovery_trades_remaining = 0
    tr.symbol_stats = {}
    tr.symbol_last_close_time = {}
    tr.symbol_cooldowns = {}
    tr.reconcile_fetch_failures = 0
    tr.cooldown_until = 0.0
    tr._last_watchdog_log_ts = 0.0
    tr.daily_counter_reset_date = "2099-01-01"
    tr.fetch_ohlcv = lambda sym, n: []

    class _DummyCCXT:
        def __init__(self):
            self.cancelled = []
        def cancel_order(self, oid, sym):
            self.cancelled.append((oid, sym))
        def fetch_positions(self):
            if exchange_positions is not None:
                return exchange_positions
            return [{"symbol": open_pos.symbol, "contracts": open_pos.size, "side": "long" if open_pos.side == "buy" else "short", "entryPrice": open_pos.entry}]

    class _DummyEx:
        def __init__(self):
            self.x = _DummyCCXT()
            self.rules = {open_pos.symbol: bot.MarketRule(contractSize=1.0, minAmt=0.1)}
            self.placed_sls = []
        def fetch_last_price(self, sym):
            return last_price
        def count_reduce_only_triggers(self, sym):
            return 1
        def try_native_brackets(self, sym, side, size, tp=None, sl=None):
            self.placed_sls.append(sl)
            return True, None, f"sl-{len(self.placed_sls)}"

    tr.ex = _DummyEx()
    tr.est_atr = lambda sym: 1.0
    tr.select_strategy_for_symbol = lambda sym: {"trail_gap": 0.01}
    tr.fetch_recent_trade_costs = lambda sym, since_ts, expected_notional=0.0, sides=2: {
        "fee": 0.0, "funding": 0.0, "fee_source": "test", "fills_count": 0
    }
    closed = []
    tr.close_all = lambda pid: closed.append(pid)

    monkeypatch.setattr(bot, "db_log", lambda *a, **kw: None)
    monkeypatch.setattr(bot, "ADAPTIVE_MODULE_AVAILABLE", False)
    return tr, closed


# ---------------------------------------------------------------------------
# 1. SHORT trailing after BE and after TP1 tightens SL downward
# ---------------------------------------------------------------------------

def test_short_trailing_after_be_tightens_sl_downward(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "BREAKEVEN_BUFFER_PCT", 0.0015)
    monkeypatch.setattr(bot, "USE_LAYERED_TP", True)
    monkeypatch.setattr(bot, "TRAIL_START_AFTER_TP1", False)
    monkeypatch.setattr(bot, "TRAILING_MIN_PROFIT_PCT", 0.003)
    monkeypatch.setattr(bot, "TRAIL_UPDATE_MIN_S", 15)
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")

    op = bot.OpenPos(
        symbol="ENA/USD:USD", side="sell", size=10.0, entry=100.0,
        tp=85.0, sl=99.85, opened_at=now - 600,
        native_brackets=False, tp1=94.0, tp1_hit=False,
        peak_price=98.5, breakeven_set=True, last_trail_update=now - 60,
        trail_gap_pct=0.01,
    )
    tr, closed = _make_trader(monkeypatch, last_price=96.0, open_pos=op)
    tr.manage()

    assert closed == []
    assert op.peak_price == pytest.approx(96.0)
    # new_sl = 96.0 + 96.0 * 0.01 = 96.96 < 99.85 (strictly below entry and old SL)
    assert op.sl == pytest.approx(96.96)
    assert op.sl < 99.85
    assert tr.trailing_updates == 1


def test_short_trailing_after_tp1_tightens_sl_downward(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "BREAKEVEN_BUFFER_PCT", 0.0)
    monkeypatch.setattr(bot, "USE_LAYERED_TP", True)
    monkeypatch.setattr(bot, "TRAIL_START_AFTER_TP1", True)
    monkeypatch.setattr(bot, "TRAILING_MIN_PROFIT_PCT", 0.003)
    monkeypatch.setattr(bot, "TRAIL_UPDATE_MIN_S", 15)
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")

    op = bot.OpenPos(
        symbol="SUI/USD:USD", side="sell", size=5.0, entry=100.0,
        tp=80.0, sl=100.0, opened_at=now - 1200,
        native_brackets=False, tp1=96.0, tp1_hit=True, partial_closed=5.0,
        peak_price=96.0, breakeven_set=True, last_trail_update=now - 60,
        trail_gap_pct=0.015,
    )
    tr, closed = _make_trader(monkeypatch, last_price=93.0, open_pos=op)
    tr.manage()

    assert closed == []
    assert op.peak_price == pytest.approx(93.0)
    # 93.0 + 93.0 * 0.015 = 94.395 < 100.0
    assert op.sl == pytest.approx(94.395)
    assert op.sl < 100.0
    assert tr.trailing_updates == 1


# ---------------------------------------------------------------------------
# 2. SHORT peak_price tracks minimum (min) during BE activation
# ---------------------------------------------------------------------------

def test_short_breakeven_updates_peak_price_with_min(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "BREAKEVEN_AT_PROFIT_PCT", 0.012)
    monkeypatch.setattr(bot, "BREAKEVEN_BUFFER_PCT", 0.0015)
    monkeypatch.setattr(bot, "USE_LAYERED_TP", True)
    monkeypatch.setattr(bot, "TRAIL_START_AFTER_TP1", True)  # prevent trailing block from masking BE peak
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")

    op = bot.OpenPos(
        symbol="NEAR/USD:USD", side="sell", size=10.0, entry=100.0,
        tp=85.0, sl=103.0, opened_at=now - 600,
        native_brackets=False, tp1=90.0, tp1_hit=False,
        peak_price=100.0, breakeven_set=False, last_trail_update=0.0,
    )
    tr, _ = _make_trader(monkeypatch, last_price=98.0, open_pos=op)
    tr.manage()

    assert op.breakeven_set is True
    assert op.peak_price == pytest.approx(98.0)  # min(100.0, 98.0), NOT max!
    assert op.sl == pytest.approx(99.85)         # 100.0 * (1 - 0.0015)


# ---------------------------------------------------------------------------
# 3. op.trailing_active is wired into trailing condition
# ---------------------------------------------------------------------------

def test_trailing_active_enables_trailing_when_start_after_tp1(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "BREAKEVEN_AT_PROFIT_PCT", 0.0)
    monkeypatch.setattr(bot, "USE_LAYERED_TP", True)
    monkeypatch.setattr(bot, "TRAIL_START_AFTER_TP1", True)
    monkeypatch.setattr(bot, "TRAILING_MIN_PROFIT_PCT", 0.003)
    monkeypatch.setattr(bot, "TRAIL_UPDATE_MIN_S", 15)
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")

    # Case A: tp1_hit=False, trailing_active=False -> trailing blocked
    op_off = bot.OpenPos(
        symbol="ENA/USD:USD", side="sell", size=10.0, entry=100.0,
        tp=85.0, sl=100.0, opened_at=now - 600,
        native_brackets=False, tp1=90.0, tp1_hit=False, trailing_active=False,
        peak_price=98.0, breakeven_set=True, last_trail_update=now - 60,
        trail_gap_pct=0.01,
    )
    tr_off, _ = _make_trader(monkeypatch, last_price=96.0, open_pos=op_off)
    tr_off.manage()
    assert op_off.sl == pytest.approx(100.0)
    assert tr_off.trailing_updates == 0

    # Case B: tp1_hit=False, trailing_active=True -> trailing runs and tightens SL
    op_on = bot.OpenPos(
        symbol="ENA/USD:USD", side="sell", size=10.0, entry=100.0,
        tp=85.0, sl=100.0, opened_at=now - 600,
        native_brackets=False, tp1=90.0, tp1_hit=False, trailing_active=True,
        peak_price=98.0, breakeven_set=True, last_trail_update=now - 60,
        trail_gap_pct=0.01,
    )
    tr_on, _ = _make_trader(monkeypatch, last_price=96.0, open_pos=op_on)
    tr_on.manage()
    assert op_on.sl == pytest.approx(96.96)
    assert tr_on.trailing_updates == 1


# ---------------------------------------------------------------------------
# 4. BREAKEVEN_BUFFER_PCT (+0.15%) places BE SL on profitable side for LONG & SHORT
# ---------------------------------------------------------------------------

def test_breakeven_buffer_pct_long_and_short(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "BREAKEVEN_AT_PROFIT_PCT", 0.012)
    monkeypatch.setattr(bot, "BREAKEVEN_BUFFER_PCT", 0.0015)
    monkeypatch.setattr(bot, "USE_LAYERED_TP", True)
    monkeypatch.setattr(bot, "TRAIL_START_AFTER_TP1", True)
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")

    # LONG
    op_long = bot.OpenPos(
        symbol="BTC/USD:USD", side="buy", size=1.0, entry=100.0,
        tp=115.0, sl=97.0, opened_at=now - 600,
        native_brackets=False, tp1=110.0, tp1_hit=False,
        peak_price=100.0, breakeven_set=False, last_trail_update=0.0,
    )
    tr_long, _ = _make_trader(monkeypatch, last_price=101.5, open_pos=op_long)
    tr_long.manage()
    assert op_long.breakeven_set is True
    assert op_long.sl == pytest.approx(100.15)  # 100 * (1 + 0.0015)
    assert op_long.peak_price == pytest.approx(101.5)

    # SHORT
    op_short = bot.OpenPos(
        symbol="BTC/USD:USD", side="sell", size=1.0, entry=100.0,
        tp=85.0, sl=103.0, opened_at=now - 600,
        native_brackets=False, tp1=90.0, tp1_hit=False,
        peak_price=100.0, breakeven_set=False, last_trail_update=0.0,
    )
    tr_short, _ = _make_trader(monkeypatch, last_price=98.5, open_pos=op_short)
    tr_short.manage()
    assert op_short.breakeven_set is True
    assert op_short.sl == pytest.approx(99.85)  # 100 * (1 - 0.0015)
    assert op_short.peak_price == pytest.approx(98.5)

    # Default 0.0 backward compatibility
    monkeypatch.setattr(bot, "BREAKEVEN_BUFFER_PCT", 0.0)
    assert bot.Trader._breakeven_sl(100.0, "buy") == pytest.approx(100.0)
    assert bot.Trader._breakeven_sl(100.0, "sell") == pytest.approx(100.0)


# ---------------------------------------------------------------------------
# 5. TP1_TIMEOUT_MINUTES=0 & MAX_HOLD_TIME_MINUTES=0 disable timeouts; 48h safety valve works
# ---------------------------------------------------------------------------

def test_zero_timeouts_do_not_close_prematurely_and_48h_safety_valve(monkeypatch):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "MAX_POSITION_AGE_HOURS", 48.0)
    monkeypatch.setattr(bot, "BREAKEVEN_AT_PROFIT_PCT", 0.012)
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")

    # 10 hours old, slightly losing (-0.5%), tp1_hit=False -> MUST NOT close
    op_10h = bot.OpenPos(
        symbol="ETH/USD:USD", side="buy", size=1.0, entry=100.0,
        tp=115.0, sl=95.0, opened_at=now - 10 * 3600,
        native_brackets=False, tp1=108.0, tp1_hit=False,
        peak_price=100.0,
    )
    tr_10h, closed_10h = _make_trader(monkeypatch, last_price=99.5, open_pos=op_10h)
    tr_10h.manage()
    assert closed_10h == []

    # 49 hours old -> exceeds MAX_POSITION_AGE_HOURS=48.0 -> MUST close
    op_49h = bot.OpenPos(
        symbol="ETH/USD:USD", side="buy", size=1.0, entry=100.0,
        tp=115.0, sl=95.0, opened_at=now - 49 * 3600,
        native_brackets=False, tp1=108.0, tp1_hit=False,
        peak_price=100.0,
    )
    tr_49h, closed_49h = _make_trader(monkeypatch, last_price=99.5, open_pos=op_49h)
    tr_49h.manage()
    assert closed_49h == [1]


# ---------------------------------------------------------------------------
# 6. Neutral loss_streak / High loss streak on breakeven / scratch exits
# ---------------------------------------------------------------------------

def test_breakeven_scratch_exit_does_not_increment_loss_streak(monkeypatch, caplog):
    now = 1_700_000_000.0
    monkeypatch.setattr(bot.time, "time", lambda: now)
    monkeypatch.setattr(bot, "MAX_POSITION_AGE_HOURS", 48.0)
    monkeypatch.setenv("TP1_TIMEOUT_MINUTES", "0")
    monkeypatch.setenv("MAX_HOLD_TIME_MINUTES", "0")

    adaptive = AdaptiveUniverseTrader(symbols=["ENA/USD:USD"], total_capital=1000.0)

    # Simulate 3 consecutive breakeven/scratch closes (with small fee/slippage negative PnL)
    with caplog.at_level(logging.WARNING):
        for idx in range(3):
            op = bot.OpenPos(
                symbol="ENA/USD:USD", side="buy", size=1.0, entry=100.0,
                tp=115.0, sl=100.0, opened_at=now - 600,
                native_brackets=True, breakeven_set=True,
            )
            # Exchange closed position at 99.92 (-0.08 USD = -0.08% fee/slippage on BE)
            tr, _ = _make_trader(monkeypatch, last_price=99.92, open_pos=op, exchange_positions=[])
            tr.adaptive = adaptive
            monkeypatch.setattr(bot, "ADAPTIVE_MODULE_AVAILABLE", True)
            adaptive.record_trade_open("ENA/USD:USD", 100.0, "standard")
            tr.manage()

            assert tr.streak_losses == 0
            assert adaptive.consecutive_losses == 0
            assert adaptive.emergency_flags["high_loss_streak"] is False

    assert not any("High loss streak" in r.message for r in caplog.records)

    # Contrast: a real SL loss (breakeven_set=False, -3.0 USD) DOES increment both streaks
    op_loss = bot.OpenPos(
        symbol="ENA/USD:USD", side="buy", size=1.0, entry=100.0,
        tp=115.0, sl=97.0, opened_at=now - 600,
        native_brackets=True, breakeven_set=False,
    )
    tr_loss, _ = _make_trader(monkeypatch, last_price=97.0, open_pos=op_loss, exchange_positions=[])
    tr_loss.adaptive = adaptive
    monkeypatch.setattr(bot, "ADAPTIVE_MODULE_AVAILABLE", True)
    adaptive.record_trade_open("ENA/USD:USD", 100.0, "standard")
    tr_loss.manage()

    assert tr_loss.streak_losses == 1
    assert adaptive.consecutive_losses == 1
