"""Tests for Pakiet 1 (fees/funding logging, filter throttling, volume key fix, 503 backoff)
and Pakiet 2 (1h Donchian(20) + BTC trend filter + ATR SL/TP + dynamic capital + Option B sizing).
"""
import json
import sqlite3
import time
from types import SimpleNamespace

import ccxt
import pytest

import adaptive_universe as au
import live_bot_v20 as bot


def _make_1h_bars(closes, start_ts_ms=1_700_000_000_000, spread=0.01):
    bars = []
    for idx, c in enumerate(closes):
        bars.append({
            "time": start_ts_ms + idx * 3_600_000,
            "open": c,
            "high": c * (1.0 + spread),
            "low": c * (1.0 - spread),
            "close": c,
            "vol": 1000.0,
            "volume": 1000.0,
        })
    return bars


# ---------------------------------------------------------------------------
# Pakiet 1: SignalScorer volume key fix & expanded symbol classes
# ---------------------------------------------------------------------------

def test_signal_scorer_supports_vol_key():
    scorer = au.SignalScorer()
    # 20 bars using 'vol' (as returned by live_bot_v20.fetch_ohlcv), last bar = 3x spike
    ohlcv_high = [
        {"open": 100, "high": 101, "low": 99, "close": 100.5, "vol": 100.0}
        for _ in range(19)
    ] + [{"open": 100.5, "high": 102, "low": 100, "close": 101.8, "vol": 300.0}]

    ohlcv_low = [
        {"open": 100, "high": 101, "low": 99, "close": 100.5, "vol": 100.0}
        for _ in range(19)
    ] + [{"open": 100.5, "high": 102, "low": 100, "close": 101.8, "vol": 20.0}]

    ema_s = [101.0, 102.0]
    ema_l = [100.0, 100.5]
    rsi_v = [48.0, 52.0]

    sig_hi = scorer.calculate_score("ETH/USD:USD", "buy", ohlcv_high, {"last": 101.8}, ema_s, ema_l, rsi_v, 1.5)
    sig_lo = scorer.calculate_score("ETH/USD:USD", "buy", ohlcv_low, {"last": 101.8}, ema_s, ema_l, rsi_v, 1.5)
    assert sig_hi.score > sig_lo.score, "High 'vol' spike must score higher than low 'vol'"


def test_default_symbol_classes_include_new_liquid_pairs():
    for sym in ("ENA/USD:USD", "NEAR/USD:USD", "SUI/USD:USD", "ZEC/USD:USD"):
        assert sym in au.DEFAULT_SYMBOL_CLASSES
        cfg = au.get_symbol_config(sym)
        assert cfg.enabled is True


# ---------------------------------------------------------------------------
# Pakiet 1: Filter DB log throttling & HTTP 503 bounded backoff
# ---------------------------------------------------------------------------

def test_filter_event_throttling(monkeypatch):
    tr = bot.Trader.__new__(bot.Trader)
    tr._filter_db_log_last = {}
    monkeypatch.setattr(bot, "FILTER_DB_LOG_THROTTLE_SEC", 3600)

    t0 = 10_000.0
    assert tr._should_log_filter_event("volume_filter", "ATOM/USD:USD", now=t0) is True
    assert tr._should_log_filter_event("volume_filter", "ATOM/USD:USD", now=t0 + 15) is False
    assert tr._should_log_filter_event("volume_filter", "ATOM/USD:USD", now=t0 + 3599) is False
    # Different symbol or different kind is independent
    assert tr._should_log_filter_event("daily_limit", "ATOM/USD:USD", now=t0 + 15) is True
    assert tr._should_log_filter_event("volume_filter", "DOT/USD:USD", now=t0 + 15) is True
    # After 3600s, allowed again
    assert tr._should_log_filter_event("volume_filter", "ATOM/USD:USD", now=t0 + 3600) is True


