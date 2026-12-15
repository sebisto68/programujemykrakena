#!/usr/bin/env python3
"""Offline analysis of raw account log -> round-trip trades + baseline metrics.
Input: data/probe/account_log_all_raw.json (full raw account log incl. position legs).
Output: data/baseline_metrics.json, data/round_trips.csv
"""
import json, csv, os, math, statistics, collections
from datetime import datetime, timezone
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
D = os.path.join(ROOT, "data")
L = json.load(open(os.path.join(D, "probe", "account_log_all_raw.json")))
L.sort(key=lambda x: x["id"])

def ts(x): return datetime.fromisoformat(x["date"].replace("Z", "+00:00"))

# pair position legs with cash legs by execution
cash = {}
for x in L:
    if x["info"] == "futures trade" and x["asset"] == "usd":
        cash[x["execution"]] = x

pos = collections.defaultdict(float)
open_rt = {}
trips = []
fills = []
for x in L:
    if x["info"] != "futures trade" or x["asset"] == "usd":
        continue
    c = x["contract"]
    delta = float(x["new_balance"]) - float(x["old_balance"])
    k = cash.get(x["execution"], {})
    rpnl = float(k.get("realized_pnl") or 0.0)
    fee = float(k.get("fee") or 0.0)
    fund = float(k.get("realized_funding") or 0.0)
    px = float(x.get("trade_price") or 0.0)
    before = pos[c]
    after = before + delta
    fills.append({"id": x["id"], "date": x["date"], "contract": c, "delta": delta, "price": px,
                  "pos_before": before, "pos_after": after, "realized_pnl": rpnl, "fee": fee, "funding": fund})
    if abs(before) < 1e-12 and abs(after) > 1e-12:
        open_rt[c] = {"contract": c, "open_time": x["date"], "side": "long" if after > 0 else "short",
                      "entry_qty": abs(delta), "entry_notional": abs(delta) * px, "max_qty": abs(after),
                      "gross_pnl": 0.0, "fees": 0.0, "funding": 0.0, "fills": 0, "exit_qty": 0.0, "exit_notional": 0.0}
    rt = open_rt.get(c)
    if rt is None:
        # position existed before log start
        pos[c] = after
        continue
    rt["fills"] += 1
    rt["gross_pnl"] += rpnl
    rt["fees"] += fee
    rt["funding"] += fund
    rt["max_qty"] = max(rt["max_qty"], abs(after))
    if abs(before) > 1e-12 and (delta * before > 0):
        rt["entry_qty"] += abs(delta); rt["entry_notional"] += abs(delta) * px
    elif delta * before < 0:
        rt["exit_qty"] += min(abs(delta), abs(before)); rt["exit_notional"] += min(abs(delta), abs(before)) * px
    pos[c] = after
    if abs(after) < 1e-9 or (before * after < 0):
        rt["close_time"] = x["date"]
        rt["net_pnl"] = rt["gross_pnl"] - rt["fees"] + rt["funding"]
        rt["avg_entry"] = rt["entry_notional"] / rt["entry_qty"] if rt["entry_qty"] else None
        rt["avg_exit"] = rt["exit_notional"] / rt["exit_qty"] if rt["exit_qty"] else None
        rt["hold_min"] = (ts(x) - datetime.fromisoformat(rt["open_time"].replace("Z", "+00:00"))).total_seconds() / 60
        trips.append(rt)
        del open_rt[c]
        if before * after < 0:  # flip -> start new rt with remainder
            open_rt[c] = {"contract": c, "open_time": x["date"], "side": "long" if after > 0 else "short",
                          "entry_qty": abs(after), "entry_notional": abs(after) * px, "max_qty": abs(after),
                          "gross_pnl": 0.0, "fees": 0.0, "funding": 0.0, "fills": 0, "exit_qty": 0.0, "exit_notional": 0.0}

funding_total = 0.0
funding_by_c = collections.Counter()
for x in L:
    if x["info"] == "funding rate change" and x["asset"] == "usd":
        v = float(x["new_balance"]) - float(x["old_balance"])
        funding_total += v
        funding_by_c[x["contract"]] += v

