#!/usr/bin/env python3
"""READ-ONLY baseline fetcher for the Kraken Futures account.

Only calls read endpoints: fetch_balance, fetch_positions, fetch_open_orders,
fetch_my_trades (fills), fetch_ledger (account log). All order/position mutating
methods are monkeypatched to raise, and every HTTP request is checked against a
whitelist of read-only paths (private POST/PUT/DELETE are blocked).

Usage: python tools/fetch_account_baseline.py [--since 2025-11-01]
Raw output -> data/baseline_<UTC timestamp>/  (gitignored)
Secrets are never printed or saved.
"""
import argparse, json, os, sys, time
from datetime import datetime, timezone

import ccxt
from dotenv import dotenv_values

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(ROOT, "LIVE", ".env")
DATA_DIR = os.path.join(ROOT, "data")

MUTATING = [
    "create_order", "create_orders", "create_market_order", "create_limit_order",
    "create_market_buy_order", "create_market_sell_order", "create_limit_buy_order",
    "create_limit_sell_order", "create_order_with_take_profit_and_stop_loss",
    "create_reduce_only_order", "create_stop_order", "create_stop_limit_order",
    "create_stop_market_order", "create_trailing_amount_order", "create_trailing_percent_order",
    "cancel_order", "cancel_orders", "cancel_all_orders", "cancel_all_orders_after",
    "edit_order", "edit_orders", "set_leverage", "set_margin_mode", "set_margin",
    "add_margin", "reduce_margin", "set_position_mode", "close_position", "close_all_positions",
    "withdraw", "transfer", "create_deposit_address",
]

# Kraken Futures read-only paths (substring match on URL path)
READ_PATHS = [
    "/derivatives/api/v3/accounts", "/derivatives/api/v3/openpositions",
    "/derivatives/api/v3/openorders", "/derivatives/api/v3/fills",
    "/derivatives/api/v3/orders/status", "/api/history/", "/derivatives/api/v3/instruments",
    "/derivatives/api/v3/tickers", "/derivatives/api/v3/notifications",
    "/derivatives/api/v3/leveragepreferences", "/derivatives/api/v3/pnlpreferences",
    "/derivatives/api/v3/unwindqueue", "/derivatives/api/v3/historicalfundingrates",
]


class ReadOnlyViolation(RuntimeError):
    pass


def guard(ex):
    def blocked(name):
        def _raise(*a, **k):
            raise ReadOnlyViolation(f"READ-ONLY GUARD: {name} is blocked")
        return _raise
    for m in MUTATING:
        if hasattr(ex, m):
            setattr(ex, m, blocked(m))
    orig_fetch = ex.fetch

    def safe_fetch(url, method="GET", headers=None, body=None):
        path = url.split("?")[0]
        if method.upper() != "GET" or not any(p in path for p in READ_PATHS):
            raise ReadOnlyViolation(f"READ-ONLY GUARD: blocked {method} {path}")
        return orig_fetch(url, method, headers, body)
    ex.fetch = safe_fetch
    return ex


