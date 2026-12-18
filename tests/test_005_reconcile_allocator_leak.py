"""Bug 005 (TD-9): RECONCILE in Trader.manage() deleted exchange-closed positions
from self.open WITHOUT calling self.adaptive.record_trade_close(). After 3 exchange-side
SL/TP closes (BTC, LTC, XRP on 17.12.2026), capital_allocator.positions held 3 ghost slots
($545) and permanently blocked all new entries ('Max positions reached (3)')."""
import logging
import adaptive_universe as au
import live_bot_v20 as lb
import pytest

BTC = "BTC/USD:USD"
LTC = "LTC/USD:USD"
XRP = "XRP/USD:USD"
DOT = "DOT/USD:USD"


class FakeX:
    def __init__(self, positions=None):
        self.positions = positions if positions is not None else []

    def fetch_positions(self, *a, **k):
        return list(self.positions)


class FakeEx:
    def __init__(self, x, prices=None):
        self.x = x
        self.rules = {}
        self.prices = prices or {BTC: 45000.0, LTC: 40.5, XRP: 0.77, DOT: 0.58}
        self._calls = {}

    def fetch_last_price(self, sym):
        # 1st call per manage() is in per-position loop (return None to isolate reconcile),
        # 2nd call is in reconcile closure PnL estimation.
        n = self._calls.get(sym, 0) + 1
        self._calls[sym] = n
        return None if n == 1 else self.prices.get(sym, 100.0)


@pytest.fixture(autouse=True)
def _no_side_effects(monkeypatch):
    monkeypatch.setattr(lb, "db_log", lambda *a, **k: None)
    monkeypatch.setattr(lb.time, "sleep", lambda s: None)


def make_trader_with_adaptive(positions=None):
    x = FakeX(positions=positions or [])
    t = lb.Trader.__new__(lb.Trader)
    t.ex = FakeEx(x)
    syms = [BTC, LTC, XRP, DOT]
    t.adaptive = au.AdaptiveUniverseTrader(
        total_capital=750.0,
        symbols=syms,
        max_positions=3,
        max_capital_utilization=0.75,
    )
    t.symbol_stats = {s: lb.SymbolStats(s) for s in syms}
    t.symbol_trade_count_daily = {}
    t.daily_counter_reset_date = lb.get_utc_date()
    t.pnl_today = 0.0
    t.streak_losses = 0
    t.recovery_mode = False
    t.recovery_trades_remaining = 0
    t.symbol_last_close_time = {}
    t.symbol_cooldowns = {}
    t.cooldown_until = 0.0
    t.open = {}
    t.next_id = 1
    return t


def test_reconcile_releases_adaptive_slot_and_capital():
    t = make_trader_with_adaptive(positions=[])
    t.adaptive.record_trade_open(BTC, 189.0, "STRICT")
    t.open[1] = lb.OpenPos(
        symbol=BTC, side="buy", entry=44007.0, size=0.0043, tp=45591.0, sl=43294.0,
        native_brackets=False,
    )
    assert BTC in t.adaptive.capital_allocator.positions
    assert BTC in t.adaptive.current_positions

    t.manage()

    assert t.open == {}
    assert BTC not in t.adaptive.capital_allocator.positions
    assert BTC not in t.adaptive.current_positions
    assert t.adaptive.capital_allocator.current_positions_count == 0
    assert t.adaptive.capital_allocator.allocated_capital == pytest.approx(0.0)


def test_three_consecutive_exchange_closes_do_not_freeze_entries():
    """Reproduces the exact 17.12.2026 sequence (BTC $189, LTC $181, XRP $175)."""
    t = make_trader_with_adaptive(positions=[])
    for pid, (sym, notional, cls, entry, size) in enumerate(
        [
            (BTC, 189.0, "STRICT", 44007.0, 0.0043),
            (LTC, 181.0, "STRICT", 40.96, 4.41),
            (XRP, 175.0, "MEDIUM", 0.7687, 227.0),
        ],
        start=1,
    ):
        t.adaptive.record_trade_open(sym, notional, cls)
        t.open[pid] = lb.OpenPos(
            symbol=sym, side="buy", entry=entry, size=size, tp=entry * 1.03, sl=entry * 0.98,
            native_brackets=False,
        )
        t.ex._calls.clear()
        t.manage()

    assert t.open == {}
    assert t.adaptive.capital_allocator.current_positions_count == 0
    assert t.adaptive.capital_allocator.allocated_capital == pytest.approx(0.0)
    dot_cfg = au.get_symbol_config(DOT)
    can_open, reason = t.adaptive.capital_allocator.can_open_position(DOT, dot_cfg)
    assert can_open is True, f"Entries must NOT be frozen after 3 exchange closes: {reason}"


def test_defensive_ghost_sync_frees_stale_allocations():
    """Even if a ghost slot somehow existed in capital_allocator without self.open,
    reconcile clears it so the bot can never freeze."""
    t = make_trader_with_adaptive(positions=[])
    t.adaptive.record_trade_open(BTC, 189.0, "STRICT")
    t.adaptive.record_trade_open(LTC, 181.0, "STRICT")
    t.adaptive.record_trade_open(XRP, 175.0, "MEDIUM")
    # Simulate ghost state: self.open is empty, allocator still has 3 slots
    assert t.open == {}
    assert t.adaptive.capital_allocator.current_positions_count == 3

    t.manage()

    assert t.adaptive.capital_allocator.current_positions_count == 0
    assert t.adaptive.capital_allocator.allocated_capital == pytest.approx(0.0)
    assert t.adaptive.current_positions == {}
    can_open, reason = t.adaptive.capital_allocator.can_open_position(DOT, au.get_symbol_config(DOT))
    assert can_open is True, reason


def test_allocator_block_logs_warning_when_disagreeing_with_open(caplog):
    t = make_trader_with_adaptive(positions=[])
    t.adaptive.record_trade_open(BTC, 189.0, "STRICT")
    t.adaptive.record_trade_open(LTC, 181.0, "STRICT")
    t.adaptive.record_trade_open(XRP, 175.0, "MEDIUM")
    t.is_symbol_trading_hour = lambda s: True
    t.check_symbol_daily_limit = lambda s: True
    t.check_symbol_volume_requirement = lambda s: True

    with caplog.at_level(logging.WARNING):
        t._try_open_adaptive(DOT)

    assert any("ADAPTIVE ALLOCATOR BLOCK" in r.message for r in caplog.records)


def test_close_all_on_shutdown_remains_disabled():
    assert lb.CLOSE_ALL_ON_SHUTDOWN is False
