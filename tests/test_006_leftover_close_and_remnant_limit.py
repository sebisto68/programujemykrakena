"""Bug 006 (TD-10):
1) round_step() used math.floor(value / step) * step, which under IEEE-754 truncated
   exact multiples like 199.7 / 0.1 = 1996.9999999999998 -> 199.6 (and 188.6 -> 188.5),
   leaving 0.1 DOT on the exchange after TP2 close.
2) close_all() ignored the live exchange position size from fetch_positions() and sent
   stale op.size.
3) Adopted dust remnants (< REMNANT_NOTIONAL_USD) counted toward symbol_stats.trades
   (per-symbol daily limit) and cooldown when closed."""
import adaptive_universe as au
import live_bot_v20 as lb
import pytest

DOT = "DOT/USD:USD"
BTC = "BTC/USD:USD"


@pytest.mark.parametrize(
    "value,step,expected",
    [
        (199.7, 0.1, 199.7),   # exact case from 17.12 05:01 DOT id=6
        (188.6, 0.1, 188.6),   # exact case from 17.12 15:53 DOT id=10
        (0.3, 0.1, 0.3),
        (0.1, 0.1, 0.1),
        (199.79, 0.1, 199.7),  # non-multiple still floors safely
        (0.0043, 0.0001, 0.0043),
        (4.41, 0.01, 4.41),
        (14.9, 1.0, 14.0),
    ],
)
def test_round_step_decimal_no_ieee754_truncation(value, step, expected):
    assert lb.round_step(value, step) == pytest.approx(expected, abs=1e-12)


def test_round_step_force_int():
    assert lb.round_step(10.0, 1.0, force_int=True) == 10.0
    assert lb.round_step(10.9, 1.0, force_int=True) == 10.0


class FakeX:
    def __init__(self, positions=None):
        self.positions = positions if positions is not None else []
        self.orders = []

    def fetch_positions(self, *a, **k):
        return list(self.positions)

    def fetch_open_orders(self, sym):
        return []

    def create_order(self, sym, typ, side, amount, price=None, params=None):
        rec = {"symbol": sym, "type": typ, "side": side, "amount": amount, "params": params or {}}
        self.orders.append(rec)
        return {"id": "ord-1", **rec}


class FakeEx:
    def __init__(self, x, rules=None, last_price=0.55):
        self.x = x
        self.rules = rules or {DOT: lb.MarketRule(step=0.1, minAmt=0.1, contractSize=1.0)}
        self.last_price = last_price
        self.reduce_calls = []

    def _round_amount(self, sym, amount):
        r = self.rules.get(sym, lb.MarketRule())
        amt = max(amount, r.minAmt or r.step)
        return lb.round_step(amt, r.step, r.forceInt)

    def create_reduce_market(self, sym, side, amount, force_market=False):
        amt = self._round_amount(sym, amount)
        self.reduce_calls.append((sym, side, amount, amt, force_market))
        return {"id": "close-1", "amount": amt}

    def fetch_last_price(self, sym):
        return self.last_price

    def try_native_brackets(self, *a, **k):
        return (True, "", "sl-1")


@pytest.fixture(autouse=True)
def _no_side_effects(monkeypatch):
    monkeypatch.setattr(lb, "db_log", lambda *a, **k: None)
    monkeypatch.setattr(lb.time, "sleep", lambda s: None)


def make_trader(ex):
    t = lb.Trader.__new__(lb.Trader)
    t.ex = ex
    t.adaptive = au.AdaptiveUniverseTrader(
        total_capital=750.0, symbols=[DOT, BTC], max_positions=3, max_capital_utilization=0.75
    )
    t.symbol_stats = {DOT: lb.SymbolStats(DOT), BTC: lb.SymbolStats(BTC)}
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
    t.est_atr = lambda s: 0.005
    return t


