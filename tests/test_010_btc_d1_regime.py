"""Unit tests for Pakiet 5: BTC D1 SMA50 regime filter for donchian_1h_btc.
Covers:
- Default constants (DONCHIAN_BTC_D1_REGIME_FILTER=False, DONCHIAN_BTC_D1_SMA_PERIOD=50, DONCHIAN_SL_ATR_MULT=2.0)
- Strictly closed D1 candles only (time + 86_400_000 <= now_ms): zero look-ahead
- Regime direction ('buy' / 'sell' / None on insufficient data or error)
- 15-minute (900s) cache hit & refresh after expiry
- Gate in donchian_1h_btc (_try_open_adaptive): flag False makes zero D1 fetches & leaves behavior unchanged;
  flag True blocks on None or mismatch and allows on match.
"""
import pytest
import live_bot_v20 as bot

DAY_MS = 86_400_000


def _make_d1_bars(closes, start_ms=1_700_000_000_000):
    return [
        {"time": start_ms + i * DAY_MS, "open": c, "high": c, "low": c, "close": c, "vol": 100.0}
        for i, c in enumerate(closes)
    ]


def test_default_d1_regime_constants():
    assert bot.DONCHIAN_BTC_D1_REGIME_FILTER is False
    assert bot.DONCHIAN_BTC_D1_SMA_PERIOD == 50
    assert bot.DONCHIAN_SL_ATR_MULT == pytest.approx(2.0)


def test_evaluate_btc_d1_regime_no_lookahead():
    # 50 closed candles at 100.0 except last closed at 110.0 -> SMA50 = 100.2, last_close = 110.0 -> 'buy'
    closes = [100.0] * 49 + [110.0]
    start_ms = 1_700_000_000_000
    bars = _make_d1_bars(closes, start_ms=start_ms)
    # Add an UNCLOSED forming D1 candle crashing to 10.0 (would flip regime to 'sell' if leaked!)
    forming_ts = start_ms + 50 * DAY_MS
    bars.append({"time": forming_ts, "open": 110.0, "high": 110.0, "low": 10.0, "close": 10.0, "vol": 500.0})

    # At forming_ts + 12h: forming candle is NOT closed yet (forming_ts + DAY_MS > now_ms) -> MUST be excluded!
    now_midday = forming_ts + 12 * 3_600_000
    assert bot.evaluate_btc_d1_regime(bars, period=50, now_ms=now_midday) == "buy"

    # At forming_ts + 24h: candle is now closed -> regime flips to 'sell'
    now_closed = forming_ts + DAY_MS
    assert bot.evaluate_btc_d1_regime(bars, period=50, now_ms=now_closed) == "sell"

    # Insufficient closed candles (only 49 closed) -> returns None
    now_only_49 = start_ms + 49 * DAY_MS + 1000
    assert bot.evaluate_btc_d1_regime(bars, period=50, now_ms=now_only_49) is None


def test_get_btc_d1_regime_15m_cache_and_error_handling(monkeypatch):
    tr = bot.Trader.__new__(bot.Trader)
    start_ms = 1_700_000_000_000
    now_sec = (start_ms + 55 * DAY_MS) / 1000.0
    calls = []

    class _MockX:
        def __init__(self):
            self.fail = False
            self.last_close = 120.0
        def fetch_ohlcv(self, sym, timeframe="1d", limit=65):
            calls.append((sym, timeframe, limit))
            if self.fail:
                raise RuntimeError("kraken 503")
            closes = [100.0] * 49 + [self.last_close]
            return [[start_ms + i * DAY_MS, c, c, c, c, 10.0] for i, c in enumerate(closes)]

    class _MockEx:
        def __init__(self):
            self.x = _MockX()

    tr.ex = _MockEx()
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_SMA_PERIOD", 50)

    # First call fetches and caches 'buy'
    assert tr.get_btc_d1_regime(now_ts=now_sec) == "buy"
    assert len(calls) == 1
    assert calls[0][1] == "1d"

    # Within 15 minutes (899s): uses cache, no extra fetch even if exchange data changed
    tr.ex.x.last_close = 80.0
    assert tr.get_btc_d1_regime(now_ts=now_sec + 899.0) == "buy"
    assert len(calls) == 1

    # After 15 minutes (900s): refreshes cache and returns 'sell'
    assert tr.get_btc_d1_regime(now_ts=now_sec + 900.0) == "sell"
    assert len(calls) == 2

    # On fetch error after expiry: returns None (fails closed)
    tr.ex.x.fail = True
    assert tr.get_btc_d1_regime(now_ts=now_sec + 1800.0) is None
    assert len(calls) == 3