def test_hours_filter_db_log_throttled(monkeypatch):
    tr = bot.Trader.__new__(bot.Trader)
    tr.emergency_mode = False
    tr.open = {}
    tr.cooldown_until = 0.0
    tr.symbol_last_close_time = {}
    tr.symbol_trade_count_daily = {}
    tr.last_trade_time = 0.0
    tr.last_testnet_fallback_ts = 0.0
    tr.last_equity_warning_ts = 0.0
    tr.pnl_today = 0.0
    tr.streak_losses = 0
    tr._loss_guard_logged_active = False
    tr.recovery_mode = False
    tr.recovery_trades_remaining = 0
    tr._filter_db_log_last = {}
    tr._already_open_on = lambda sym: False
    tr.is_symbol_trading_hour = lambda sym: False

    class _DummyEx:
        def fetch_balance_usd(self):
            return 1000.0, {}

    tr.ex = _DummyEx()

    now_box = [10_000.0]
    monkeypatch.setattr(bot.time, "time", lambda: now_box[0])
    monkeypatch.setattr(bot, "FILTER_DB_LOG_THROTTLE_SEC", 3600)

    logged = []
    monkeypatch.setattr(
        bot,
        "db_log",
        lambda event, sym="", *args, **kwargs: logged.append((event, sym, args, kwargs)),
    )

    # First call outside trading hours logs once
    assert tr.can_open_more("ENA/USD:USD") is False
    assert len(logged) == 1
    assert logged[0][0] == "hours_filter"
    assert logged[0][1] == "ENA/USD:USD"
    assert logged[0][2][-1] == {"reason": "outside_trading_hours", "throttled_sec": 3600}

    # Repeated calls within throttle window are suppressed
    now_box[0] = 10_015.0
    assert tr.can_open_more("ENA/USD:USD") is False
    now_box[0] = 13_599.0
    assert tr.can_open_more("ENA/USD:USD") is False
    assert len(logged) == 1

    # Different symbol within the same window logs independently once
    assert tr.can_open_more("NEAR/USD:USD") is False
    assert tr.can_open_more("NEAR/USD:USD") is False
    assert len(logged) == 2
    assert logged[1][1] == "NEAR/USD:USD"

    # Once throttle window elapses, original symbol logs again
    now_box[0] = 13_600.0
    assert tr.can_open_more("ENA/USD:USD") is False
    assert len(logged) == 3
    assert logged[2][1] == "ENA/USD:USD"


def test_http_503_detection_and_bounded_backoff():
    assert bot.is_http_503_error(ccxt.ExchangeNotAvailable("503 Service Unavailable")) is True
    assert bot.is_http_503_error(RuntimeError("No server is available to handle this request")) is True
    assert bot.is_http_503_error(ValueError("bad price")) is False

    assert bot.compute_503_backoff(1) == 5.0
    assert bot.compute_503_backoff(2) == 15.0
    assert bot.compute_503_backoff(3) == 30.0
    assert bot.compute_503_backoff(10) == 30.0


# ---------------------------------------------------------------------------
# Pakiet 1: Per-trade fee, funding & net_pnl logging (live + safe fallback)
# ---------------------------------------------------------------------------

def test_fetch_recent_trade_costs_exchange_and_fallback():
    tr = bot.Trader.__new__(bot.Trader)
    now_s = 1_700_000_100.0

    # Exchange returns 2 fills with fee & funding
    fake_trades = [
        {"timestamp": int((now_s + 1) * 1000), "fee": {"cost": 0.09}, "info": {"realized_funding": 0.01}},
        {"timestamp": int((now_s + 50) * 1000), "fee": {"cost": 0.11}, "info": {"realized_funding": -0.002}},
    ]
    tr.ex = SimpleNamespace(x=SimpleNamespace(fetch_my_trades=lambda sym, since=None, limit=30: fake_trades))
    c = tr.fetch_recent_trade_costs("ETH/USD:USD", since_ts=now_s, expected_notional=200.0, sides=2)
    assert c["fee_source"] == "exchange"
    assert c["fills_count"] == 2
    assert c["fee"] == pytest.approx(0.20, abs=1e-6)
    assert c["funding"] == pytest.approx(0.008, abs=1e-6)

    # Exchange raises -> safe fallback, never crashes
    def _boom(*a, **k):
        raise RuntimeError("API timeout")

    tr.ex = SimpleNamespace(x=SimpleNamespace(fetch_my_trades=_boom))
    c_fb = tr.fetch_recent_trade_costs("ETH/USD:USD", since_ts=now_s, expected_notional=200.0, sides=2)
    assert c_fb["fee_source"] == "estimated"
    assert c_fb["fee"] == pytest.approx(200.0 * bot.TAKER_FEE_FALLBACK_RATE * 2, abs=1e-6)
    assert c_fb["funding"] == 0.0