def metrics(trs):
    n = len(trs)
    if n == 0: return {}
    nets = [t["net_pnl"] for t in trs]
    wins = [v for v in nets if v > 0]; losses = [v for v in nets if v <= 0]
    gp, gl = sum(wins), -sum(losses)
    eq = 0; peak = 0; mdd = 0
    for v in nets:
        eq += v; peak = max(peak, eq); mdd = max(mdd, peak - eq)
    return {
        "trades": n, "wins": len(wins), "losses": len(losses),
        "win_rate_pct": round(100 * len(wins) / n, 2),
        "gross_pnl_usd": round(sum(t["gross_pnl"] for t in trs), 2),
        "fees_usd": round(sum(t["fees"] for t in trs), 2),
        "funding_in_trades_usd": round(sum(t["funding"] for t in trs), 4),
        "net_pnl_usd": round(sum(nets), 2),
        "profit_factor": round(gp / gl, 3) if gl > 0 else None,
        "expectancy_usd": round(sum(nets) / n, 4),
        "avg_win_usd": round(gp / len(wins), 4) if wins else None,
        "avg_loss_usd": round(-gl / len(losses), 4) if losses else None,
        "max_drawdown_usd_closed_trades": round(mdd, 2),
        "avg_hold_min": round(statistics.mean(t["hold_min"] for t in trs), 1),
        "median_hold_min": round(statistics.median(t["hold_min"] for t in trs), 1),
        "avg_entry_notional_usd": round(statistics.mean(t["entry_notional"] for t in trs), 2),
        "longs": sum(1 for t in trs if t["side"] == "long"),
        "shorts": sum(1 for t in trs if t["side"] == "short"),
    }

out = {"overall": metrics(trips)}
out["overall"]["funding_payments_usd_total"] = round(funding_total, 4)
out["overall"]["net_pnl_incl_funding_payments_usd"] = round(out["overall"]["net_pnl_usd"] + funding_total, 2)
out["overall"]["fills"] = len(fills)
out["overall"]["first_fill_utc"] = fills[0]["date"] if fills else None
out["overall"]["last_fill_utc"] = fills[-1]["date"] if fills else None
out["overall"]["open_round_trips_at_end"] = {c: pos[c] for c in open_rt}
if trips:
    d0 = datetime.fromisoformat(trips[0]["open_time"].replace("Z", "+00:00"))
    d1 = datetime.fromisoformat(trips[-1]["close_time"].replace("Z", "+00:00"))
    span = (d1 - d0).total_seconds() / 86400
    active_days = len({t["open_time"][:10] for t in trips})
    out["overall"].update({"span_days": round(span, 1), "active_trading_days": active_days,
                           "trades_per_calendar_day": round(len(trips) / span, 2),
                           "trades_per_active_day": round(len(trips) / active_days, 2)})
# daily pnl (by close date) for Sharpe
daily = collections.defaultdict(float)
for t in trips: daily[t["close_time"][:10]] += t["net_pnl"]
if len(daily) > 2:
    vals = list(daily.values())
    sd = statistics.stdev(vals)
    dn = [min(0, v) for v in vals]
    dsd = math.sqrt(sum(v * v for v in dn) / len(dn))
    out["overall"]["sharpe_daily_active_days_ann"] = round(statistics.mean(vals) / sd * math.sqrt(365), 2) if sd else None
    out["overall"]["sortino_daily_active_days_ann"] = round(statistics.mean(vals) / dsd * math.sqrt(365), 2) if dsd else None
out["by_symbol"] = {}
for c in sorted({t["contract"] for t in trips}):
    out["by_symbol"][c] = metrics([t for t in trips if t["contract"] == c])
out["by_month"] = {}
for m in sorted({t["close_time"][:7] for t in trips}):
    out["by_month"][m] = metrics([t for t in trips if t["close_time"][:7] == m])
out["by_side"] = {s: metrics([t for t in trips if t["side"] == s]) for s in ("long", "short")}
# streaks
ms = cs = 0
for t in trips:
    cs = cs + 1 if t["net_pnl"] <= 0 else 0
    ms = max(ms, cs)
out["overall"]["max_consecutive_losing_trades"] = ms
json.dump(out, open(os.path.join(D, "baseline_metrics.json"), "w"), indent=1)
with open(os.path.join(D, "round_trips.csv"), "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(trips[0].keys()))
    w.writeheader(); w.writerows(trips)
json.dump(fills, open(os.path.join(D, "fills_from_account_log.json"), "w"))
print(json.dumps(out, indent=1))
