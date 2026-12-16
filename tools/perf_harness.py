"""Read-only timing harness for live_bot_v20 (perf/fast-loop).
Public market data = REAL Kraken Futures calls. Private calls are STUBBED (no API key is loaded,
BOT_MODE=paper) with throttle+latency emulation; every order method raises. Runs in a temp dir.
Usage: python harness.py <dir_with_live_bot_v20.py> <iterations>"""
import os, sys, time, json, collections
d = os.path.abspath(sys.argv[1]); n = int(sys.argv[2])
os.chdir(d); sys.path.insert(0, d)
import ccxt
K = ccxt.krakenfutures
PRIV_LAT = float(os.environ.get("PRIV_LAT", "0.35"))
calls = collections.Counter(); secs = collections.Counter()

def priv(self, result):
    self.throttle(1); self.lastRestRequestTimestamp = self.milliseconds(); time.sleep(PRIV_LAT)
    return result
def blocked(self, *a, **k):
    raise RuntimeError("ORDERS BLOCKED IN HARNESS")
K.fetch_balance = lambda self, params={}: priv(self, {"info": {"accounts": {"flex": {"portfolioValue": 722.0}}}, "total": {}, "free": {}})
K.fetch_positions = lambda self, symbols=None, params={}: priv(self, [])
K.fetch_open_orders = lambda self, symbol=None, since=None, limit=None, params={}: priv(self, [])
K.fetch_my_trades = lambda self, symbol=None, since=None, limit=None, params={}: priv(self, [])
K.fetch_order = lambda self, *a, **k: priv(self, {})
for m in ("create_order", "cancel_order", "edit_order", "cancel_all_orders", "create_orders", "set_leverage"):
    setattr(K, m, blocked)
def counted(name):
    orig = getattr(K, name)
    def w(self, *a, **k):
        t = time.time()
        try: return orig(self, *a, **k)
        finally: calls[name] += 1; secs[name] += time.time() - t
    setattr(K, name, w)
for m in ("fetch_ticker", "fetch_tickers", "fetch_ohlcv", "fetch_balance", "fetch_positions", "fetch_open_orders", "fetch_my_trades"):
    counted(m)

import live_bot_v20 as lb
assert lb.BOT_MODE == "paper" and not lb.API_KEY, "harness must run without keys"
lb.setup_logger("WARNING")
ex = lb.Exchange(); tr = lb.Trader(ex)
out = []
for i in range(n):
    calls.clear(); secs.clear()
    t0 = time.time()
    if hasattr(ex, "begin_iteration"): ex.begin_iteration()
    tr.check_connection_health(); tr.check_emergency_conditions()
    for s in ex.symbols:
        try: tr.try_open(s)
        except Exception as e: print("try_open err", s, type(e).__name__, str(e)[:80])
    if hasattr(ex, "invalidate_tickers"): ex.invalidate_tickers()
    try: tr.manage()
    except Exception as e: print("manage err", e)
    tr.heartbeat()
    dt = time.time() - t0
    out.append({"iter": i, "secs": round(dt, 2), "calls": dict(calls), "call_secs": {k: round(v, 2) for k, v in secs.items()}})
    print(json.dumps(out[-1])); sys.stdout.flush()
    time.sleep(2)
if hasattr(ex, "raw"):
    # equivalence check: bulk tickers vs single ticker
    bulk = ex.raw.fetch_tickers()
    for s in ex.symbols[:4]:
        one = ex.raw.fetch_ticker(s); b = bulk.get(s, {})
        print("EQ", s, {f: (one.get(f), b.get(f)) for f in ("last", "bid", "ask", "quoteVolume", "baseVolume")})