def test_close_all_logs_fee_funding_and_net_pnl(monkeypatch, tmp_path):
    db_file = str(tmp_path / "test_fees.sqlite")
    monkeypatch.setattr(bot, "DB_PATH", db_file)
    bot.db_init(db_file)

    tr = bot.Trader.__new__(bot.Trader)
    op = bot.OpenPos(
        symbol="ETH/USD:USD", side="buy", entry=2000.0, size=0.1,
        tp=2100.0, sl=1950.0, native_brackets=False, opened_at=1_700_000_000.0,
    )
    tr.open = {1: op}
    tr.symbol_stats = {}
    tr.symbol_last_close_time = {}
    tr.adaptive = None

    fake_ex_x = SimpleNamespace(
        fetch_positions=lambda: [{"symbol": "ETH/USD:USD", "contracts": 0.1}],
        fetch_my_trades=lambda sym, since=None, limit=30: [
            {"timestamp": 1_700_000_010_000, "fee": {"cost": 0.10}, "info": {"realized_funding": 0.02}},
            {"timestamp": 1_700_000_090_000, "fee": {"cost": 0.10}, "info": {"realized_funding": 0.0}},
        ],
    )
    tr.ex = SimpleNamespace(
        x=fake_ex_x,
        rules={"ETH/USD:USD": bot.MarketRule(step=0.001, minAmt=0.001, contractSize=1.0)},
        fetch_last_price=lambda sym: 2050.0,
        create_reduce_market=lambda sym, opp, qty, force_market=True: {"id": "o1"},
    )

    tr.close_all(1)
    assert 1 not in tr.open

    conn = sqlite3.connect(db_file)
    row = conn.execute("SELECT kind, symbol, pnl, extra FROM events WHERE kind='close'").fetchone()
    conn.close()
    assert row is not None
    extra = json.loads(row[3])
    assert row[2] == pytest.approx(5.0, abs=1e-6)  # (2050 - 2000) * 0.1
    assert extra["fee"] == pytest.approx(0.20, abs=1e-6)
    assert extra["funding"] == pytest.approx(0.02, abs=1e-6)
    assert extra["net_pnl"] == pytest.approx(5.0 - 0.20 + 0.02, abs=1e-6)
    assert extra["fee_source"] == "exchange"


# ---------------------------------------------------------------------------
# Pakiet 2: Donchian(20) 1h + BTC trend filter + ATR SL/TP + no lookahead
# ---------------------------------------------------------------------------

def test_completed_bars_1h_drops_forming_candle():
    base = 1_700_000_000_000
    bars = _make_1h_bars([100.0, 101.0, 102.0], start_ts_ms=base)
    # 10 minutes after bar[2] opened -> bar[2] is still forming, must be dropped
    now_ms = bars[-1]["time"] + 600_000
    closed = bot.completed_bars_1h(bars, now_ms=now_ms)
    assert len(closed) == 2
    assert closed[-1]["time"] == bars[1]["time"]

    # 61 minutes after bar[2] opened -> bar[2] is completed, kept
    closed_all = bot.completed_bars_1h(bars, now_ms=bars[-1]["time"] + 3_660_000)
    assert len(closed_all) == 3


