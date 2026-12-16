"""fix/drawdown-trading-pnl (004): MAX_DRAWDOWN and the daily-loss basis are measured on
the bot's trading PnL (after fees, incl. unrealized), not on account equity that moves
with the prices of collateral coins (ALGO/XLM/XRP)."""
import inspect

import live_bot_v20 as lb
import pytest

# Real flex snapshot from the account (baseline 16.12.2026 07:02 UTC)
BASE_Q = {"ALGO": 2958.579881, "XLM": 2295.255156, "XRP": 223.56394563}
BASE_P = {"ALGO": 294.3964 / 2958.579881, "XLM": 266.2395 / 2295.255156, "XRP": 164.789 / 223.56394563}


def flex_balance(prices=None, qty=None, upnl=0.0, usd=0.0):
    prices = dict(BASE_P, **(prices or {}))
    qty = dict(BASE_Q, **(qty or {}))
    cur = {c: {"quantity": q, "value": q * prices[c], "collateral": q * prices[c] * 0.9}
           for c, q in qty.items()}
    if usd:
        cur["USD"] = {"quantity": usd, "value": usd}
    bv = sum(d["value"] for d in cur.values())
    pv = bv + upnl
    return {"info": {"accounts": {"flex": {
        "currencies": cur, "balanceValue": bv, "portfolioValue": pv,
        "pnl": upnl, "totalUnrealized": upnl, "type": "multiCollateralMarginAccount"}}}}


class FakeX:
    def __init__(self, bal):
        self.bal = bal
        self.orders = []

    def fetch_balance(self, *a, **k):
        if isinstance(self.bal, Exception):
            raise self.bal
        return self.bal

    def create_order(self, *a, **k):
        self.orders.append(a)
        return {"id": "x"}


class FakeEx:
    def __init__(self, x):
        self.x = x
        self.rules = {}

    def fetch_balance_usd(self):
        snap = lb.flex_collateral_snapshot(self.x.bal) if not isinstance(self.x.bal, Exception) else None
        if snap is None:
            return (0.0, 0.0)
        return (snap["pv"], snap["pv"])


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setattr(lb, "db_log", lambda *a, **k: None)
    monkeypatch.setattr(lb, "DRAWDOWN_BASIS", "trading_pnl")
    monkeypatch.setattr(lb, "MAX_DRAWDOWN_PCT", 0.12)
    monkeypatch.setattr(lb.time, "sleep", lambda s: None)


def make_trader(bal):
    t = lb.Trader.__new__(lb.Trader)
    x = FakeX(bal)
    t.ex = FakeEx(x)
    t.open = {}
    t.emergency_mode = False
    eq, _ = t.ex.fetch_balance_usd()
    t.peak_equity = eq
    t.tp_ledger = lb.TradingPnlLedger()
    t.shutdowns = []

    def _shutdown(reason):
        t.shutdowns.append(reason)
        t.emergency_mode = True
    t.emergency_shutdown = _shutdown
    return t, x


def set_bal(x, bal):
    x.bal = bal


def test_snapshot_parses_real_flex_structure():
    s = lb.flex_collateral_snapshot(flex_balance(upnl=-2.52))
    assert s is not None
    assert set(s["qty"]) == {"ALGO", "XLM", "XRP"}
    assert abs(s["bv"] - 725.4249) < 1e-3
    assert abs(s["pv"] - (725.4249 - 2.52)) < 1e-3
    assert lb.flex_collateral_snapshot({"info": {}}) is None
    assert lb.flex_collateral_snapshot({"total": {"USD": 100}}) is None


def test_collateral_price_drop_changes_equity_but_does_not_trip_drawdown():
    t, x = make_trader(flex_balance())
    assert t.check_emergency_conditions() is False
    basis = t.tp_ledger.basis
    # ALGO/XLM/XRP each fall 20% -> equity about -20%, no trades
    drop = {c: p * 0.80 for c, p in BASE_P.items()}
    set_bal(x, flex_balance(prices=drop))
    eq, _ = t.ex.fetch_balance_usd()
    assert (basis - eq) / basis > 0.12, "precondition: equity-based check would trip"
    assert t.check_emergency_conditions() is False
    assert t.shutdowns == [] and not t.emergency_mode
    assert abs(t.tp_ledger.equity - basis) < 1e-6
    assert t.tp_ledger.drawdown() == 0.0


def test_collateral_price_rise_does_not_mask_trading_losses():
    t, x = make_trader(flex_balance())
    t.check_emergency_conditions()
    basis = t.tp_ledger.basis
    # collateral +15% while trading lost 13% of basis (paid from XRP via conversion)
    rise = {c: p * 1.15 for c, p in BASE_P.items()}
    loss = 0.13 * basis
    xrp_new = BASE_Q["XRP"] - loss / rise["XRP"]
    set_bal(x, flex_balance(prices=rise, qty={"XRP": xrp_new}))
    eq, _ = t.ex.fetch_balance_usd()
    assert eq > basis, "precondition: equity is higher than at start"
    assert t.check_emergency_conditions() is True
    assert len(t.shutdowns) == 1 and "trading PnL" in t.shutdowns[0]


def test_realized_trading_losses_beyond_12pct_trip_drawdown():
    t, x = make_trader(flex_balance())
    t.check_emergency_conditions()
    basis = t.tp_ledger.basis
    # lose 11% (fees incl.): no trip
    set_bal(x, flex_balance(qty={"XRP": BASE_Q["XRP"] - 0.11 * basis / BASE_P["XRP"]}))
    assert t.check_emergency_conditions() is False
    # lose 12.5%: trip
    set_bal(x, flex_balance(qty={"XRP": BASE_Q["XRP"] - 0.125 * basis / BASE_P["XRP"]}))
    assert t.check_emergency_conditions() is True
    assert len(t.shutdowns) == 1


