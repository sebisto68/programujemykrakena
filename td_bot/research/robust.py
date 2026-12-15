import json, sys, os
sys.path.insert(0, os.path.dirname(__file__))
import backtest as B
from backtest import *
sel = json.load(open(f"{D}/selected.json"))
EXCL_X = {"NVDAX","MSTRX","SOXL","ANTX","RIVER","XAG"}
UNIV = [s for s in sel if s[3:-3] not in HIS and s[3:-3] not in EXCL_X]
ALLU = [s for s in sel if s[3:-3] not in EXCL_X]
P = dict(N=20, ema=200, k_sl=2.0, k_tr=0, tp_r=3.0, sides="both")
def show(tag, u=UNIV, p=P):
    tr = run(u, p, 4); i, o = split(tr)
    print(tag, "IS", stats(portfolio(i)), "| OOS", stats(portfolio(o)))
show("BASE")
B.TAKER, B.SLIP = 0.001, 0.0006; show("COSTx2"); B.TAKER, B.SLIP = 0.0005, 0.0003
show("ALL_UNIVERSE", ALLU)
for k, v in [("N", 15), ("N", 30), ("k_sl", 1.5), ("k_sl", 2.5), ("tp_r", 2.5), ("tp_r", 4.0), ("ema", 150)]:
    q = dict(P); q[k] = v; show(f"{k}={v}", UNIV, q)
q = dict(P); q["sides"] = "long"; show("LONG_ONLY", UNIV, q)
q = dict(P); q["sides"] = "short"; show("SHORT_ONLY", UNIV, q)
tr = portfolio(split(run(UNIV, P, 4))[1])
import collections
by = collections.defaultdict(float)
for t in tr: by[t["sym"]] += t["gross"] - t["fee"] + t["fund"]
print("OOS by symbol", {k[3:-3]: round(v, 1) for k, v in sorted(by.items(), key=lambda x: -x[1])})
print("avg notional", round(sum(t["notional"] for t in tr)/len(tr), 1))