def test_close_all_closes_entire_exchange_size_and_not_stale_memory_size():
    """Exchange has 199.7 DOT while tracked op.size drifted to 199.6:
    close_all must send exact 199.7 (not 199.6) so 0.0 DOT remains."""
    x = FakeX(positions=[{"symbol": DOT, "contracts": 199.7, "side": "long", "entryPrice": 0.5335}])
    ex = FakeEx(x, last_price=0.5485)
    t = make_trader(ex)
    t.adaptive.record_trade_open(DOT, 178.0, "STRONG")
    t.open[6] = lb.OpenPos(
        symbol=DOT, side="buy", entry=0.5335, size=199.6, tp=0.5484, sl=0.5403, native_brackets=False
    )

    t.close_all(6)

    assert len(ex.reduce_calls) == 1
    sym, side, raw_amt, rounded_amt, force_mkt = ex.reduce_calls[0]
    assert sym == DOT and side == "sell" and force_mkt is True
    assert raw_amt == pytest.approx(199.7)
    assert rounded_amt == pytest.approx(199.7)
    assert 6 not in t.open
    assert t.symbol_stats[DOT].trades == 1  # normal trade STILL counts toward daily limit


def test_adopt_classifies_dust_remnant_vs_normal_position():
    x = FakeX(positions=[])
    ex = FakeEx(x, last_price=0.548)
    t = make_trader(ex)

    # 0.1 DOT @ 0.5335 = $0.053 < REMNANT_NOTIONAL_USD ($15) -> remnant
    t.adopt_exchange_position(DOT, "buy", 0.1, 0.5335)
    assert len(t.open) == 1
    rem_op = next(iter(t.open.values()))
    assert rem_op.is_remnant is True

    # 300 DOT @ 0.5335 = $160.05 >= $15 -> normal adopted position
    t.open.clear()
    t.adopt_exchange_position(DOT, "buy", 300.0, 0.5335)
    full_op = next(iter(t.open.values()))
    assert full_op.is_remnant is False


def test_remnant_close_via_close_all_does_not_consume_daily_limit_or_cooldown():
    x = FakeX(positions=[{"symbol": DOT, "contracts": 0.1, "side": "long", "entryPrice": 0.5335}])
    ex = FakeEx(x, last_price=0.5520)
    t = make_trader(ex)
    t.open["rem-1"] = lb.OpenPos(
        symbol=DOT, side="buy", entry=0.5335, size=0.1, tp=0.552, sl=0.540,
        native_brackets=False, is_adopted=True, is_remnant=True,
    )

    t.close_all("rem-1")

    assert "rem-1" not in t.open
    assert t.symbol_stats[DOT].trades == 0
    assert DOT not in t.symbol_last_close_time


def test_remnant_close_via_reconcile_does_not_consume_daily_limit_cooldown_or_streak():
    x = FakeX(positions=[])
    ex = FakeEx(x, last_price=0.5200)  # slight loss on dust
    # Make first call in manage() return None to isolate reconcile block
    calls = {"n": 0}
    def _lp(sym):
        calls["n"] += 1
        return None if calls["n"] == 1 else 0.5200
    ex.fetch_last_price = _lp
    t = make_trader(ex)
    t.open["rem-2"] = lb.OpenPos(
        symbol=DOT, side="buy", entry=0.5335, size=0.1, tp=0.552, sl=0.527,
        native_brackets=False, is_adopted=True, is_remnant=True,
    )

    t.manage()

    assert "rem-2" not in t.open
    assert t.symbol_stats[DOT].trades == 0
    assert DOT not in t.symbol_last_close_time
    assert t.streak_losses == 0


def test_normal_adopted_position_close_still_counts_toward_daily_limit():
    x = FakeX(positions=[{"symbol": DOT, "contracts": 300.0, "side": "long", "entryPrice": 0.5335}])
    ex = FakeEx(x, last_price=0.5520)
    t = make_trader(ex)
    t.open["full-1"] = lb.OpenPos(
        symbol=DOT, side="buy", entry=0.5335, size=300.0, tp=0.552, sl=0.540,
        native_brackets=False, is_adopted=True, is_remnant=False,
    )

    t.close_all("full-1")

    assert t.symbol_stats[DOT].trades == 1
    assert DOT in t.symbol_last_close_time