def test_donchian_1h_gate_flag_false_no_d1_fetch_and_flag_true_blocks_mismatch_or_none(monkeypatch):
    def _build_trader():
        tr = bot.Trader.__new__(bot.Trader)

        class _Alloc:
            def can_open_position(self, sym, cfg):
                return True, ""

        class _Adaptive:
            capital_allocator = _Alloc()

        class _MockEx:
            def fetch_last_price(self, sym):
                return 100.0

        tr.ex = _MockEx()
        tr.adaptive = _Adaptive()
        tr.open = {}
        tr.is_symbol_trading_hour = lambda sym: True
        tr.check_symbol_daily_limit = lambda sym: True
        tr.check_symbol_volume_requirement = lambda sym: True
        tr.maybe_refresh_adaptive_capital = lambda: None
        tr._donchian_last_bar_ts = {}

        d1_calls = []
        tr.fetch_ohlcv_1h = lambda sym, limit=80: [{"time": 1, "close": 100.0}]
        tr.get_btc_d1_regime = lambda now_ts=None: (d1_calls.append(1) or tr._test_d1_val)
        tr._test_d1_val = None
        return tr, d1_calls

    monkeypatch.setattr(bot, "SIGNAL_ENGINE", "donchian_1h_btc")
    monkeypatch.setattr(bot, "evaluate_btc_trend_1h", lambda bars: "buy")
    sig_calls = []
    monkeypatch.setattr(bot, "evaluate_donchian_1h_signal", lambda bars, trend: sig_calls.append(trend) or None)

    class _SymCfg:
        enabled = True

    monkeypatch.setattr(bot, "get_symbol_config", lambda sym: _SymCfg(), raising=False)

    # 1. Flag False: ZERO D1 fetches, proceeds to evaluate_donchian_1h_signal unchanged
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_REGIME_FILTER", False)
    tr1, d1_1 = _build_trader()
    sig_calls.clear()
    tr1._try_open_adaptive("ETH/USD:USD")
    assert d1_1 == []
    assert sig_calls == ["buy"]

    # 2. Flag True + D1 is None -> BLOCKS entry before evaluate_donchian_1h_signal
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_REGIME_FILTER", True)
    tr2, d1_2 = _build_trader()
    tr2._test_d1_val = None
    sig_calls.clear()
    tr2._try_open_adaptive("ETH/USD:USD")
    assert len(d1_2) == 1
    assert sig_calls == []

    # 3. Flag True + D1 mismatches 1h ('sell' != 'buy') -> BLOCKS entry
    tr3, d1_3 = _build_trader()
    tr3._test_d1_val = "sell"
    sig_calls.clear()
    tr3._try_open_adaptive("ETH/USD:USD")
    assert len(d1_3) == 1
    assert sig_calls == []

    # 4. Flag True + D1 matches 1h ('buy' == 'buy') -> ALLOWS proceeding to evaluate_donchian_1h_signal
    tr4, d1_4 = _build_trader()
    tr4._test_d1_val = "buy"
    sig_calls.clear()
    tr4._try_open_adaptive("ETH/USD:USD")
    assert len(d1_4) == 1
    assert sig_calls == ["buy"]


# ========== Cleanup: F1/F2/F3, NaN, equality, midnight, full path to create_market, TP triggerSignal ==========

def _d1_trader(closes_fn, start_ms=1_700_006_400_000):
    """Trader with mocked fetch_ohlcv('1d'); closes_fn() returns closes or raises."""
    tr = bot.Trader.__new__(bot.Trader)
    calls = []

    class _X:
        def fetch_ohlcv(self, sym, timeframe="1d", limit=65):
            calls.append(timeframe)
            closes = closes_fn()
            return [[start_ms + i * DAY_MS, c, c, c, c, 1.0] for i, c in enumerate(closes)]

    class _Ex:
        x = _X()

    tr.ex = _Ex()
    return tr, calls


