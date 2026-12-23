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
