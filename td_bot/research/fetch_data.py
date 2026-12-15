"""Fetch public Kraken Futures data: tickers, instruments, 1h candles, funding history."""
import json, time, os, sys, requests
BASE = "https://futures.kraken.com"
OUT = os.path.join(os.path.dirname(__file__), "..", "data")
os.makedirs(OUT, exist_ok=True)
S = requests.Session()

def get(url, **kw):
    for i in range(5):
        try:
            r = S.get(url, timeout=30, **kw)
            if r.status_code == 200:
                return r.json()
            time.sleep(1 + i)
        except Exception:
            time.sleep(1 + i)
    raise RuntimeError(url)

def main(min_vol_usd=2_000_000, days=730):
    t = get(BASE + "/derivatives/api/v3/tickers")["tickers"]
    ins = get(BASE + "/derivatives/api/v3/instruments")["instruments"]
    json.dump(t, open(f"{OUT}/tickers.json", "w"))
    json.dump(ins, open(f"{OUT}/instruments.json", "w"))
    pf = [x for x in t if x.get("symbol", "").startswith("PF_") and not x.get("suspended")]
    for x in pf:
        x["vol_usd"] = float(x.get("volumeQuote") or 0)
    pf.sort(key=lambda x: -x["vol_usd"])
    sel = [x["symbol"] for x in pf if x["vol_usd"] >= min_vol_usd]
    print(len(pf), "perps;", len(sel), "selected")
    now = int(time.time())
    start = now - days * 86400
    for sym in sel:
        fn = f"{OUT}/c1h_{sym}.json"
        if os.path.exists(fn):
            continue
        candles = []
        frm = start
        while frm < now:
            to = min(now, frm + 1900 * 3600)
            d = get(f"{BASE}/api/charts/v1/trade/{sym}/1h", params={"from": frm, "to": to})
            c = d.get("candles", [])
            candles += c
            frm = to
            time.sleep(0.15)
        dd = {}
        for c in candles:
            dd[int(c["time"])] = [float(c["open"]), float(c["high"]), float(c["low"]), float(c["close"]), float(c["volume"])]
        json.dump(sorted([[k] + v for k, v in dd.items()]), open(fn, "w"))
        f = get(BASE + "/derivatives/api/v4/historicalfundingrates", params={"symbol": sym})
        json.dump(f.get("rates", []), open(f"{OUT}/fund_{sym}.json", "w"))
        print(sym, len(dd), "candles", len(f.get("rates", [])), "funding")
    json.dump(sel, open(f"{OUT}/selected.json", "w"))

if __name__ == "__main__":
    main()