def test_equality_close_eq_sma_and_nan_return_none():
    bars = _make_d1_bars([100.0] * 50)
    now = bars[-1]["time"] + DAY_MS
    assert bot.evaluate_btc_d1_regime(bars, period=50, now_ms=now) is None  # close == SMA -> None
    nan_bars = _make_d1_bars([100.0] * 49 + [float("nan")])
    assert bot.evaluate_btc_d1_regime(nan_bars, period=50, now_ms=now) is None
    none_bars = _make_d1_bars([100.0] * 49 + [110.0])
    none_bars[10]["close"] = None
    assert bot.evaluate_btc_d1_regime(none_bars, period=50, now_ms=now) is None


def test_midnight_boundary_inclusive_and_exclusive():
    bars = _make_d1_bars([100.0] * 49 + [110.0, 10.0])
    last_open = bars[-1]["time"]
    # exactly at close -> last candle included (regime flips to sell)
    assert bot.evaluate_btc_d1_regime(bars, period=50, now_ms=last_open + DAY_MS) == "sell"
    # 1 ms before close -> excluded
    assert bot.evaluate_btc_d1_regime(bars, period=50, now_ms=last_open + DAY_MS - 1) == "buy"


def test_f2_none_ttl_60s_and_valid_ttl_900s(monkeypatch):
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_SMA_PERIOD", 50)
    state = {"closes": [100.0] * 10}  # insufficient -> None
    tr, calls = _d1_trader(lambda: state["closes"])
    t0 = 1_800_000_000.0 - (1_800_000_000.0 % 86400) + 3600.0  # 01:00 UTC
    assert tr.get_btc_d1_regime(now_ts=t0) is None and len(calls) == 1
    assert tr.get_btc_d1_regime(now_ts=t0 + 59) is None and len(calls) == 1
    state["closes"] = [100.0] * 49 + [120.0]
    assert tr.get_btc_d1_regime(now_ts=t0 + 60) == "buy" and len(calls) == 2
    assert tr.get_btc_d1_regime(now_ts=t0 + 60 + 899) == "buy" and len(calls) == 2
    assert tr.get_btc_d1_regime(now_ts=t0 + 60 + 900) == "buy" and len(calls) == 3


def test_f1_error_cooldown_60s_and_one_fetch_per_iteration(monkeypatch):
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_SMA_PERIOD", 50)
    state = {"fail": True}

    def closes():
        if state["fail"]:
            raise RuntimeError("kraken 503")
        return [100.0] * 49 + [120.0]

    tr, calls = _d1_trader(closes)
    t0 = 1_800_000_000.0 - (1_800_000_000.0 % 86400) + 3600.0
    tr.iteration_count = 1
    assert tr.get_btc_d1_regime(now_ts=t0) is None and len(calls) == 1
    tr.iteration_count = 2
    state["fail"] = False
    assert tr.get_btc_d1_regime(now_ts=t0 + 30) is None and len(calls) == 1  # cooldown
    assert tr.get_btc_d1_regime(now_ts=t0 + 60) == "buy" and len(calls) == 2
    # Many symbols in the same iteration with no usable cache -> still max 1 fetch
    tr._btc_d1_regime_cache = None
    for k in range(5):
        tr.get_btc_d1_regime(now_ts=t0 + 61 + k)
    assert len(calls) == 2
    tr.iteration_count = 3
    assert tr.get_btc_d1_regime(now_ts=t0 + 70) == "buy" and len(calls) == 3


def test_f3_cache_invalidated_on_utc_day_change(monkeypatch):
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_SMA_PERIOD", 50)
    tr, calls = _d1_trader(lambda: [100.0] * 49 + [120.0])
    midnight = 1_800_000_000.0 - (1_800_000_000.0 % 86400) + 86400.0
    assert tr.get_btc_d1_regime(now_ts=midnight - 10) == "buy" and len(calls) == 1
    assert tr.get_btc_d1_regime(now_ts=midnight - 1) == "buy" and len(calls) == 1
    assert tr.get_btc_d1_regime(now_ts=midnight) == "buy" and len(calls) == 2  # new UTC day -> refetch


