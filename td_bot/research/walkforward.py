import json, itertools, sys, os
sys.path.insert(0, os.path.dirname(__file__))
from backtest import *
import numpy as np
res = json.load(open(f"{D}/grid_results.json"))
r4 = [r for r in res]
print("by IS net (n>=40):")
c = sorted([r for r in r4 if r["IS"]["n"] >= 40], key=lambda r: r["IS"]["net"], reverse=True)
for r in c[:6]: print(r["tf"], r["p"], "IS", r["IS"]["net"], r["IS"]["pf"], r["IS"]["n"], "| OOS", r["OOS"])
pfs = np.array([r["OOS"]["pf"] for r in r4 if r["OOS"]["n"] >= 15])
print("share of configs with OOS PF>1:", round(float((pfs > 1).mean()), 2), "of", len(pfs), "; >=1.2:", round(float((pfs >= 1.2).mean()), 2))
print("tf4 share PF>1:", round(float(np.mean([r["OOS"]["pf"] > 1 for r in r4 if r["tf"] == 4 and r["OOS"]["n"] >= 15])), 2), " tf1:", round(float(np.mean([r["OOS"]["pf"] > 1 for r in r4 if r["tf"] == 1 and r["OOS"]["n"] >= 15])), 2))

# ---- walk-forward: 4 folds of 3 months, train = all data before fold (expanding, >= 12 months)
sel = json.load(open(f"{D}/selected.json"))
EXCL_X = {"NVDAX","MSTRX","SOXL","ANTX","RIVER","XAG"}
UNIV = [s for s in sel if s[3:-3] not in HIS and s[3:-3] not in EXCL_X]
MS_D = 86400000
END = 1797379200000  # 15.12.2026
folds = [(END - (4-k)*91*MS_D, END - (3-k)*91*MS_D) for k in range(4)]
grid = []
for N, em, ksl, ktr, tpr, sides in itertools.product((20, 40, 60), (100, 200), (2.0, 3.0), (0, 3.0, 4.0), (0, 3.0), ("both", "short")):
    if ktr == 0 and tpr == 0: continue
    grid.append(dict(N=N, ema=em, k_sl=ksl, k_tr=ktr, tp_r=tpr, sides=sides))
cache = {}
alltr = [run(UNIV, p, 4, cache) for p in grid]
for crit in ("net", "pf"):
    oos_all = []
    for (a, b) in folds:
        best, bs = None, None
        for p, tr in zip(grid, alltr):
            s = stats(portfolio([t for t in tr if t["t0"] < a]))
            if s["n"] < 40: continue
            key = s[crit]
            if bs is None or key > bs: best, bs = (p, tr), key
        p, tr = best
        f = portfolio([t for t in tr if a <= t["t0"] < b])
        print(crit, "fold", a, "chosen", p, "OOS", stats(f))
        oos_all += f
    print("WALK-FORWARD", crit, "aggregated OOS:", stats(oos_all))
