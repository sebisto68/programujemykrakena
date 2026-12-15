"""td-bot configuration. All money values in USD. Reads .env (never logs secrets)."""
import os
from dataclasses import dataclass, field
from typing import List

# Symbols the owner's bot (live_bot_v20) trades by default; td-bot never trades these.
HIS_DEFAULT = ["ETH", "SOL", "ADA", "XRP", "ATOM", "DOT", "BTC", "XBT", "LTC", "LINK", "UNI", "AVAX", "DOGE", "MATIC"]
DEFAULT_UNIVERSE = ["ZEC", "HYPE", "NEAR", "STRK", "TAO", "XAUT", "PEPE", "ALGO", "XMR", "SUI", "ENA", "PUMP", "BNB"]


def _f(name, default):
    v = os.getenv(name)
    return float(v) if v not in (None, "") else float(default)


def _b(name, default=False):
    v = os.getenv(name)
    if v in (None, ""):
        return default
    return v.strip().lower() in ("1", "true", "yes", "on")


def load_dotenv(path):
    """Minimal .env loader (KEY=VALUE), does not override existing env."""
    if not path or not os.path.exists(path):
        return
    with open(path) as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


def his_symbols_from_env_file(path) -> List[str]:
    """Read ONLY the SYMBOLS= line of the owner's bot .env to learn its universe (read-only)."""
    out = []
    try:
        with open(path) as fh:
            for line in fh:
                if line.startswith("SYMBOLS="):
                    for s in line.split("=", 1)[1].strip().split(","):
                        s = s.strip()
                        if s:
                            out.append(s.split("/")[0].upper())
    except OSError:
        pass
    return out


@dataclass
class Config:
    mode: str = "paper"                 # paper | live
    allocation_usd: float = 250.0
    leverage_max: float = 3.0
    risk_per_trade_pct: float = 0.01     # of allocation
    max_positions: int = 2
    notional_cap_usd: float = 150.0
    daily_loss_pct: float = 0.03         # of allocation -> halt new entries until next UTC day
    kill_switch_pct: float = 0.12        # of allocation -> permanent halt
    # strategy (chosen by walk-forward, see docs/STRATEGY.md)
    timeframe: str = "4h"
    donchian_n: int = 20
    ema_n: int = 200
    atr_n: int = 14
    k_sl: float = 2.0
    tp_r: float = 3.0
    min_stop_pct: float = 0.002
    taker_fee: float = 0.0005
    maker_fee: float = 0.0002
    slippage: float = 0.0003
    universe: List[str] = field(default_factory=lambda: list(DEFAULT_UNIVERSE))
    excluded: List[str] = field(default_factory=lambda: list(HIS_DEFAULT))
    order_prefix: str = "tdb"
    state_dir: str = "state"
    log_dir: str = "logs"
    loop_seconds: int = 60
    live_confirm: str = ""

    @property
    def risk_usd(self):
        return self.allocation_usd * self.risk_per_trade_pct

    @property
    def daily_loss_usd(self):
        return self.allocation_usd * self.daily_loss_pct

    @property
    def kill_usd(self):
        return self.allocation_usd * self.kill_switch_pct

    def tradable(self):
        ex = {e.upper() for e in self.excluded}
        return [u for u in self.universe if u.upper() not in ex]


def from_env(base_dir="."):
    load_dotenv(os.path.join(base_dir, ".env"))
    c = Config()
    c.mode = os.getenv("TD_MODE", "paper").strip().lower()
    c.allocation_usd = min(_f("TD_ALLOCATION_USD", 250), 250.0)
    c.leverage_max = min(_f("TD_LEVERAGE_MAX", 3), 3.0)
    c.risk_per_trade_pct = min(_f("TD_RISK_PCT", 0.01), 0.01)
    c.max_positions = int(min(_f("TD_MAX_POSITIONS", 2), 2))
    c.notional_cap_usd = min(_f("TD_NOTIONAL_CAP_USD", 150), 150.0)
    c.state_dir = os.path.join(base_dir, "state")
    c.log_dir = os.path.join(base_dir, "logs")
    c.live_confirm = os.getenv("TD_LIVE_CONFIRM", "")
    his_env = os.getenv("TD_HIS_ENV", "")
    if his_env:
        c.excluded = sorted(set(c.excluded) | set(his_symbols_from_env_file(his_env)))
    return c
