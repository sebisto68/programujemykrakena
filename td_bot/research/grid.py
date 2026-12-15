import json, itertools, sys
sys.path.insert(0, __import__("os").path.dirname(__file__))
from backtest import *
sel = json.load(open(f"{D}/selected.json"))
EXCL_X = {"NVDAX","MSTRX","SOXL","ANTX","RIVER","XAG"}  # tokenized stocks / too short history
base = lambda s: s[3:-3]
UNIV = [s for s in sel if base(s) not in HIS and base(s) not in EXCL_X]
print("universe", [base(s) for s in UNIV])
res = []
for tf in (4, 1):
    for N, em, ksl, ktr, tpr, sides in itertools.product((20, 40, 60), (100, 200), (2.0, 3.0), (0, 3.0, 4.0), (0, 3.0), ("both", "short")):
        if ktr == 0 and tpr == 0: continue
        p = dict(N=N, ema=em, k_sl=ksl, k_tr=ktr, tp_r=tpr, sides=sides)
        tr = run(UNIV, p, tf)
        ins, oos = split(tr)
        si, so = stats(portfolio(ins)), stats(portfolio(oos))
        res.append(dict(tf=tf, p=p, IS=si, OOS=so))
json.dump(res, open(f"{D}/grid_results.json", "w"))
print(len(res), "configs")
# rank on IS only (no peeking): require n>=40, rank by PF then net
cand = [r for r in res if r["IS"]["n"] >= 40]
cand.sort(key=lambda r: (r["IS"]["pf"], r["IS"]["net"]), reverse=True)
for r in cand[:15]:
    print(r["tf"], r["p"], "IS", r["IS"], "| OOS", r["OOS"])
