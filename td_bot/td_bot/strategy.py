"""Donchian breakout + EMA trend filter + ATR stop, fixed R-multiple take-profit.
Signals use CLOSED bars only. Identical maths to research/backtest.py."""
from typing import List, Optional, Sequence


def ema(x: Sequence[float], n: int) -> List[float]:
    a = 2 / (n + 1)
    out, prev = [], x[0]
    for v in x:
        prev = a * v + (1 - a) * prev
        out.append(prev)
    return out


def atr(h, l, c, n=14) -> List[float]:
    tr = []
    for i in range(len(c)):
        pc = c[i - 1] if i else c[0]
        tr.append(max(h[i] - l[i], abs(h[i] - pc), abs(l[i] - pc)))
    return ema(tr, n)


def signal(bars: List[list], n=20, ema_n=200, atr_n=14) -> Optional[dict]:
    """bars: [[ts, o, h, l, c, v], ...] closed bars, oldest first.
    Returns {'dir': 1|-1, 'atr': x, 'close': c, 'ts': ts} if the LAST closed bar breaks out."""
    if len(bars) < max(n, ema_n) + 2:
        return None
    h = [b[2] for b in bars]; l = [b[3] for b in bars]; c = [b[4] for b in bars]
    e = ema(c, ema_n); a = atr(h, l, c, atr_n)
    j = len(bars) - 1
    hh = max(h[j - n:j]); ll = min(l[j - n:j])
    if a[j] <= 0:
        return None
    if c[j] > hh and c[j] > e[j]:
        return {"dir": 1, "atr": a[j], "close": c[j], "ts": bars[j][0]}
    if c[j] < ll and c[j] < e[j]:
        return {"dir": -1, "atr": a[j], "close": c[j], "ts": bars[j][0]}
    return None


def brackets(entry: float, d: int, atr_v: float, k_sl: float, tp_r: float):
    sl_dist = k_sl * atr_v
    return entry - d * sl_dist, entry + d * tp_r * sl_dist, sl_dist / entry