def test_btc_trend_and_donchian_1h_signal_alignment():
    # Uptrend BTC closes (60 completed bars)
    btc_up = _make_1h_bars([40000 + i * 50 for i in range(60)])
    now_after = btc_up[-1]["time"] + 4_000_000
    assert bot.evaluate_btc_trend_1h(btc_up, now_ms=now_after) == "buy"

    # Downtrend BTC closes
    btc_dn = _make_1h_bars([50000 - i * 50 for i in range(60)])
    assert bot.evaluate_btc_trend_1h(btc_dn, now_ms=now_after) == "sell"

    # Symbol breaking out ABOVE 20-bar high
    sym_closes = [100.0 + i * 0.2 for i in range(59)] + [125.0]
    sym_bars = _make_1h_bars(sym_closes, spread=0.01)

    sig_long = bot.evaluate_donchian_1h_signal(sym_bars, btc_trend="buy", now_ms=now_after)
    assert sig_long is not None
    assert sig_long["side"] == "buy"
    assert bot.DONCHIAN_SL_MIN_PCT <= sig_long["sl_pct"] <= bot.DONCHIAN_SL_MAX_PCT
    assert sig_long["tp_pct"] > sig_long["tp1_pct"] > sig_long["sl_pct"]
    assert sig_long["trail_gap_pct"] >= 0.006

    # Counter-trend BTC ('sell') MUST block a long breakout
    assert bot.evaluate_donchian_1h_signal(sym_bars, btc_trend="sell", now_ms=now_after) is None

    # Symbol breaking out BELOW 20-bar low
    sym_dn_closes = [150.0 - i * 0.2 for i in range(59)] + [115.0]
    sym_dn_bars = _make_1h_bars(sym_dn_closes, spread=0.01)
    sig_short = bot.evaluate_donchian_1h_signal(sym_dn_bars, btc_trend="sell", now_ms=now_after)
    assert sig_short is not None
    assert sig_short["side"] == "sell"
    assert bot.evaluate_donchian_1h_signal(sym_dn_bars, btc_trend="buy", now_ms=now_after) is None


# ---------------------------------------------------------------------------
# Pakiet 2: 1h cache, dynamic capital refresh, and end-to-end Option B open
# ---------------------------------------------------------------------------

def test_fetch_ohlcv_1h_caches_within_hour():
    calls = []

    def _fake_fetch(sym, timeframe="1h", limit=80):
        calls.append((sym, timeframe, limit))
        return [[1_700_000_000_000 + i * 3_600_000, 10, 11, 9, 10.5, 100] for i in range(60)]

    tr = bot.Trader.__new__(bot.Trader)
    tr._ohlcv_1h_cache = {}
    tr.ex = SimpleNamespace(x=SimpleNamespace(fetch_ohlcv=_fake_fetch))

    b1 = tr.fetch_ohlcv_1h("ETH/USD:USD", limit=80)
    b2 = tr.fetch_ohlcv_1h("ETH/USD:USD", limit=80)
    assert len(b1) == 60
    assert len(b2) == 60
    assert len(calls) == 1, "Second call in same hour must use 1h cache"


def test_maybe_refresh_adaptive_capital_throttled_and_guarded(monkeypatch):
    tr = bot.Trader.__new__(bot.Trader)
    tr._last_capital_refresh_ts = 0.0
    tr.adaptive = au.AdaptiveUniverseTrader(total_capital=700.0, symbols=["ETH/USD:USD"], max_positions=4)

    equities = [788.5, 810.0, 0.0]
    tr.ex = SimpleNamespace(fetch_balance_usd=lambda: (equities.pop(0), {}))
    monkeypatch.setattr(bot, "CAPITAL_REFRESH_INTERVAL_SEC", 300)

    # 1st call refreshes 700 -> 788.5
    assert tr.maybe_refresh_adaptive_capital() == pytest.approx(788.5)
    assert tr.adaptive.capital_allocator.total_capital == pytest.approx(788.5)

    # 2nd immediate call is throttled (does not consume 810.0)
    assert tr.maybe_refresh_adaptive_capital() is None
    assert tr.adaptive.capital_allocator.total_capital == pytest.approx(788.5)

    # Force refresh -> 810.0
    assert tr.maybe_refresh_adaptive_capital(force=True) == pytest.approx(810.0)
    assert tr.adaptive.capital_allocator.total_capital == pytest.approx(810.0)

    # Force refresh with invalid equity (0.0) -> ignored, keeps 810.0
    assert tr.maybe_refresh_adaptive_capital(force=True) is None
    assert tr.adaptive.capital_allocator.total_capital == pytest.approx(810.0)


