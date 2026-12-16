"""perf/fast-loop: CachedExchangeProxy serves read-only market data once per loop
iteration, delegates everything else 1:1, invalidates on order calls and uses a
shorter timeout only for market-data calls."""
import ccxt
import pytest
import live_bot_v20 as lb


class FakeRaw:
    def __init__(self):
        self.timeout = 30000
        self.calls = []
        self.timeouts_seen = []
        self.now_s = 1_700_000_000
        self.fail_bulk = False
        self.markets = {"BTC/USD:USD": {}}

    def parse_timeframe(self, tf):
        return 60

    def fetch_tickers(self, symbols=None, params={}):
        self.calls.append("fetch_tickers")
        self.timeouts_seen.append(self.timeout)
        if self.fail_bulk:
            raise ccxt.RequestTimeout("bulk timeout")
        return {"BTC/USD:USD": {"symbol": "BTC/USD:USD", "last": 100.0, "bid": 99.0, "ask": 101.0, "quoteVolume": 5e6},
                "ETH/USD:USD": {"symbol": "ETH/USD:USD", "last": 10.0, "bid": 9.9, "ask": 10.1, "quoteVolume": 4e6}}

    def fetch_ticker(self, symbol, params={}):
        self.calls.append(("fetch_ticker", symbol))
        self.timeouts_seen.append(self.timeout)
        return {"symbol": symbol, "last": 1.0, "bid": 0.9, "ask": 1.1}

    def fetch_ohlcv(self, symbol, timeframe="1m", since=None, limit=None, params={}):
        self.calls.append(("fetch_ohlcv", symbol, limit))
        self.timeouts_seen.append(self.timeout)
        # ccxt window semantics: candles in [now - limit*60, now], last "limit" of them
        start = self.now_s - 60 * limit
        bars = [[(start + 60 * i) * 1000, 1, 2, 0.5, float(start // 60 + i), 10] for i in range(limit + 1)]
        return bars[-limit:]

    def fetch_balance(self, params={}):
        self.calls.append("fetch_balance")
        self.timeouts_seen.append(self.timeout)
        return {"info": {"accounts": {"flex": {"portfolioValue": 700.0}}}}

    def fetch_positions(self, symbols=None, params={}):
        self.calls.append("fetch_positions")
        self.timeouts_seen.append(self.timeout)
        return []

    def create_order(self, *a, **k):
        self.calls.append("create_order")
        self.timeouts_seen.append(self.timeout)
        return {"id": "1"}


@pytest.fixture
def px():
    raw = FakeRaw()
    clock = {"t": float(raw.now_s)}
    p = lb.CachedExchangeProxy(raw, md_timeout_ms=10000, ticker_ttl=10, ohlcv_ttl=20,
                               balance_ttl=10, clock=lambda: clock["t"])
    p.begin_iteration()
    return p, raw, clock


def test_tickers_fetched_once_per_iteration(px):
    p, raw, _ = px
    for _ in range(4):
        assert p.fetch_ticker("BTC/USD:USD")["last"] == 100.0
        assert p.fetch_ticker("ETH/USD:USD")["bid"] == 9.9
    assert raw.calls == ["fetch_tickers"]
    p.begin_iteration()
    p.fetch_ticker("BTC/USD:USD")
    assert raw.calls == ["fetch_tickers", "fetch_tickers"]


def test_ticker_returned_copy_cannot_poison_cache(px):
    p, raw, _ = px
    t = p.fetch_ticker("BTC/USD:USD")
    t["last"] = -1
    assert p.fetch_ticker("BTC/USD:USD")["last"] == 100.0


def test_ticker_ttl_expires_within_iteration(px):
    p, raw, clock = px
    p.fetch_ticker("BTC/USD:USD")
    clock["t"] += 11
    p.fetch_ticker("BTC/USD:USD")
    assert raw.calls.count("fetch_tickers") == 2


def test_unknown_symbol_and_bulk_failure_fall_back_to_single_call(px):
    p, raw, _ = px
    assert p.fetch_ticker("SOL/USD:USD")["last"] == 1.0
    assert raw.calls == ["fetch_tickers", ("fetch_ticker", "SOL/USD:USD")]
    p.begin_iteration()
    raw.calls.clear()
    raw.fail_bulk = True
    p.fetch_ticker("BTC/USD:USD")
    p.fetch_ticker("ETH/USD:USD")
    # bulk tried once per iteration, then old per-symbol behaviour
    assert raw.calls == ["fetch_tickers", ("fetch_ticker", "BTC/USD:USD"), ("fetch_ticker", "ETH/USD:USD")]


def test_invalidate_tickers_forces_fresh_prices_for_manage(px):
    p, raw, _ = px
    p.fetch_ticker("BTC/USD:USD")
    p.invalidate_tickers()
    p.fetch_ticker("BTC/USD:USD")
    assert raw.calls.count("fetch_tickers") == 2


def test_ohlcv_cached_and_smaller_limits_sliced_like_ccxt(px):
    p, raw, _ = px
    b60 = p.fetch_ohlcv("BTC/USD:USD", timeframe="1m", limit=60)
    b60b = p.fetch_ohlcv("BTC/USD:USD", timeframe="1m", limit=60)
    b10 = p.fetch_ohlcv("BTC/USD:USD", timeframe="1m", limit=10)
    b30 = p.fetch_ohlcv("BTC/USD:USD", "1m", limit=30)
    assert raw.calls == [("fetch_ohlcv", "BTC/USD:USD", 60)]
    assert b60 == b60b and len(b60) == 60
    assert b10 == raw.fetch_ohlcv("BTC/USD:USD", limit=10)
    assert b30 == raw.fetch_ohlcv("BTC/USD:USD", limit=30)
    # larger limit than cached -> real fetch
    raw.calls.clear()
    p.fetch_ohlcv("BTC/USD:USD", limit=100)
    assert raw.calls == [("fetch_ohlcv", "BTC/USD:USD", 100)]


def test_ohlcv_new_iteration_refetches(px):
    p, raw, _ = px
    p.fetch_ohlcv("BTC/USD:USD", limit=60)
    p.begin_iteration()
    p.fetch_ohlcv("BTC/USD:USD", limit=60)
    assert raw.calls.count(("fetch_ohlcv", "BTC/USD:USD", 60)) == 2


def test_balance_cached_and_deep_copied(px):
    p, raw, _ = px
    b = p.fetch_balance()
    b["info"]["accounts"]["flex"]["portfolioValue"] = 1
    for _ in range(12):
        assert p.fetch_balance()["info"]["accounts"]["flex"]["portfolioValue"] == 700.0
    assert raw.calls == ["fetch_balance"]


def test_order_call_invalidates_cache_and_is_delegated(px):
    p, raw, _ = px
    p.fetch_balance(); p.fetch_ticker("BTC/USD:USD"); p.fetch_ohlcv("BTC/USD:USD", limit=60)
    assert p.create_order("BTC/USD:USD", "market", "buy", 1) == {"id": "1"}
    p.fetch_balance(); p.fetch_ticker("BTC/USD:USD"); p.fetch_ohlcv("BTC/USD:USD", limit=60)
    assert raw.calls.count("fetch_balance") == 2
    assert raw.calls.count("fetch_tickers") == 2
    assert raw.calls.count(("fetch_ohlcv", "BTC/USD:USD", 60)) == 2


def test_private_calls_not_cached_and_keep_original_timeout(px):
    p, raw, _ = px
    p.fetch_positions(); p.fetch_positions()
    assert raw.calls == ["fetch_positions", "fetch_positions"]
    assert raw.timeouts_seen == [30000, 30000]
    p.create_order("BTC/USD:USD", "market", "buy", 1)
    assert raw.timeouts_seen[-1] == 30000


def test_market_data_uses_short_timeout_and_restores(px):
    p, raw, _ = px
    p.fetch_ticker("BTC/USD:USD")
    p.fetch_ohlcv("BTC/USD:USD", limit=60)
    assert raw.timeouts_seen == [10000, 10000]
    assert raw.timeout == 30000


def test_timeout_restored_after_exception(px):
    p, raw, _ = px
    raw.fail_bulk = True
    p.fetch_ticker("BTC/USD:USD")
    assert raw.timeout == 30000


def test_exceptions_propagate_like_before():
    class R(FakeRaw):
        def fetch_ohlcv(self, *a, **k):
            raise ccxt.RequestTimeout("x")
    raw = R()
    p = lb.CachedExchangeProxy(raw)
    with pytest.raises(ccxt.RequestTimeout):
        p.fetch_ohlcv("BTC/USD:USD", limit=60)


def test_attribute_access_and_set_delegate(px):
    p, raw, _ = px
    assert p.markets is raw.markets
    p.some_option = 5
    assert raw.some_option == 5


def test_stats_and_format(px):
    p, raw, _ = px
    p.fetch_ticker("BTC/USD:USD"); p.fetch_ticker("ETH/USD:USD"); p.fetch_positions()
    stats = p.begin_iteration()
    assert stats["fetch_tickers"][0] == 1 and stats["fetch_positions"][0] == 1
    assert stats["_cache_hits"][0] == 2
    s = lb.format_api_stats(stats)
    assert "api 2 calls" in s and "cache hits 2" in s


def test_exchange_fetch_last_price_through_proxy_single_bulk_call():
    raw = FakeRaw()
    ex = lb.Exchange.__new__(lb.Exchange)
    ex.raw = raw
    ex.x = lb.CachedExchangeProxy(raw)
    ex.begin_iteration()
    assert ex.fetch_last_price("BTC/USD:USD") == 100.0
    assert ex.fetch_last_price("ETH/USD:USD") == 10.0
    assert ex.fetch_balance_usd() == (700.0, 700.0)
    assert ex.fetch_balance_usd() == (700.0, 700.0)
    assert raw.calls == ["fetch_tickers", "fetch_balance"]