def dump(d, name, obj):
    with open(os.path.join(d, name), "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=1, ensure_ascii=False, default=str)


def paged_trades(ex, since_ms):
    out, since = [], since_ms
    while True:
        batch = ex.fetch_my_trades(None, since=since, limit=1000)
        if not batch:
            break
        out.extend(batch)
        last = max(t["timestamp"] for t in batch)
        if len(batch) < 100 or last <= since:
            # ccxt krakenfutures returns all fills from history API; stop
            break
        since = last + 1
        time.sleep(ex.rateLimit / 1000)
    seen, uniq = set(), []
    for t in out:
        if t["timestamp"] < since_ms:
            continue
        k = t.get("id") or json.dumps(t, sort_keys=True, default=str)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(t)
    return sorted(uniq, key=lambda t: t["timestamp"])


def paged_ledger(ex, since_ms):
    out = []
    since = since_ms
    for _ in range(200):
        batch = ex.fetch_ledger(None, since=since, limit=500)
        if not batch:
            break
        out.extend(batch)
        last = max(b["timestamp"] for b in batch if b.get("timestamp"))
        if last <= since or len(batch) < 500:
            break
        since = last + 1
    seen, uniq = set(), []
    for b in out:
        if b.get("timestamp") and b["timestamp"] < since_ms:
            continue
        k = b.get("id") or json.dumps(b, sort_keys=True, default=str)
        if k in seen:
            continue
        seen.add(k)
        uniq.append(b)
    return sorted(uniq, key=lambda b: b.get("timestamp") or 0)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2025-11-01")
    args = ap.parse_args()
    since_ms = int(datetime.strptime(args.since, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp() * 1000)

    env = dotenv_values(ENV_PATH)
    key, sec = env.get("KRAKENF_API_KEY"), env.get("KRAKENF_SECRET")
    if not key or not sec:
        print("API credentials missing in LIVE/.env", file=sys.stderr)
        sys.exit(2)
    ex = ccxt.krakenfutures({"apiKey": key, "secret": sec, "enableRateLimit": True, "timeout": 30000})
    if str(env.get("TESTNET", "false")).lower() in ("1", "true", "yes"):
        ex.set_sandbox_mode(True)
    guard(ex)

    # self-test of the guard (must raise, must not reach network)
    for m in ("create_order", "cancel_order", "edit_order", "set_leverage"):
        try:
            getattr(ex, m)("BTC/USD:USD")
            print(f"GUARD FAILURE: {m} not blocked", file=sys.stderr); sys.exit(3)
        except ReadOnlyViolation:
            pass
    try:
        ex.fetch("https://futures.kraken.com/derivatives/api/v3/sendorder", "POST")
        print("GUARD FAILURE: POST not blocked", file=sys.stderr); sys.exit(3)
    except ReadOnlyViolation:
        pass

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = os.path.join(DATA_DIR, f"baseline_{stamp}")
    os.makedirs(out, exist_ok=True)
    meta = {"fetched_at_utc": stamp, "since": args.since, "ccxt": ccxt.__version__, "errors": {}}

    ex.load_markets()
    for name, fn in [
        ("balance", lambda: ex.fetch_balance()),
        ("positions", lambda: ex.fetch_positions()),
        ("open_orders", lambda: ex.fetch_open_orders()),
        ("my_trades", lambda: paged_trades(ex, since_ms)),
        ("ledger", lambda: paged_ledger(ex, since_ms)),
    ]:
        try:
            res = fn()
            dump(out, f"{name}.json", res)
            meta[name + "_count"] = len(res) if isinstance(res, list) else None
            print(f"{name}: ok" + (f" ({len(res)} rows)" if isinstance(res, list) else ""))
        except Exception as e:
            meta["errors"][name] = f"{type(e).__name__}: {e}"
            print(f"{name}: ERROR {type(e).__name__}: {e}")
    # raw account log (history API) for completeness, read-only GET
    try:
        raw = ex.historyGetAccountLog({"since": since_ms}) if hasattr(ex, "historyGetAccountLog") else ex.history_get_account_log({"since": since_ms})
        dump(out, "account_log_raw.json", raw)
        logs = raw.get("logs", []) if isinstance(raw, dict) else []
        meta["account_log_count"] = len(logs)
        print(f"account_log_raw: ok ({len(logs)} rows)")
    except Exception as e:
        meta["errors"]["account_log_raw"] = f"{type(e).__name__}: {e}"
        print(f"account_log_raw: ERROR {type(e).__name__}: {e}")
    # full raw account log incl. position-size legs (needed to reconstruct round trips), paginated backwards
    try:
        allrows = []
        before = None
        for _ in range(500):
            p = {"sort": "desc", "count": 500}
            if before:
                p["before"] = before
            logs = None
            for attempt in range(6):
                try:
                    logs = ex.historyGetAccountLog(p).get("logs", [])
                    break
                except ccxt.RateLimitExceeded:
                    time.sleep(5 * (attempt + 1))
            if logs is None:
                raise RuntimeError("rate limited repeatedly")
            if not logs:
                break
            allrows += logs
            oldest = min(logs, key=lambda l: l["id"])
            if oldest["id"] <= 1:
                break
            nb = int(datetime.fromisoformat(oldest["date"].replace("Z", "+00:00")).timestamp() * 1000)
            if nb == before:
                break
            before = nb
        uniq = {l["id"]: l for l in allrows}
        rows = sorted(uniq.values(), key=lambda l: l["id"])
        dump(out, "account_log_all_raw.json", rows)
        meta["account_log_all_count"] = len(rows)
        print(f"account_log_all_raw: ok ({len(rows)} rows, ids {rows[0]['id']}..{rows[-1]['id']})")
    except Exception as e:
        meta["errors"]["account_log_all_raw"] = f"{type(e).__name__}: {e}"
        print(f"account_log_all_raw: ERROR {type(e).__name__}: {e}")
    dump(out, "meta.json", meta)
    print("saved to", out)


if __name__ == "__main__":
    main()