def test_open_adaptive_donchian_1h_btc_end_to_end(monkeypatch, tmp_path):
    db_file = str(tmp_path / "test_donchian.sqlite")
    monkeypatch.setattr(bot, "DB_PATH", db_file)
    bot.db_init(db_file)
    monkeypatch.setattr(bot, "SIGNAL_ENGINE", "donchian_1h_btc")
    monkeypatch.setattr(bot, "DONCHIAN_TRADE_NOTIONAL_USD", 200.0)
    monkeypatch.setattr(bot, "MAX_OPEN_POSITIONS", 4)
    monkeypatch.setattr(bot, "BRACKET_MODE", "algo")

    # Build completed 1h bars (timestamps > 2h in the past so all 60 bars are completed)
    past_start = int((time.time() - 70 * 3600) * 1000)
    btc_bars = _make_1h_bars([40000 + i * 50 for i in range(60)], start_ts_ms=past_start)
    ena_bars = _make_1h_bars([0.10 + i * 0.0005 for i in range(59)] + [0.16], start_ts_ms=past_start, spread=0.01)

    tr = bot.Trader.__new__(bot.Trader)
    tr.open = {}
    tr.next_id = 1
    tr.symbol_stats = {}
    tr.symbol_trade_count_daily = {}
    tr.symbol_last_close_time = {}
    tr.last_trade_time = 0.0
    tr._filter_db_log_last = {}
    tr._ohlcv_1h_cache = {}
    tr._donchian_last_bar_ts = {}
    tr._last_capital_refresh_ts = time.time()
    tr.adaptive = au.AdaptiveUniverseTrader(
        total_capital=788.0,
        symbols=["ENA/USD:USD", "ETH/USD:USD", "SOL/USD:USD", "ADA/USD:USD"],
        max_positions=4,
        max_capital_utilization=0.75,
    )

    orders_placed = []
    tr.ex = SimpleNamespace(
        x=SimpleNamespace(
            fetch_ticker=lambda sym: {"bid": 0.1599, "ask": 0.1601, "last": 0.16, "quoteVolume": 6_000_000},
        ),
        rules={"ENA/USD:USD": bot.MarketRule(step=1.0, minAmt=1.0, contractSize=1.0, forceInt=True)},
        fetch_last_price=lambda sym: 0.16,
        fetch_balance_usd=lambda: (788.0, {}),
        create_market=lambda sym, side, size: orders_placed.append((sym, side, size)) or {"id": "m1"},
        get_fill_info=lambda sym, order, last: (0.16, orders_placed[-1][2]),
        try_native_brackets=lambda sym, side, qty, tp=None, sl=None: (False, "", "sl-1"),
    )
    tr.fetch_ohlcv_1h = lambda sym, limit=80: btc_bars if sym == bot.DONCHIAN_BTC_SYMBOL else ena_bars
    tr.is_symbol_trading_hour = lambda sym: True
    tr.check_symbol_daily_limit = lambda sym: True
    tr.check_symbol_volume_requirement = lambda sym: True

    tr._try_open_adaptive("ENA/USD:USD")
    assert len(orders_placed) == 1
    assert orders_placed[0][0] == "ENA/USD:USD"
    assert orders_placed[0][1] == "buy"
    # ~200 USD / 0.16 = 1250 contracts
    assert orders_placed[0][2] == pytest.approx(1250.0)
    assert 1 in tr.open
    assert tr.open[1].trail_gap_pct > 0
    assert tr.symbol_trade_count_daily["ENA/USD:USD"] == 1
    assert "ENA/USD:USD" in tr.adaptive.capital_allocator.positions

    # Calling again on the same 1h bar must NOT re-enter even if position were cleared
    tr.adaptive.capital_allocator.deallocate("ENA/USD:USD")
    tr._try_open_adaptive("ENA/USD:USD")
    assert len(orders_placed) == 1, "Must not re-enter on the exact same completed 1h candle"
