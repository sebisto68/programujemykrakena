"""Sizing and risk gates. Pure functions -> unit-tested."""
import math
from typing import Optional


def round_down(x: float, step: float) -> float:
    if step <= 0:
        return x
    return math.floor(x / step + 1e-9) * step


def size_position(cfg, price: float, stop_pct: float, open_notional: float,
                  amount_step: float = 0.0, amount_min: float = 0.0, contract_size: float = 1.0) -> Optional[dict]:
    """Return {'qty', 'notional', 'risk'} or None if the trade must be skipped.
    - risk = allocation * risk_pct (<=1%)
    - notional <= per-trade cap and total exposure <= allocation * leverage
    - size is rounded DOWN; if the exchange minimum would exceed the risk budget -> skip (never inflate)."""
    if price <= 0 or stop_pct < cfg.min_stop_pct:
        return None
    notional = min(cfg.risk_usd / stop_pct, cfg.notional_cap_usd)
    headroom = cfg.allocation_usd * cfg.leverage_max - open_notional
    notional = min(notional, headroom)
    if notional <= 0:
        return None
    qty = round_down(notional / (price * contract_size), amount_step)
    if qty <= 0 or (amount_min and qty < amount_min):
        return None  # exchange minimum would need a bigger size than the risk budget allows
    notional = qty * price * contract_size
    return {"qty": qty, "notional": notional, "risk": notional * stop_pct}


def can_open(cfg, state, symbol: str, now_day: str) -> tuple:
    """Gate for NEW entries. Returns (ok, reason)."""
    if state.get("killed"):
        return False, "kill_switch"
    if state.get("halt_day") == now_day:
        return False, "daily_loss_halt"
    if symbol.upper() in {e.upper() for e in cfg.excluded}:
        return False, "excluded_symbol"
    pos = state.get("positions", {})
    if symbol in pos:
        return False, "already_open"
    if len(pos) >= cfg.max_positions:
        return False, "max_positions"
    return True, "ok"


def update_risk_flags(cfg, state, unrealized: float, now_day: str) -> list:
    """Apply daily-loss and kill-switch rules using the bot's OWN pnl (not account equity).
    Persisted by the caller. Returns list of events."""
    ev = []
    if state.get("day") != now_day:
        state["day"] = now_day
        state["day_start_realized"] = state.get("realized", 0.0)
        ev.append("new_day")
    day_pnl = state.get("realized", 0.0) - state.get("day_start_realized", 0.0) + unrealized
    total = state.get("realized", 0.0) + unrealized
    state["own_equity"] = cfg.allocation_usd + total
    if day_pnl <= -cfg.daily_loss_usd and state.get("halt_day") != now_day:
        state["halt_day"] = now_day
        ev.append("daily_halt")
    if total <= -cfg.kill_usd and not state.get("killed"):
        state["killed"] = True
        ev.append("kill_switch")
    return ev
