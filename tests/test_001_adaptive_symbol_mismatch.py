"""Bug 001: adaptive path placed an order on the iterated symbol using the best
queued signal of ANY symbol (its SL/TP/notional), live_bot_v20.py _try_open_adaptive."""
import time
from types import SimpleNamespace

import live_bot_v20 as lb
import pytest
from adaptive_universe import Signal, SignalPriorityQueue

SOL = "SOL/USD:USD"
ETH = "ETH/USD:USD"


class FakeAdaptive:
    """Mimics AdaptiveUniverseTrader: a queue of ready trade dicts, best score first."""

    def __init__(self, trades, side_for_current="buy"):
        self.trades = list(trades)
        self.side_for_current = side_for_current
        self.capital_allocator = SimpleNamespace(can_open_position=lambda s, c: (True, ""))
        self.opened = []

    def process_symbol(self, symbol, **kw):
        return self.side_for_current

    def get_next_trade(self, symbol=None):
        pool = [t for t in self.trades if symbol is None or t["symbol"] == symbol]
        if not pool:
            return None
        best = max(pool, key=lambda t: t["score"])
        self.trades.remove(best)
        return best

    def record_trade_open(self, sym, notional, cls):
        self.opened.append(sym)


class FakeX:
    def fetch_ticker(self, sym):
        return {"last": 100.0, "bid": 99.99, "ask": 100.01}


class FakeEx:
    def __init__(self):
        self.x = FakeX()
        self.rules = {}
        self.orders = []

    def fetch_last_price(self, sym):
        return 100.0

    def create_market(self, sym, side, size):
        self.orders.append((sym, side, size))
        return {"id": "o1"}

    def get_fill_info(self, sym, order, last):
        return last, self.orders[-1][2]

    def try_native_brackets(self, sym, side, size, tp, sl):
        return False, "", "sl-1"


def trade(sym, side, score, sl_pct, tp_pct, notional):
    return {"symbol": sym, "side": side, "score": score, "sl_pct": sl_pct, "tp_pct": tp_pct,
            "tp1_pct": tp_pct / 2, "notional": notional, "leverage": 2.0, "price": 100.0,
            "symbol_class": "TEST"}


@pytest.fixture
def trader(monkeypatch):
    monkeypatch.setattr(lb, "db_log", lambda *a, **k: None)
    monkeypatch.setattr(lb, "get_symbol_config", lambda s: SimpleNamespace(enabled=True, spread_max_pct=0.01))
    monkeypatch.setattr(lb, "TREND_HARD_BLOCK_PCT", 0.0)
    monkeypatch.setattr(lb, "TP1_DISTANCE_PCT", 0.05)
    monkeypatch.setattr(lb, "TP1_CLOSE_FRACTION", 0.5)
    monkeypatch.setattr(lb, "BRACKET_MODE", "algo")
    t = lb.Trader.__new__(lb.Trader)
    t.ex = FakeEx()
    t.open = {}
    t.next_id = 1
    t.symbol_trade_count_daily = {}
    t.last_trade_time = 0.0
    t.is_symbol_trading_hour = lambda s: True
    t.check_symbol_daily_limit = lambda s: True
    t.check_symbol_volume_requirement = lambda s: True
    t.est_atr = lambda s: 1.0
    t.fetch_ohlcv = lambda s, n=60: [{"open": 100 + i * 0.01, "high": 100.5 + i * 0.01, "low": 99.5 + i * 0.01,
                                      "close": 100 + i * 0.01, "volume": 1000.0} for i in range(60)]
    return t


def test_order_uses_own_symbol_signal_and_params(trader):
    # ETH has the better (stale) signal: SELL with 5% SL; SOL's own signal: BUY with 1% SL.
    trader.adaptive = FakeAdaptive([trade(ETH, "sell", 95, 0.05, 0.10, 500.0),
                                    trade(SOL, "buy", 70, 0.01, 0.02, 50.0)])
    trader._try_open_adaptive(SOL)

    assert len(trader.ex.orders) == 1
    sym, side, size = trader.ex.orders[0]
    assert (sym, side) == (SOL, "buy")
    assert size == pytest.approx(50.0 / 100.0, rel=1e-3)  # SOL's notional, not ETH's 500
    op = next(iter(trader.open.values()))
    assert op.symbol == SOL
    assert op.sl == pytest.approx(100.0 * (1 - 0.01))  # SOL's own SL, not ETH's 5%
    assert op.tp == pytest.approx(100.0 * (1 + 0.02))
    # ETH's signal must not be consumed by SOL's iteration
    assert [t["symbol"] for t in trader.adaptive.trades] == [ETH]


def test_no_order_when_only_other_symbols_signal(trader):
    trader.adaptive = FakeAdaptive([trade(ETH, "sell", 95, 0.05, 0.10, 500.0)])
    trader._try_open_adaptive(SOL)
    assert trader.ex.orders == []
    assert trader.open == {}


def test_side_mismatch_is_skipped(trader):
    # Own symbol, but the queued signal's side differs from the freshly computed side.
    trader.adaptive = FakeAdaptive([trade(SOL, "sell", 90, 0.01, 0.02, 50.0)], side_for_current="buy")
    trader._try_open_adaptive(SOL)
    assert trader.ex.orders == []


def _sig(sym, side, score):
    return Signal(symbol=sym, side=side, score=score, price=100.0, timestamp=time.time())


def test_queue_filters_by_symbol_and_keeps_others():
    q = SignalPriorityQueue()
    q.cooldown_between_signals_sec = 0
    assert q.add_signal(_sig(ETH, "sell", 95))
    assert q.add_signal(_sig(SOL, "buy", 70))
    assert q.add_signal(_sig(SOL, "buy", 80))
    best = q.get_best_signal(symbol=SOL)
    assert best.symbol == SOL and best.score == 80
    assert [s.symbol for s in q.queue] == [ETH]  # other symbol untouched, SOL duplicates dropped
    assert q.get_best_signal(symbol=SOL) is None
    assert q.get_best_signal().symbol == ETH  # legacy call (no symbol) unchanged


def test_queue_symbol_expired_signal_returns_none():
    q = SignalPriorityQueue()
    q.cooldown_between_signals_sec = 0
    q.add_signal(_sig(SOL, "buy", 90))
    q.queue[0].expires_at = time.time() - 1
    assert q.get_best_signal(symbol=SOL) is None
    assert q.queue == []