def _full_path_trader(d1_val):
    from unittest.mock import MagicMock
    tr = bot.Trader.__new__(bot.Trader)

    class _Alloc:
        available_capital = 1000.0
        total_capital = 1000.0
        positions = {}
        def can_open_position(self, sym, cfg):
            return True, ""

    class _Adaptive:
        capital_allocator = _Alloc()

    tr.adaptive = _Adaptive()
    tr.open = {}
    tr.is_symbol_trading_hour = lambda sym: True
    tr.check_symbol_daily_limit = lambda sym: True
    tr.check_symbol_volume_requirement = lambda sym: True
    tr.maybe_refresh_adaptive_capital = lambda: None
    tr._donchian_last_bar_ts = {}
    tr.fetch_ohlcv_1h = lambda sym, limit=80: [{"time": 1, "close": 100.0}]
    tr.d1_calls = []
    tr.get_btc_d1_regime = lambda now_ts=None: (tr.d1_calls.append(1) or d1_val)
    ex = MagicMock()
    ex.fetch_last_price = MagicMock(return_value=100.0)
    ex.x.fetch_ticker = MagicMock(return_value={"bid": 99.99, "ask": 100.01})
    ex.rules = {"ETH/USD:USD": bot.MarketRule(step=0.001, minAmt=0.001, precisionAmt=0.001)}
    ex.create_market = MagicMock(return_value=None)  # stop right after order call
    tr.ex = ex
    return tr


def test_full_path_signal_gate_to_create_market(monkeypatch):
    class _SymCfg:
        enabled = True
        spread_max_pct = 0.01
        min_notional = 10.0
        symbol_class = "test"

    monkeypatch.setattr(bot, "get_symbol_config", lambda sym: _SymCfg(), raising=False)
    monkeypatch.setattr(bot, "SIGNAL_ENGINE", "donchian_1h_btc")
    monkeypatch.setattr(bot, "evaluate_btc_trend_1h", lambda bars: "buy")
    monkeypatch.setattr(bot, "evaluate_donchian_1h_signal", lambda bars, trend: {
        "side": "buy", "sl_pct": 0.02, "tp1_pct": 0.02, "tp_pct": 0.04, "trail_gap_pct": 0.01, "bar_ts": 123,
    })

    # Flag False: create_market called, D1 never consulted (unchanged behavior)
    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_REGIME_FILTER", False)
    tr = _full_path_trader("sell")
    tr._try_open_adaptive("ETH/USD:USD")
    assert tr.ex.create_market.call_count == 1 and tr.d1_calls == []

    monkeypatch.setattr(bot, "DONCHIAN_BTC_D1_REGIME_FILTER", True)
    for d1, expected in (("buy", 1), ("sell", 0), (None, 0)):
        tr = _full_path_trader(d1)
        tr._try_open_adaptive("ETH/USD:USD")
        assert tr.ex.create_market.call_count == expected, d1
        assert len(tr.d1_calls) == 1


def test_tp_attempts_use_trigger_signal_offline_ccxt(monkeypatch):
    import ccxt
    kf = ccxt.krakenfutures()
    kf.markets = {"BTC/USD:USD": {
        "id": "PF_XBTUSD", "symbol": "BTC/USD:USD", "base": "BTC", "quote": "USD", "settle": "USD",
        "type": "swap", "swap": True, "precision": {"amount": 0.001, "price": 0.1},
        "limits": {"amount": {"min": 0.001}, "price": {"min": 0.1}},
    }}
    kf.markets_by_id = {"PF_XBTUSD": [kf.markets["BTC/USD:USD"]]}
    ex = bot.Exchange.__new__(bot.Exchange)
    ex.rules = {"BTC/USD:USD": bot.MarketRule(pstep=0.1, step=0.001, minAmt=0.001, precisionAmt=0.001)}
    captured = []

    class _W:
        def price_to_precision(self, sym, px):
            return kf.price_to_precision(sym, px)
        def create_order(self, sym, typ, side, amt, price, params):
            captured.append((typ, dict(params), kf.create_order_request(sym, typ, side, amt, price, dict(params))))
            if len(captured) == 1:
                raise RuntimeError("force 2nd attempt")
            return {"id": "tp-2"}
        def fetch_open_orders(self, sym):
            return [{"id": "tp-2", "reduceOnly": True, "type": "take_profit"}]

    ex.x = _W()
    monkeypatch.setattr(bot.time, "sleep", lambda s: None)
    ok, tp_id, _ = ex.try_native_brackets("BTC/USD:USD", "buy", 1.0, tp=101234.56, sl=None)
    assert ok is True and tp_id == "tp-2" and len(captured) == 2
    for typ, params, req in captured:
        assert "trigger" not in params and "stopPrice" not in params
        assert params["triggerSignal"] == bot.STOP_TRIGGER
        assert req["triggerSignal"] == params["triggerSignal"]
        assert "trigger" not in req
        assert req["reduceOnly"] is True
