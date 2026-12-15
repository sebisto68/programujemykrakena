"""Fee-aware backtest for td-bot candidate strategies on Kraken Futures perps.
No look-ahead: signals computed on closed bars, filled at the NEXT bar open.
"""
import json, os, itertools, math, sys
import numpy as np
D = os.path.join(os.path.dirname(__file__), "..", "data")
TAKER, MAKER, SLIP = 0.0005, 0.0002, 0.0003
ALLOC, RISK_USD, NOTIONAL_CAP, MAX_POS = 250.0, 2.5, 150.0, 2
HIS = {"ETH","SOL","ADA","XRP","ATOM","DOT","XBT","LTC","LINK","UNI","AVAX","DOGE","MATIC"}
OOS_START = 1781481600000  # 15.06.2026 00:00 UTC (ms)

def load(sym, tf_h=4):
    c = np.array(json.load(open(f"{D}/c1h_{sym}.json")), dtype=float)
    f = json.load(open(f"{D}/fund_{sym}.json"))
    import datetime as dt
    fmap = {int(dt.datetime.fromisoformat(r["timestamp"].replace("Z", "+00:00")).timestamp()*1000): r["relativeFundingRate"] for r in f}
    fmean = float(np.mean(list(fmap.values()))) if fmap else 0.0
    fund1h = np.array([fmap.get(int(t), fmean) for t in c[:, 0]])
    # resample to tf_h bars aligned to UTC
    key = (c[:, 0] // (tf_h*3600000)).astype(np.int64)
    out, fsum = [], []
    i = 0
    n = len(c)
    while i < n:
        j = i
        while j < n and key[j] == key[i]:
            j += 1
        seg = c[i:j]
        out.append([key[i]*tf_h*3600000, seg[0,1], seg[:,2].max(), seg[:,3].min(), seg[-1,4], seg[:,5].sum()])
        fsum.append(fund1h[i:j].sum())
        i = j
    return np.array(out), np.array(fsum)

def ema(x, n):
    a = 2/(n+1); o = np.empty_like(x); o[0] = x[0]
    for i in range(1, len(x)): o[i] = a*x[i] + (1-a)*o[i-1]
    return o

def atr(b, n=14):
    h, l, c = b[:,2], b[:,3], b[:,4]
    pc = np.concatenate([[c[0]], c[:-1]])
    tr = np.maximum(h-l, np.maximum(abs(h-pc), abs(l-pc)))
    return ema(tr, n)

def sim_symbol(sym, b, fund, p):
    """Donchian breakout + EMA trend filter, ATR stop, chandelier trail, optional TP.
    Returns trade list dicts (entry_t, exit_t, pnl, fee, fund, side)."""
    N, ema_n, k_sl, k_tr, tp_r, side_mode = p["N"], p["ema"], p["k_sl"], p["k_tr"], p["tp_r"], p["sides"]
    o, h, l, c = b[:,1], b[:,2], b[:,3], b[:,4]
    e = ema(c, ema_n); a = atr(b)
    trades = []
    pos = None
    start = max(N, ema_n) + 1
    for i in range(start, len(b)):
        if pos is not None:
            # funding accrues for this bar (long pays positive)
            pos["fund"] += -pos["dir"] * fund[i] * pos["notional"]
            exit_px, how = None, None
            # stop first (conservative), gap-aware
            if pos["dir"] == 1:
                if o[i] <= pos["sl"]: exit_px, how = o[i], "sl"
                elif l[i] <= pos["sl"]: exit_px, how = pos["sl"], "sl"
                elif pos["tp"] and h[i] >= pos["tp"]: exit_px, how = max(pos["tp"], o[i]), "tp"
            else:
                if o[i] >= pos["sl"]: exit_px, how = o[i], "sl"
                elif h[i] >= pos["sl"]: exit_px, how = pos["sl"], "sl"
                elif pos["tp"] and l[i] <= pos["tp"]: exit_px, how = min(pos["tp"], o[i]), "tp"
            if exit_px is not None:
                if how == "sl":
                    exit_px *= (1 - pos["dir"]*SLIP); fee_r = TAKER
                else:
                    fee_r = MAKER
                qty = pos["notional"]/pos["entry"]
                pnl = pos["dir"]*(exit_px - pos["entry"])*qty
                fee = pos["fee"] + fee_r*exit_px*qty
                trades.append(dict(sym=sym, t0=pos["t0"], t1=b[i,0], dir=pos["dir"], gross=pnl, fee=fee, fund=pos["fund"], how=how, notional=pos["notional"]))
                pos = None
            else:
                # trail on close (exchange SL gets moved; effective next bar)
                if k_tr > 0:
                    if pos["dir"] == 1:
                        pos["sl"] = max(pos["sl"], c[i] - k_tr*a[i])
                    else:
                        pos["sl"] = min(pos["sl"], c[i] + k_tr*a[i])
                continue
        # entry signal on bar i-1 close -> fill at open of i
        j = i - 1
        hh = h[j-N:j].max(); ll = l[j-N:j].min()
        d = 0
        if c[j] > hh and c[j] > e[j] and side_mode in ("both", "long"): d = 1
        elif c[j] < ll and c[j] < e[j] and side_mode in ("both", "short"): d = -1
        if d == 0 or a[j] <= 0: continue
        entry = o[i]*(1 + d*SLIP)
        sl_dist = k_sl*a[j]
        stop_pct = sl_dist/entry
        if stop_pct <= 0.002: continue
        notional = min(RISK_USD/stop_pct, NOTIONAL_CAP)
        sl = entry - d*sl_dist
        tp = entry + d*tp_r*sl_dist if tp_r > 0 else 0.0
        pos = dict(t0=b[i,0], dir=d, entry=entry, sl=sl, tp=tp, notional=notional, fee=TAKER*notional, fund=0.0)
        # same-bar stop check
        if (d == 1 and l[i] <= sl) or (d == -1 and h[i] >= sl):
            exit_px = sl*(1 - d*SLIP); qty = notional/entry
            trades.append(dict(sym=sym, t0=b[i,0], t1=b[i,0], dir=d, gross=d*(exit_px-entry)*qty, fee=pos["fee"]+TAKER*exit_px*qty, fund=0.0, how="sl", notional=notional))
            pos = None
    return trades

def portfolio(all_trades, max_pos=MAX_POS):
    """Enforce max concurrent positions in chronological order (first come first served)."""
    all_trades.sort(key=lambda t: (t["t0"], t["sym"]))
    open_, taken = [], []
    for t in all_trades:
        open_ = [x for x in open_ if x["t1"] > t["t0"]]
        if len(open_) < max_pos and all(x["sym"] != t["sym"] for x in open_):
            open_.append(t); taken.append(t)
    return taken

def stats(tr):
    if not tr: return dict(n=0, net=0, fees=0, wr=0, pf=0, mdd=0, gross=0, fund=0)
    tr = sorted(tr, key=lambda t: t["t1"])
    nets = np.array([t["gross"] - t["fee"] + t["fund"] for t in tr])
    eq = np.cumsum(nets); peak = np.maximum.accumulate(np.concatenate([[0], eq]))[1:]
    mdd = float((peak - eq).max())
    w = nets[nets > 0].sum(); ls = -nets[nets < 0].sum()
    return dict(n=len(tr), net=round(float(nets.sum()),2), gross=round(sum(t["gross"] for t in tr),2), fees=round(sum(t["fee"] for t in tr),2), fund=round(sum(t["fund"] for t in tr),2),
                wr=round(float((nets>0).mean()*100),1), pf=round(float(w/ls) if ls > 0 else 99,2), mdd=round(mdd,2))

def run(syms, p, tf=4, cache={}):
    allt = []
    for s in syms:
        k = (s, tf)
        if k not in cache: cache[k] = load(s, tf)
        b, f = cache[k]
        allt += sim_symbol(s, b, f, p)
    return allt

def split(tr):
    return [t for t in tr if t["t0"] < OOS_START], [t for t in tr if t["t0"] >= OOS_START]