def test_unrealized_losses_count_toward_trading_drawdown():
    t, x = make_trader(flex_balance())
    t.check_emergency_conditions()
    basis = t.tp_ledger.basis
    set_bal(x, flex_balance(upnl=-0.13 * basis))
    assert t.check_emergency_conditions() is True


def test_drawdown_is_measured_from_peak_trading_equity():
    t, x = make_trader(flex_balance())
    t.check_emergency_conditions()
    basis = t.tp_ledger.basis
    # +10% profit -> new peak
    set_bal(x, flex_balance(qty={"XRP": BASE_Q["XRP"] + 0.10 * basis / BASE_P["XRP"]}))
    assert t.check_emergency_conditions() is False
    peak = t.tp_ledger.peak
    assert abs(peak - 1.10 * basis) < 1e-6
    # back to start = -9.1% from peak: no trip; -12.5% from peak: trip
    set_bal(x, flex_balance())
    assert t.check_emergency_conditions() is False
    set_bal(x, flex_balance(qty={"XRP": BASE_Q["XRP"] + (peak * 0.875 - basis) / BASE_P["XRP"]}))
    assert t.check_emergency_conditions() is True


def test_fees_paid_via_usd_conversion_are_counted():
    led = lb.TradingPnlLedger()
    led.update(lb.flex_collateral_snapshot(flex_balance()))
    # fee 0.5 USD paid by converting XRP -> USD and spending USD (USD back to 0)
    led.update(lb.flex_collateral_snapshot(flex_balance(qty={"XRP": BASE_Q["XRP"] - 0.5 / BASE_P["XRP"]})))
    assert abs(led.realized + 0.5) < 1e-9


def test_replay_real_account_snapshots_15_12_to_16_12():
    """Between the 15.12 18:43 UTC and 16.12 07:02 UTC balance snapshots the account log
    shows realized PnL -0.8993, fees 1.0206, funding -0.0079 (USD) and XRP -2.60036."""
    import json
    import os
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    a = os.path.join(root, "data", "baseline_20261215T184334Z", "balance.json")
    b = os.path.join(root, "data", "baseline_20261216T070255Z", "balance.json")
    if not (os.path.exists(a) and os.path.exists(b)):
        pytest.skip("baseline snapshots not available")
    led = lb.TradingPnlLedger()
    with open(a) as fa, open(b) as fb:
        led.update(lb.flex_collateral_snapshot(json.load(fa)))
        led.update(lb.flex_collateral_snapshot(json.load(fb)))
    expected = -0.8993 - 1.0206 - 0.0079 + (-2.5237 - 0.0)
    assert abs((led.equity - led.basis) - expected) < 0.05


def test_missing_flex_falls_back_to_equity_check():
    t, x = make_trader(flex_balance())
    # no flex account in balance: old equity logic applies
    set_bal(x, {"total": {"USD": 1000.0}})
    t.ex.fetch_balance_usd = lambda: (1000.0, 1000.0)
    t.peak_equity = 1000.0
    assert t.check_emergency_conditions() is False
    t.ex.fetch_balance_usd = lambda: (850.0, 850.0)
    assert t.check_emergency_conditions() is True


def test_equity_mode_switch_restores_old_behaviour(monkeypatch):
    monkeypatch.setattr(lb, "DRAWDOWN_BASIS", "equity")
    t, x = make_trader(flex_balance())
    t.check_emergency_conditions()
    drop = {c: p * 0.80 for c, p in BASE_P.items()}
    set_bal(x, flex_balance(prices=drop))
    assert t.check_emergency_conditions() is True


def _daily_limit_trader(bal, pnl_today):
    t, x = make_trader(bal)
    t.cooldown_until = 0.0
    t.symbol_last_close_time = {}
    t.symbol_trade_count_daily = {}
    t.last_trade_time = 0.0
    t.last_testnet_fallback_ts = 0.0
    t.last_equity_warning_ts = 0.0
    t.pnl_today = pnl_today
    t.streak_losses = 0
    t.recovery_mode = False
    t.recovery_trades_remaining = 0
    t._loss_guard_logged_active = False
    return t, x


def test_daily_loss_limit_uses_trading_basis_not_collateral_value(monkeypatch):
    monkeypatch.setattr(lb, "DAILY_LOSS_LIMIT_P", 0.06)
    start = flex_balance()
    basis = lb.flex_collateral_snapshot(start)["pv"]
    # pnl_today = -5% of basis: under the 6% limit
    t, x = _daily_limit_trader(start, -0.05 * basis)
    assert t.can_open_more(None) is True
    # collateral drops 20%: equity-based limit would be 6% of 0.8*basis = 4.8% -> would block.
    drop = {c: p * 0.80 for c, p in BASE_P.items()}
    set_bal(x, flex_balance(prices=drop))
    eq, _ = t.ex.fetch_balance_usd()
    assert -0.05 * basis < -0.06 * eq, "precondition: old equity basis would block"
    assert t.can_open_more(None) is True
    # -6.5% of basis: blocked regardless of collateral prices
    t.pnl_today = -0.065 * basis
    assert t.can_open_more(None) is False


def test_close_all_paths_stay_disabled():
    src = inspect.getsource(lb)
    assert "self.session_pnl = " not in src, "session_pnl must stay uninitialized (deferred fix)"
    assert lb.CLOSE_ALL_ON_SHUTDOWN is False
    # the new code adds no close_all calls
    new_src = inspect.getsource(lb.TradingPnlLedger) + inspect.getsource(lb.Trader._check_drawdown_trading_pnl)
    assert "close_all" not in new_src
