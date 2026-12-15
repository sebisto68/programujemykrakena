"""Bug 002: reconcile in Trader.manage() treated a FAILED fetch_positions() as
"no positions": tracked positions were deleted (estimated PnL, streak update) and later
re-adopted as orphans with new SL/TP and lost trailing state."""
import ccxt
import live_bot_v20 as lb
import pytest

BTC = "BTC/USD:USD"


class FakeX:
    def __init__(self, positions=None, exc=None):
        self.positions = positions
        self.exc = exc
        self.calls = 0

    def fetch_positions(self, *a, **k):
        self.calls += 1
        if self.exc is not None:
            raise self.exc
        return self.positions


class FakeEx:
    def __init__(self, x):
        self.x = x
        self.rules = {}
        self.price_calls = 0

    def fetch_last_price(self, sym):
        # 1st call = per-position loop in manage(): return None so that loop just
        # 'continue's (isolates the reconcile block); later calls return a price.
        self.price_calls += 1
        return None if self.price_calls == 1 else 101.0


@pytest.fixture(autouse=True)
def _no_side_effects(monkeypatch):
    monkeypatch.setattr(lb, "db_log", lambda *a, **k: None)
    monkeypatch.setattr(lb.time, "sleep", lambda s: None)


def make_trader(x):
    t = lb.Trader.__new__(lb.Trader)
    t.ex = FakeEx(x)
    t.adaptive = None
    t.symbol_stats = {}
    t.symbol_trade_count_daily = {}
    t.daily_counter_reset_date = lb.get_utc_date()
    t.pnl_today = 0.0
    t.streak_losses = 0
    t.recovery_mode = False
    t.recovery_trades_remaining = 0
    t.symbol_last_close_time = {}
    t.symbol_cooldowns = {}
    t.cooldown_until = 0.0
    op = lb.OpenPos(symbol=BTC, side="buy", entry=100.0, size=1.0, tp=110.0, sl=95.0,
                    native_brackets=False, peak_price=105.0, trailing_active=True)
    t.open = {1: op}
    t.next_id = 2
    return t, op


@pytest.mark.parametrize("exc", [ccxt.NetworkError("down"), ccxt.RequestTimeout("timeout"),
                                 ccxt.ExchangeNotAvailable("503")])
def test_failed_fetch_keeps_tracked_positions(exc):
    t, op = make_trader(FakeX(exc=exc))
    t.manage()
    assert t.open == {1: op}, "failed fetch must not wipe tracked positions"
    assert op.sl == 95.0 and op.peak_price == 105.0 and op.trailing_active
    assert t.pnl_today == 0.0 and t.streak_losses == 0
    assert t.reconcile_fetch_failures == 1


def test_none_result_treated_as_failure():
    t, op = make_trader(FakeX(positions=None))
    t.manage()
    assert t.open == {1: op}


def test_consecutive_failures_counted_and_reset():
    x = FakeX(exc=ccxt.NetworkError("down"))
    t, op = make_trader(x)
    t.manage()
    t.ex.price_calls = 0
    t.manage()
    assert t.reconcile_fetch_failures == 2
    x.exc = None
    x.positions = [{"symbol": BTC, "contracts": 1.0, "side": "long", "entryPrice": 100.0}]
    t.ex.price_calls = 0
    t.manage()
    assert t.reconcile_fetch_failures == 0
    assert t.open == {1: op}


def test_successful_empty_fetch_still_reconciles_closure():
    # Legit behaviour preserved: exchange really has no position -> bot removes it.
    t, _op = make_trader(FakeX(positions=[]))
    t.manage()
    assert t.open == {}
    assert t.pnl_today == pytest.approx(1.0)  # (101-100)*1
