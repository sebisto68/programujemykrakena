#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
crypto_futures_bot_safe_v3_fix1_v1_IMPROVEMENTS.py
===================================================
Kraken Futures bot v1.9.0 - Production Grade Fixes:
- konfiguracją przez .env
- nativne (po stronie giełdy) reduce-only TP/SL + watchdog (widać w UI giełdy)
- fallback po stronie bota: partial TP, breakeven, trailing
- sizing z ryzyka, limity per-trade, budżet sesji, loss-guard, jedna pozycja na symbol
- „Adopt" istniejących pozycji z giełdy przy starcie
- precyzyjne zaokrąglanie wolumenów (XRP/ADA itd.) + nadpisania przez ENV
- SQLite journal (trades.sqlite) — pełne logi do analizy

v1.9.0 PRODUCTION FIXES:
- ✅ Fill price verification with retry (not ticker last)
- ✅ Native bracket validation (verify both TP+SL exist)
- ✅ Partial fill consolidation (use actual filled amount)
- ✅ Idempotency guards (prevent double TP1 close)
- ✅ DB transaction safety (atomic position updates)
- ✅ Order field normalization (handle all exchange variants)
- ✅ Native closure reconciliation (detect & sync exchange fills)
- ✅ Smart reduce orders (limit near mid to avoid slippage)

Wymagania:  pip install ccxt python-dotenv
"""

import os
import sys
import uuid
import time
import math
import threading
import json
import logging
import sqlite3
import copy
import statistics
import threading
from dataclasses import dataclass, field
from decimal import Decimal, ROUND_FLOOR, InvalidOperation
from datetime import datetime, timezone
from typing import Dict, Any, Optional, List, Tuple

# ---------- deps ----------
try:
    import ccxt  # type: ignore
except Exception as e:
    print("ccxt is required. Install with: pip install ccxt", file=sys.stderr)
    raise

try:
    from dotenv import load_dotenv  # type: ignore
except Exception:
    def load_dotenv(*args, **kwargs):
        return False

# v2.0: Import Adaptive Universe Module
try:
    from adaptive_universe import (
        SymbolConfig, CapitalAllocator, SignalPriorityQueue, SignalScorer,
        CorrelationManager, MarketRegimeDetector, AdaptiveUniverseTrader,
        get_symbol_config, init_symbol_configs, SYMBOL_CLASS_CONFIGS
    )
    ADAPTIVE_MODULE_AVAILABLE = True
except ImportError:
    ADAPTIVE_MODULE_AVAILABLE = False
    logging.warning("adaptive_universe module not found, using legacy mode")

# ---------- logging ----------
def setup_logger(level: str = "INFO") -> None:
    lvl = getattr(logging, level.upper(), logging.INFO)
    # Log both to console and file so runner can read bot's logs
    # v1.9.9: Write to BOTH main log (for dashboard) AND PID log (for multi-process safety)
    log_file_base = os.getenv("BOT_LOG_FILE", "bot.log")
    log_file_pid = log_file_base.replace(".log", f"_pid{os.getpid()}.log")
    handlers = [
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(log_file_base, mode='a', encoding='utf-8'),  # Main log for dashboard
        logging.FileHandler(log_file_pid, mode='a', encoding='utf-8')    # PID log for safety
    ]
    logging.basicConfig(
        level=lvl,
        format="%(asctime)s | %(levelname)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
        handlers=handlers,
        force=True
    )

# ---------- env ----------
def getenv_str(name: str, default: str) -> str:
    v = os.getenv(name)
    return default if v is None or v.strip() == "" else v.strip()

def getenv_num(name: str, default: float) -> float:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return float(default)
    try:
        return float(v)
    except Exception:
        return float(default)

def getenv_int(name: str, default: int) -> int:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return int(default)
    try:
        return int(v)
    except Exception:
        return int(default)

def getenv_bool(name: str, default: bool) -> bool:
    v = os.getenv(name)
    if v is None or v.strip() == "":
        return bool(default)
    return v.strip().lower() in ("1", "true", "yes", "on", "y", "t")

# Load .env from LIVE directory (same directory as this script)
import os
script_dir = os.path.dirname(os.path.abspath(__file__))
env_path = os.path.join(script_dir, '.env')
load_dotenv(dotenv_path=env_path, override=True)

EXCHANGE_ID         = getenv_str("EXCHANGE", "krakenfutures")
BOT_MODE            = getenv_str("BOT_MODE", "live")  # paper|live
USE_TESTNET         = getenv_bool("TESTNET", False)  # Changed from KRAKENF_TESTNET to TESTNET
API_KEY             = getenv_str("KRAKENF_API_KEY", getenv_str("API_KEY", ""))
API_SECRET          = getenv_str("KRAKENF_SECRET", getenv_str("API_SECRET", ""))  # Changed to KRAKENF_SECRET
LOG_LEVEL           = getenv_str("LOG_LEVEL", "INFO")

AUTO_OPEN           = getenv_bool("AUTO_OPEN", True)
ADOPT_EXTERNAL      = getenv_bool("ADOPT_EXTERNAL_POSITIONS", True)
REMNANT_NOTIONAL_USD = getenv_num("REMNANT_NOTIONAL_USD", 15.0)  # fix/leftover: dust threshold excluded from daily limit
SIGNAL_MODE         = getenv_str("SIGNAL_MODE", "momentum")  # momentum|none

SYMBOLS_CSV         = getenv_str("SYMBOLS", "BTC/USD:USD,ETH/USD:USD,SOL/USD:USD,XRP/USD:USD,LTC/USD:USD,DOT/USD:USD,LINK/USD:USD,ADA/USD:USD,AVAX/USD:USD,ATOM/USD:USD")
SYMBOLS             = [s.strip() for s in SYMBOLS_CSV.split(",") if s.strip()]

BLACKLIST_CSV       = getenv_str("BLACKLIST_SYMBOLS", "")
BLACKLIST_SYMBOLS   = [s.strip() for s in BLACKLIST_CSV.split(",") if s.strip()]

SESSION_BUDGET_USD  = getenv_num("SESSION_BUDGET_USD", 900.0)
SESSION_BUDGET_ENF  = getenv_bool("SESSION_BUDGET_ENFORCE", True)
MAX_CAPITAL_UTILIZATION = getenv_num("MAX_CAPITAL_UTILIZATION", 0.80)  # V3.3: Max % of capital to use
MIN_POSITION_SIZE_USD = getenv_num("MIN_POSITION_SIZE_USD", 30.0)  # V3.3: Minimum position size
PER_TRADE_MAX_USD   = getenv_num("PER_TRADE_MAX_USD", 200.0)
# v1.9.4: RISK_PER_TRADE_PCT moved to line ~187 (grouped with other filters)
MAX_NOTIONAL_PCT    = getenv_num("MAX_NOTIONAL_PCT", 0.10)
MAX_OPEN_POSITIONS  = getenv_int("MAX_OPEN_POSITIONS", 3)   # v1.9.1: Changed default from 5 to 3 (safer)
ONE_POS_PER_SYMBOL  = getenv_bool("ONE_POSITION_PER_SYMBOL", True)
DEFAULT_LEVERAGE    = getenv_num("DEFAULT_LEVERAGE", 7.0)

# feat/v20-fees-and-donchian-1h: Pakiet 1 + Pakiet 2 configuration
SIGNAL_ENGINE                = getenv_str("SIGNAL_ENGINE", "legacy_adaptive").strip().lower()
DONCHIAN_LOOKBACK            = getenv_int("DONCHIAN_LOOKBACK", 20)
DONCHIAN_ATR_PERIOD          = getenv_int("DONCHIAN_ATR_PERIOD", 14)
DONCHIAN_SL_ATR_MULT         = getenv_num("DONCHIAN_SL_ATR_MULT", 2.0)
DONCHIAN_TP1_ATR_MULT        = getenv_num("DONCHIAN_TP1_ATR_MULT", 3.0)
DONCHIAN_TP_ATR_MULT         = getenv_num("DONCHIAN_TP_ATR_MULT", 6.0)
DONCHIAN_TRAIL_ATR_MULT      = getenv_num("DONCHIAN_TRAIL_ATR_MULT", 1.5)
DONCHIAN_SL_MIN_PCT          = getenv_num("DONCHIAN_SL_MIN_PCT", 0.008)
DONCHIAN_SL_MAX_PCT          = getenv_num("DONCHIAN_SL_MAX_PCT", 0.080)
DONCHIAN_TRADE_NOTIONAL_USD  = getenv_num("DONCHIAN_TRADE_NOTIONAL_USD", 200.0)
DONCHIAN_BTC_SYMBOL          = getenv_str("DONCHIAN_BTC_SYMBOL", "BTC/USD:USD")
DONCHIAN_BTC_D1_REGIME_FILTER = getenv_bool("DONCHIAN_BTC_D1_REGIME_FILTER", False)
DONCHIAN_BTC_D1_SMA_PERIOD    = getenv_int("DONCHIAN_BTC_D1_SMA_PERIOD", 50)
FILTER_DB_LOG_THROTTLE_SEC   = getenv_int("FILTER_DB_LOG_THROTTLE_SEC", 3600)
CAPITAL_REFRESH_INTERVAL_SEC = getenv_int("CAPITAL_REFRESH_INTERVAL_SEC", 300)
TAKER_FEE_FALLBACK_RATE      = getenv_num("TAKER_FEE_FALLBACK_RATE", 0.0005)
HTTP_503_BACKOFF_STEPS       = (5.0, 15.0, 30.0)

# Brackets & trailing
BRACKET_MODE        = getenv_str("BRACKET_MODE", "native")   # native|exchange|algo
STOP_TRIGGER        = getenv_str("STOP_TRIGGER", "last")     # last|mark|index
PARTIAL_TP_FRAC     = getenv_num("PARTIAL_TP_FRAC", 0.25)
PARTIAL_TP_LEVEL    = getenv_num("PARTIAL_TP_LEVEL", 0.5)    # w ATR
BREAKEVEN_ARM_ATR   = getenv_num("BREAKEVEN_ARM_ATR", 1.0)
TRAIL_ARM_ATR       = getenv_num("TRAIL_ARM_ATR", 1.5)
TRAIL_GAP_ATR       = getenv_num("TRAIL_GAP_ATR", 0.8)
TRAIL_UPDATE_MIN_S  = getenv_int("TRAIL_UPDATE_MIN_SECS", 15)

# v2.1: Breakeven profit protection - move SL to entry when profitable
BREAKEVEN_AT_PROFIT_PCT = getenv_num("BREAKEVEN_AT_PROFIT_PCT", 0.005)  # 0.5% profit triggers breakeven
BREAKEVEN_BUFFER_PCT    = getenv_num("BREAKEVEN_BUFFER_PCT", 0.0)      # Extra profit buffer on BE SL (e.g. 0.0015 = +0.15%)

# V1: minimum ATR (as fraction of price) required to consider a signal (volatility filter)
MIN_ATR_FOR_SIGNAL_PCT = getenv_num("MIN_ATR_FOR_SIGNAL_PCT", 0.0003)  # 0.03% (reduced from 0.5% to allow more trades)

# Soft sizing: reduce size after consecutive losses (e.g. 15% per loss, floored)
SOFT_SIZE_REDUCTION_PCT = getenv_num("SOFT_SIZE_REDUCTION_PCT", 0.15)  # 15% per loss
MIN_SIZE_FACTOR = getenv_num("MIN_SIZE_FACTOR", 0.25)  # don't reduce below 25% of computed size

# V1.7: Scalping-optimized TP/SL (fixed percentage instead of ATR-based)
# ATR multiplier (legacy - kept for recovery mode only)
ATR_MULTIPLIER = getenv_num("ATR_MULTIPLIER", 2.5)  # Increased from 1.0 (wider SL for normal trades)
TP_MULTIPLIER = getenv_num("TP_MULTIPLIER", 5.0)  # Increased from 2.0 (better R:R ratio)
# Fixed percentage TP/SL for scalping (overrides ATR when enabled)
USE_FIXED_TARGETS = getenv_bool("USE_FIXED_TARGETS", True)  # Use % targets instead of ATR
FIXED_TP_PCT = getenv_num("FIXED_TP_PCT", 0.004)  # 0.4% TP target (covers fees + profit)
FIXED_SL_PCT = getenv_num("FIXED_SL_PCT", 0.006)  # 0.6% SL (increased from 0.3% to avoid instant close)
# v1.9.4: Increased to 1.0% - only take high-quality setups
MIN_PROFIT_PCT = getenv_num("MIN_PROFIT_PCT", 0.010)  # 1.0% minimum (more selective)

# v1.8: Layered TP + adaptive trailing
USE_LAYERED_TP = getenv_bool("USE_LAYERED_TP", True)  # Enable partial TP + trailing
# v2.1: PROFIT PROTECTION - Optimized for faster triggers
TP1_DISTANCE_PCT = getenv_num("TP1_DISTANCE_PCT", 0.008)  # 0.8% for first partial TP (v2.1: faster)
TP1_CLOSE_FRACTION = getenv_num("TP1_CLOSE_FRACTION", 0.5)  # Close 50% at TP1
# v2.1: CRITICAL - Trail immediately (don't wait for TP1)
TRAIL_START_AFTER_TP1 = getenv_bool("TRAIL_START_AFTER_TP1", False)  # v2.1: False = immediate trailing
# v2.1.5: Tighter gap for faster protection (especially small positions like ETH 1.0)
ADAPTIVE_TRAIL_GAP = getenv_num("ADAPTIVE_TRAIL_GAP_PCT", 0.006)  # 0.6% trailing gap (v2.1.5: faster)
TRAILING_MIN_PROFIT_PCT = getenv_num("TRAILING_MIN_PROFIT_PCT", 0.003)  # v2.1.8: 0.3% minimum profit to start trailing
BREAKEVEN_AFTER_TP1 = getenv_bool("BREAKEVEN_AFTER_TP1", True)  # Move SL to breakeven after TP1

# v1.8.1: Emergency SL on exchange (safety net if bot crashes offline)
EMERGENCY_SL_MULTIPLIER       = getenv_num("EMERGENCY_SL_MULTIPLIER", 2.5)          # Wide SL backup (unified 2.5x default)
NATIVE_SL_SYNC_ENABLED        = getenv_bool("NATIVE_SL_SYNC_ENABLED", False)        # Opt-in catastrophic native SL sync (default False)
NATIVE_SL_BUFFER_PCT          = getenv_num("NATIVE_SL_BUFFER_PCT", 0.003)           # Catastrophic buffer beyond bot SL (0.30%)
NATIVE_SL_MIN_DIST_MULT       = getenv_num("NATIVE_SL_MIN_DIST_MULT", 1.25)         # Min 1.25x bot SL distance from entry for native stop
NATIVE_SL_TRIGGER             = getenv_str("NATIVE_SL_TRIGGER", "mark")             # Mark-price trigger on Kraken Futures (reduces wick stops)
NATIVE_SL_CLIENT_ORDER_PREFIX = "v20nsl-"                                           # Tag prefix to identify & reuse bot native SL orders
NATIVE_SL_SYNC_MIN_INTERVAL_S = getenv_int("NATIVE_SL_SYNC_MIN_INTERVAL_S", 30)     # Min seconds between trailing SL edits per symbol
NATIVE_SL_SYNC_MIN_DELTA_PCT  = getenv_num("NATIVE_SL_SYNC_MIN_DELTA_PCT", 0.0005)  # Min 0.05% SL move before editing exchange stop
CCXT_TIMEOUT_MS               = getenv_int("CCXT_TIMEOUT_MS", 30000)                # HTTP timeout (ms) for ccxt exchange calls
BOT_PID_FILE                  = getenv_str("BOT_PID_FILE", "bot.pid")               # PID file written at startup for external watchdog

# Loss guard
MAX_CONSEC_LOSSES   = getenv_int("MAX_CONSECUTIVE_LOSSES", 3)
LOSS_GUARD_COOLDOWN = getenv_int("LOSS_GUARD_COOLDOWN_MIN", 120)
DAILY_LOSS_LIMIT_P  = getenv_num("DAILY_LOSS_LIMIT_PCT", 0.06)

# v1.9.7: Symbol cooldown + quality filter
SYMBOL_COOLDOWN_SEC = getenv_int("SYMBOL_COOLDOWN_SEC", 300)  # 5 min cooldown per symbol
MIN_SIGNAL_QUALITY  = getenv_num("MIN_SIGNAL_QUALITY", 0.70)  # Only strong signals (0.7+)

# v1.9.9: Max slippage filter (prevent entries like ATOM +0.235%, DOT +0.374%)
MAX_SLIPPAGE_PCT    = getenv_num("MAX_SLIPPAGE_PCT", 0.003)   # 0.3% max slippage allowed

# EMERGENCY SAFEGUARDS (v1.1)
MAX_DRAWDOWN_PCT       = getenv_num("MAX_DRAWDOWN_PCT", 0.20)        # Stop at -20% from peak
CLOSE_ALL_ON_SHUTDOWN  = getenv_bool("CLOSE_ALL_ON_SHUTDOWN", False)  # Close positions on Ctrl+C
# fix/drawdown-trading-pnl (004): measure MAX_DRAWDOWN and the DAILY_LOSS_LIMIT basis on the
# bot's trading PnL (after fees, incl. conversion spread + funding + unrealized), not on
# account equity (= collateral coins ALGO/XLM/XRP revalued at market + unrealized).
# DRAWDOWN_BASIS=equity restores the old behaviour (rollback switch, no code change).
DRAWDOWN_BASIS         = getenv_str("DRAWDOWN_BASIS", "trading_pnl").strip().lower()
MAX_POSITION_AGE_HOURS = getenv_num("MAX_POSITION_AGE_HOURS", 48.0)   # Force close after 48h
MIN_EQUITY_TO_TRADE    = getenv_num("MIN_EQUITY_TO_TRADE", 50.0)      # Stop trading below $50
# v1.9.4: Tighter spread requirement (1.0%) and lower risk (1.0%)
MAX_SPREAD_PCT         = getenv_num("MAX_SPREAD_PCT", 0.010)           # 1.0% max spread (tighter)
RISK_PER_TRADE_PCT  = getenv_num("RISK_PER_TRADE_PCT", 0.010)   # 1.0% konta na SL (safer)
TREND_HARD_BLOCK_PCT = getenv_num("TREND_HARD_BLOCK_PCT", 0.008)  # V3.3: Block entries during strong trends

POLL_SECONDS        = getenv_int("POLL_SECONDS", 10)

DB_PATH             = getenv_str("DB_PATH", "trades.sqlite")

# ---- ENV per-symbol ----
# SYMBOL_FORCE_INT=XRP/USD:USD,ADA/USD:USD
# SYMBOL_MIN_CONTRACTS=BTC/USD:USD=0.001;ETH/USD:USD=0.01;XRP/USD:USD=1
# SYMBOL_STEP=BTC/USD:USD=0.001;ETH/USD:USD=0.01 (override step for fractional)
FORCE_INT_SET = set([s.strip() for s in getenv_str("SYMBOL_FORCE_INT", "").split(",") if s.strip()])
_min_contracts = {}
for pair in getenv_str("SYMBOL_MIN_CONTRACTS", "").split(";"):
    if "=" in pair:
        k, v = pair.split("=", 1)
        try:
            _min_contracts[k.strip()] = float(v.strip())
        except Exception:
            pass

_symbol_steps = {}  # v1.9.6: Custom step overrides for BTC/ETH fractional
for pair in getenv_str("SYMBOL_STEP", "").split(";"):
    if "=" in pair:
        k, v = pair.split("=", 1)
        try:
            _symbol_steps[k.strip()] = float(v.strip())
        except Exception:
            pass

# v2.0.1: Per-symbol signal quality overrides for weak performers
_symbol_signal_scores = {}
for pair in getenv_str("SYMBOL_SIGNAL_SCORE", "").split(";"):
    if "=" in pair:
        k, v = pair.split("=", 1)
        try:
            _symbol_signal_scores[k.strip()] = float(v.strip())
            logging.debug(f"SYMBOL_SIGNAL_SCORE override {k.strip()}: {v.strip()}")
        except Exception:
            pass

# v3.0: Per-symbol trading rules (advanced filters)
# Format: symbol:min_volume_ratio:min_atr_pct:allowed_hours_start:allowed_hours_end
# Example: DOGE:2.0:0.020:9:12 (DOGE requires 200% volume, 2% ATR, trade only 9-12 UTC)
@dataclass
class SymbolRule:
    """Per-symbol trading rules for advanced filtering"""
    min_volume_ratio: float = 1.3  # Minimum volume vs 24h average
    min_atr_pct: float = 0.008  # Minimum ATR as % of price
    hour_start: int = 0  # Allowed trading hours start (UTC)
    hour_end: int = 23  # Allowed trading hours end (UTC)
    
_symbol_rules: Dict[str, SymbolRule] = {}
_default_symbol_rule = SymbolRule()  # Default for symbols without specific rules

# Parse SYMBOL_RULES from ENV
# Format: SYMBOL:min_vol:min_atr:hour_start:hour_end;SYMBOL2:...
for rule_str in getenv_str("SYMBOL_RULES", "").split(";"):
    if not rule_str.strip():
        continue
    parts = rule_str.split(":")
    if len(parts) >= 5:
        try:
            symbol_short = parts[0].strip()
            # Support both short names (DOGE) and full names (DOGE/USD:USD)
            _symbol_rules[symbol_short] = SymbolRule(
                min_volume_ratio=float(parts[1]),
                min_atr_pct=float(parts[2]),
                hour_start=int(parts[3]),
                hour_end=int(parts[4])
            )
            logging.debug(f"SYMBOL_RULE loaded for {symbol_short}: vol_ratio={parts[1]}, atr_pct={parts[2]}, hours={parts[3]}-{parts[4]}")
        except Exception as e:
            logging.warning(f"Failed to parse SYMBOL_RULE '{rule_str}': {e}")

# Special case: DEFAULT rule (applies to all symbols without specific rules)
if "DEFAULT" in _symbol_rules:
    _default_symbol_rule = _symbol_rules["DEFAULT"]
    logging.info(f"DEFAULT SYMBOL_RULE: vol_ratio={_default_symbol_rule.min_volume_ratio}, atr_pct={_default_symbol_rule.min_atr_pct}, hours={_default_symbol_rule.hour_start}-{_default_symbol_rule.hour_end}")

def get_symbol_rule(symbol: str) -> SymbolRule:
    """Get trading rule for symbol (short name like DOGE or full name like DOGE/USD:USD)"""
    # Try full symbol first
    if symbol in _symbol_rules:
        return _symbol_rules[symbol]
    # Try short name (extract from DOGE/USD:USD -> DOGE)
    symbol_short = symbol.replace("/USD:USD", "").split("/")[0]
    return _symbol_rules.get(symbol_short, _default_symbol_rule)

# v3.1: Per-symbol trading hours (format: SYMBOL=start:end)
_symbol_hours = {}
for pair in getenv_str("SYMBOL_HOURS", "").split(";"):
    if "=" in pair:
        k, v = pair.split("=", 1)
        try:
            start, end = v.split(":")
            _symbol_hours[k.strip()] = (int(start), int(end))
            logging.debug(f"SYMBOL_HOURS: {k.strip()} = {start}:00-{end}:00 UTC")
        except Exception:
            pass

# v3.1: Per-symbol daily trade limits
_symbol_daily_limit = {}
for pair in getenv_str("SYMBOL_DAILY_LIMIT", "").split(";"):
    if "=" in pair:
        k, v = pair.split("=", 1)
        try:
            _symbol_daily_limit[k.strip()] = int(v.strip())
            logging.debug(f"SYMBOL_DAILY_LIMIT: {k.strip()} = {v.strip()} trades/day")
        except Exception:
            pass

# v3.1: Per-symbol volume requirements (ratio to 24h average)
_symbol_volume_ratio = {}
for pair in getenv_str("SYMBOL_VOLUME_RATIO", "").split(";"):
    if "=" in pair:
        k, v = pair.split("=", 1)
        try:
            _symbol_volume_ratio[k.strip()] = float(v.strip())
            logging.debug(f"SYMBOL_VOLUME_RATIO: {k.strip()} = {v.strip()}x")
        except Exception:
            pass

# Default values for v3.1 features
DEFAULT_TRADING_HOURS = (7, 22)  # 07:00-22:00 UTC
DEFAULT_DAILY_LIMIT = 4
DEFAULT_VOLUME_RATIO = 1.3

setup_logger(LOG_LEVEL)

# ---------- V1: Per-Symbol Statistics ----------
@dataclass
class SymbolStats:
    """Track wins, losses, and statistics per symbol (v1 improvement)"""
    symbol: str
    wins: int = 0
    losses: int = 0
    trades: int = 0
    pnl_total: float = 0.0
    last_reset_date: str = ""

    @property
    def win_rate(self) -> float:
        if self.trades <= 0:
            return 0.0
        return (self.wins / self.trades) * 100.0

    def record_trade(self, pnl: float) -> None:
        self.trades += 1
        self.pnl_total += pnl
        if pnl >= 0:
            self.wins += 1
        else:
            self.losses += 1

    def reset_if_new_day(self) -> None:
        """Reset per-symbol counters when UTC date changes."""
        today = get_utc_date()
        if self.last_reset_date != today:
            self.wins = 0
            self.losses = 0
            self.trades = 0
            self.pnl_total = 0.0
            self.last_reset_date = today


# ---------- DB (SQLite) ----------
def db_init(path: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True) if os.path.dirname(path) else None
    conn = sqlite3.connect(path)
    c = conn.cursor()
    c.execute("""
        CREATE TABLE IF NOT EXISTS events(
            ts INTEGER,
            kind TEXT,
            symbol TEXT,
            side TEXT,
            size REAL,
            price REAL,
            tp REAL,
            sl REAL,
            pnl REAL,
            extra TEXT
        )
    """)
    conn.commit(); conn.close()

def db_log(kind: str, symbol: str = "", side: str = "", size: float = 0.0,
           price: float = 0.0, tp: float = 0.0, sl: float = 0.0,
           pnl: float = 0.0, extra: Dict[str, Any] = None) -> None:
    try:
        conn = sqlite3.connect(DB_PATH, timeout=15.0)
        c = conn.cursor()
        ts_value = int(time.time())
        c.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?)",
                  (ts_value, kind, symbol, side, float(size),
                   float(price), float(tp), float(sl), float(pnl),
                   json.dumps(extra or {}, ensure_ascii=False)))
        conn.commit()
        conn.close()
        logging.debug(f"db_log: {kind} {symbol} saved (ts={ts_value})")
    except Exception as e:
        logging.error(f"db_log failed for {kind} {symbol}: {e}")
        import traceback
        logging.error(traceback.format_exc())

def db_transact(func):
    """v1.9.0: Decorator for atomic DB operations with rollback on failure"""
    def wrapper(*args, **kwargs):
        conn = None
        try:
            conn = sqlite3.connect(DB_PATH, timeout=15.0)
            conn.execute("BEGIN TRANSACTION")
            result = func(conn, *args, **kwargs)
            conn.commit()
            return result
        except Exception as e:
            if conn:
                conn.rollback()
                logging.error(f"DB transaction rolled back: {e}")
            raise
        finally:
            if conn:
                conn.close()
    return wrapper

# ---------- helpers ----------
def round_step(value: float, step: float, force_int: bool = False) -> float:
    if step <= 0:
        return float(value)
    try:
        d_val = Decimal(str(value))
        d_step = Decimal(str(step))
        if not d_val.is_finite() or not d_step.is_finite() or d_step <= 0:
            return float(value)
        steps = (d_val / d_step).to_integral_value(rounding=ROUND_FLOOR)
        res = steps * d_step
        if force_int:
            return float(int(res))
        return float(res)
    except (InvalidOperation, ValueError):
        if force_int:
            return float(int(math.floor(value / step) * step))
        prec = max(0, int(round(-math.log10(step)))) if step < 1 else 0
        return float(f"{(math.floor(value / step) * step):.{prec}f}")

def generate_unique_pid(symbol: str = "") -> str:
    """
    v3.5: Generate unique position ID to prevent collisions
    Format: {timestamp_ms}-{symbol_short}
    Example: 1737123456789-ETH or 1737123456789-adopt
    """
    timestamp_ms = int(time.time() * 1000)
    if symbol:
        # Remove special chars from symbol for clean ID
        symbol_short = symbol.replace("/", "").replace(":", "-").replace(" ", "")[:10]
        return f"{timestamp_ms}-{symbol_short}"
    return f"{timestamp_ms}-adopt"

def get_utc_date() -> str:
    """Return YYYY-MM-DD for current UTC date"""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d")

def normalize_side(s: str) -> str:
    """v1.8.9: Normalize side string to 'buy' or 'sell' for consistency"""
    s = (s or "").lower().strip()
    if s in ("long", "buy", "b", "l"):
        return "buy"
    if s in ("short", "sell", "s"):
        return "sell"
    return s  # Return as-is if unrecognized

def is_long(side: str) -> bool:
    """v1.8.9: Helper to check if side is long/buy"""
    return normalize_side(side) == "buy"

def calculate_pnl(entry: float, current: float, size: float, side: str, contract_size: float = 1.0) -> float:
    """v1.8.9: Consistent PnL calculation
    Returns: PnL in USD for the position
    """
    side_normalized = normalize_side(side)
    multiplier = 1.0 if side_normalized == "buy" else -1.0
    return (current - entry) * size * multiplier * contract_size


class TimeoutException(Exception):
    """v2.1: Exception raised when operation times out"""
    pass


def timeout_wrapper(func, args=(), kwargs=None, timeout_sec=45, default=None):
    """v2.1: Execute function with hard timeout using threading
    
    WARNING v2.1.4: DEPRECATED - DO NOT USE!
    This creates daemon threads that hang in background after timeout.
    Multiple timeouts = multiple zombie threads = GIL contention = bot freeze.
    Use ccxt's built-in timeout instead (configured as 30s in Exchange.__init__).
    
    Args:
        func: Function to execute
        args: Positional arguments
        kwargs: Keyword arguments
        timeout_sec: Maximum seconds to wait
        default: Return value if timeout occurs
    
    Returns:
        Result of func() or default if timeout
    """
    if kwargs is None:
        kwargs = {}
    
    result = [default]  # Use list to allow modification in nested function
    exception = [None]
    
    def target():
        try:
            result[0] = func(*args, **kwargs)
        except Exception as e:
            exception[0] = e
    
    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout=timeout_sec)
    
    if thread.is_alive():
        # Thread still running after timeout - it's hung
        logging.error(f"⏰ TIMEOUT: {func.__name__} exceeded {timeout_sec}s - forcing abort")
        return default
    
    if exception[0] is not None:
        raise exception[0]
    
    return result[0]


# ---------- perf/fast-loop: per-iteration market-data cache ----------
# Cel: skrócić iterację pętli (było ~40-67 s przy POLL_SECONDS=15). Profil: ~100 sekwencyjnych
# wywołań API na iterację (ccxt rateLimit 600 ms/wywołanie): ten sam ticker 4x/symbol,
# OHLCV 60 świec 2x/symbol, fetch_balance 1x/symbol. Ten proxy NIE zmienia sygnałów, ryzyka,
# sizingu ani logiki zleceń: te same dane są tylko pobierane raz na iterację.
PERF_CACHE_ENABLED   = getenv_bool("PERF_CACHE_ENABLED", True)
PERF_TICKER_TTL_S    = getenv_num("PERF_TICKER_TTL_S", 10.0)
PERF_OHLCV_TTL_S     = getenv_num("PERF_OHLCV_TTL_S", 20.0)
PERF_BALANCE_TTL_S   = getenv_num("PERF_BALANCE_TTL_S", 10.0)
PERF_MD_TIMEOUT_MS   = getenv_int("PERF_MD_TIMEOUT_MS", 10000)   # timeout tylko dla danych rynkowych
PERF_STATS_EVERY     = getenv_int("PERF_STATS_EVERY", 10)        # co ile iteracji logować statystyki

_MUTATING_PREFIXES = ("create_", "cancel_", "edit_", "set_leverage", "set_margin", "transfer", "withdraw", "close_")


class CachedExchangeProxy:
    """Wraps the ccxt instance used by Exchange/Trader (self.ex.x).

    * fetch_ticker(sym)  -> one bulk fetch_tickers() per iteration, served from cache
    * fetch_ohlcv(sym, tf, limit) -> one fetch per (sym, tf) per iteration; smaller
      limits are sliced from the larger fetch exactly like ccxt would window them
    * fetch_balance()    -> once per iteration (and at most PERF_BALANCE_TTL_S old)
    * everything else (positions, open orders, my_trades, orders...) -> delegated 1:1
    * any create_/cancel_/edit_... call invalidates the cache (fresh data after an order)
    Calls with explicit params/since bypass the cache. Market-data calls use a shorter
    timeout (PERF_MD_TIMEOUT_MS); private/order calls keep the original ccxt timeout.
    """

    def __init__(self, raw, md_timeout_ms: int = PERF_MD_TIMEOUT_MS,
                 ticker_ttl: float = PERF_TICKER_TTL_S, ohlcv_ttl: float = PERF_OHLCV_TTL_S,
                 balance_ttl: float = PERF_BALANCE_TTL_S, clock=time.time):
        object.__setattr__(self, "_raw", raw)
        object.__setattr__(self, "_md_timeout_ms", md_timeout_ms)
        object.__setattr__(self, "_ticker_ttl", ticker_ttl)
        object.__setattr__(self, "_ohlcv_ttl", ohlcv_ttl)
        object.__setattr__(self, "_balance_ttl", balance_ttl)
        object.__setattr__(self, "_clock", clock)
        object.__setattr__(self, "_iter", 0)
        object.__setattr__(self, "_tickers", None)      # (iter, ts, dict)
        object.__setattr__(self, "_bulk_failed_iter", -1)
        object.__setattr__(self, "_ohlcv", {})          # (sym, tf) -> (iter, ts_fetch_s, limit, bars)
        object.__setattr__(self, "_balance", None)      # (iter, ts, dict)
        object.__setattr__(self, "_stats", {})          # name -> [calls, seconds]
        object.__setattr__(self, "_hits", 0)

    # ----- delegation -----
    def __getattr__(self, name):
        attr = getattr(self._raw, name)
        if not callable(attr):
            return attr
        mutating = name.startswith(_MUTATING_PREFIXES)

        def _call(*a, **k):
            if mutating:
                self.invalidate_all()
            try:
                return self._timed(name, attr, *a, **k)
            finally:
                if mutating:
                    self.invalidate_all()
        return _call

    def __setattr__(self, name, value):
        setattr(self._raw, name, value)

    # ----- helpers -----
    def _timed(self, name, fn, *a, **k):
        t0 = time.time()
        try:
            return fn(*a, **k)
        finally:
            st = self._stats.setdefault(name, [0, 0.0])
            st[0] += 1
            st[1] += time.time() - t0

    def _md(self, name, fn, *a, **k):
        """Market-data call with a shorter timeout (single-threaded loop => safe)."""
        old = getattr(self._raw, "timeout", None)
        try:
            if self._md_timeout_ms and old is not None:
                self._raw.timeout = min(int(old), int(self._md_timeout_ms))
            return self._timed(name, fn, *a, **k)
        finally:
            if old is not None:
                self._raw.timeout = old

    def _fresh(self, entry, ttl):
        return entry is not None and entry[0] == self._iter and (self._clock() - entry[1]) <= ttl

    # ----- iteration control -----
    def begin_iteration(self) -> Dict[str, List[float]]:
        """Start a new loop iteration: drop cached data, return stats of the previous one."""
        stats = dict(self._stats)
        stats["_cache_hits"] = [self._hits, 0.0]
        object.__setattr__(self, "_iter", self._iter + 1)
        object.__setattr__(self, "_stats", {})
        object.__setattr__(self, "_hits", 0)
        self.invalidate_all()
        return stats

    def invalidate_tickers(self) -> None:
        object.__setattr__(self, "_tickers", None)

    def invalidate_all(self) -> None:
        object.__setattr__(self, "_tickers", None)
        object.__setattr__(self, "_balance", None)
        object.__setattr__(self, "_ohlcv", {})

    # ----- cached read-only calls -----
    def fetch_ticker(self, symbol, params=None):
        if params:
            return self._md("fetch_ticker", self._raw.fetch_ticker, symbol, params)
        if not self._fresh(self._tickers, self._ticker_ttl) and self._bulk_failed_iter != self._iter:
            try:
                ts = self._clock()
                tickers = self._md("fetch_tickers", self._raw.fetch_tickers)
                object.__setattr__(self, "_tickers", (self._iter, ts, tickers or {}))
            except Exception as e:
                # bulk failed -> behave exactly like before (single-symbol call) for this iteration
                object.__setattr__(self, "_bulk_failed_iter", self._iter)
                logging.debug(f"perf: fetch_tickers failed ({type(e).__name__}) - per-symbol fallback")
        if self._fresh(self._tickers, self._ticker_ttl):
            t = self._tickers[2].get(symbol)
            if t:
                object.__setattr__(self, "_hits", self._hits + 1)
                return dict(t)
        return self._md("fetch_ticker", self._raw.fetch_ticker, symbol)

    def fetch_ohlcv(self, symbol, timeframe="1m", since=None, limit=None, params=None):
        if since is not None or params or not limit:
            return self._md("fetch_ohlcv", self._raw.fetch_ohlcv, symbol, timeframe=timeframe,
                            since=since, limit=limit, params=params or {})
        key = (symbol, timeframe)
        ent = self._ohlcv.get(key)
        if ent is not None and self._fresh(ent, self._ohlcv_ttl) and ent[2] >= limit:
            object.__setattr__(self, "_hits", self._hits + 1)
            return self._slice(ent, timeframe, limit)
        ts = self._clock()
        bars = self._md("fetch_ohlcv", self._raw.fetch_ohlcv, symbol, timeframe=timeframe, limit=limit)
        self._ohlcv[key] = (self._iter, ts, int(limit), [list(b) for b in (bars or [])])
        return [list(b) for b in (bars or [])]

    def _slice(self, ent, timeframe, limit):
        """Same result ccxt gives for fetch_ohlcv(limit=N) at fetch time: candles in
        [t - N*duration, t], last N of them."""
        _, ts, cached_limit, bars = ent
        if limit == cached_limit:
            return [list(b) for b in bars]
        try:
            dur = int(self._raw.parse_timeframe(timeframe))
        except Exception:
            dur = 60
        start_ms = (int(ts) - dur * int(limit)) * 1000
        window = [b for b in bars if b and b[0] >= start_ms]
        return [list(b) for b in window[-int(limit):]]

    def fetch_balance(self, params=None):
        if params:
            return self._timed("fetch_balance", self._raw.fetch_balance, params)
        if self._fresh(self._balance, self._balance_ttl):
            object.__setattr__(self, "_hits", self._hits + 1)
            return copy.deepcopy(self._balance[2])
        ts = self._clock()
        b = self._timed("fetch_balance", self._raw.fetch_balance)
        object.__setattr__(self, "_balance", (self._iter, ts, b))
        return copy.deepcopy(b)


def format_api_stats(stats: Dict[str, List[float]]) -> str:
    parts = []
    total_calls = 0
    total_s = 0.0
    for name, (n, s) in sorted(stats.items(), key=lambda kv: -kv[1][1]):
        if name.startswith("_"):
            continue
        total_calls += n
        total_s += s
        parts.append(f"{name.replace('fetch_', '')} {n}/{s:.1f}s")
    hits = int(stats.get("_cache_hits", [0, 0])[0])
    return f"api {total_calls} calls/{total_s:.1f}s, cache hits {hits} | " + ", ".join(parts)


@dataclass
class MarketRule:
    contractSize: float = 1.0
    step: float = 0.0001
    minAmt: float = 0.0
    precisionAmt: float = 0.0001
    forceInt: bool = False
    pstep: float = 0.0001  # v1.9.2: Price step for limit orders

# ---------- exchange wrapper ----------
class Exchange:
    def __init__(self):
        opts = {
            "enableRateLimit": True, 
            "options": {"defaultType": "swap"},
            "timeout": CCXT_TIMEOUT_MS,  # Env-configurable ccxt HTTP timeout (default 30000ms)
            "asyncio_loop": None,  # Prevent asyncio issues
        }
        if BOT_MODE == "live":
            opts.update({"apiKey": API_KEY, "secret": API_SECRET})
        
        # v2.1: Initialize with retry on network failure
        max_init_retries = 3
        for attempt in range(max_init_retries):
            try:
                self.x = getattr(ccxt, EXCHANGE_ID)(opts)
                try:
                    self.x.set_sandbox_mode(USE_TESTNET)
                except Exception:
                    pass
                
                # v2.1: load_markets can hang - wrap in try/except with retry
                try:
                    self.markets = self.x.load_markets()
                except (ccxt.NetworkError, ccxt.ExchangeNotAvailable, ccxt.RequestTimeout) as e:
                    if attempt < max_init_retries - 1:
                        logging.warning(f"🔌 Network error loading markets (attempt {attempt+1}/{max_init_retries}): {e}")
                        time.sleep(2)
                        continue
                    else:
                        logging.error(f"❌ Failed to load markets after {max_init_retries} attempts - using cached symbols")
                        self.markets = {}  # Empty dict, will use SYMBOLS from config
                
                break  # Success
            except Exception as e:
                if attempt < max_init_retries - 1:
                    logging.warning(f"⚠️ Exchange initialization failed (attempt {attempt+1}/{max_init_retries}): {e}")
                    time.sleep(2)
                    continue
                else:
                    logging.error(f"❌ CRITICAL: Exchange initialization failed after {max_init_retries} attempts!")
                    raise  # Re-raise on final failure
        
        # perf/fast-loop: raw ccxt kept for order paths that need a guaranteed-fresh price
        self.raw = self.x
        if PERF_CACHE_ENABLED:
            self.x = CachedExchangeProxy(self.raw)
            logging.info(f"⚡ perf: market-data cache ON (ticker {PERF_TICKER_TTL_S:.0f}s, ohlcv {PERF_OHLCV_TTL_S:.0f}s, balance {PERF_BALANCE_TTL_S:.0f}s TTL, md timeout {PERF_MD_TIMEOUT_MS}ms)")

        self.symbols = [s for s in SYMBOLS if s in self.markets and s not in BLACKLIST_SYMBOLS]
        self.rules: Dict[str, MarketRule] = {}
        self._extract_all_rules()
        if BLACKLIST_SYMBOLS:
            logging.info(f"⛔ Blacklisted symbols: {BLACKLIST_SYMBOLS}")
        logging.info(f"Using symbols → {self.symbols}")

    # ----- perf/fast-loop iteration hooks (no-ops when the cache is disabled) -----
    def begin_iteration(self) -> Dict[str, List[float]]:
        if isinstance(self.x, CachedExchangeProxy):
            return self.x.begin_iteration()
        return {}

    def invalidate_tickers(self) -> None:
        if isinstance(self.x, CachedExchangeProxy):
            self.x.invalidate_tickers()

    def _extract_rule(self, sym: str) -> MarketRule:
        m = self.markets.get(sym, {})

        cs = float(m.get("contractSize") or 1.0)

        step = 0.0
        try:
            step = float(m.get("limits", {}).get("amount", {}).get("step") or 0.0)
        except Exception:
            step = 0.0

        if step <= 0:
            prec_amt = None
            try:
                prec_amt = m.get("precision", {}).get("amount")
            except Exception:
                prec_amt = None
            if isinstance(prec_amt, (int, float)):
                # v2.0.1: CRITICAL - precision.amount can be either:
                # - Number of decimal places (int >= 1, e.g., 4 means 0.0001)
                # - Actual step value (float < 1, e.g., 0.0001)
                if prec_amt >= 1:
                    # Decimal places format (e.g., 4 -> 10^-4 = 0.0001)
                    step = 10 ** (-int(prec_amt))
                elif 0 < prec_amt < 1:
                    # Direct step value format (e.g., 0.0001)
                    step = prec_amt
                else:
                    # prec_amt == 0 or negative: use fallback
                    step = 0.0001

        if step <= 0:
            step = float(m.get("lot") or 0.0001)
        
        # v1.9.6: Override step for specific symbols (BTC/ETH fractional)
        if sym in _symbol_steps:
            step = _symbol_steps[sym]
            logging.debug(f"SYMBOL_STEP override {sym}: step={step}")

        min_amt = 0.0
        try:
            min_amt = float(m.get("limits", {}).get("amount", {}).get("min") or 0.0)
        except Exception:
            min_amt = 0.0

        force_int = bool(step >= 1.0 or min_amt >= 1.0)

        if sym in FORCE_INT_SET:
            force_int = True
            if step < 1.0: step = 1.0
            if min_amt < 1.0: min_amt = 1.0

        if sym in _min_contracts:
            try:
                mc = float(_min_contracts[sym])
                if mc > min_amt:
                    min_amt = mc
            except Exception:
                pass

        precision_amt = step

        # v1.9.2: Extract price step for limit orders
        pstep = 0.0
        try:
            pstep = float(m.get("limits", {}).get("price", {}).get("step") or 0.0)
        except Exception:
            pstep = 0.0
        
        if pstep <= 0:
            prec_price = None
            try:
                prec_price = m.get("precision", {}).get("price")
            except Exception:
                prec_price = None
            if isinstance(prec_price, (int, float)):
                pstep = 10 ** (-int(prec_price)) if prec_price >= 0 else 0.0001
        
        if pstep <= 0:
            pstep = 0.0001  # Fallback

        return MarketRule(
            contractSize=cs, step=float(step), minAmt=float(min_amt),
            precisionAmt=float(precision_amt), forceInt=force_int, pstep=float(pstep)
        )

    def _extract_all_rules(self) -> None:
        for sym in self.symbols:
            r = self._extract_rule(sym)
            self.rules[sym] = r
            logging.info(
                f"rules {sym}: cs={r.contractSize}, step={r.step}, minAmt={r.minAmt}, precisionAmt={r.precisionAmt}, forceInt={r.forceInt}"
            )

    def fetch_last_price(self, sym: str) -> Optional[float]:
        """v2.1.4: Simplified - relies on ccxt's built-in timeout (30s)"""
        max_retries = 2
        for attempt in range(max_retries):
            try:
                # v2.1.4: Removed timeout_wrapper - ccxt has 30s timeout built-in
                t = self.x.fetch_ticker(sym)
                last = t.get("last")
                return float(last) if last is not None else None
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Ticker timeout for {sym}, retry {attempt+1}/{max_retries}")
                    time.sleep(0.5)
                    continue
                else:
                    logging.error(f"❌ Ticker timeout after retries: {sym}")
                    return None
            except (ccxt.NetworkError, ccxt.ExchangeNotAvailable) as e:
                logging.warning(f"🔌 Network error fetching {sym}: {e} - continuing without price")
                return None  # Don't crash, just skip this symbol
            except Exception as e:
                logging.debug(f"Ticker fetch failed {sym}: {e}")
                return None
        return None

    def fetch_balance_usd(self) -> Tuple[float, float]:
        """
        Fetch balance in USD from Kraken Futures API.
        v1.6.3: Reads portfolioValue from 'flex' account.
        v2.1.4: Simplified - relies on ccxt's built-in timeout (30s).
        """
        max_retries = 2
        for attempt in range(max_retries):
            try:
                # v2.1.4: Removed timeout_wrapper - ccxt has 30s timeout + retry logic
                b = self.x.fetch_balance()
                info = b.get("info", {})
                
                # Kraken Futures: flex account contains multi-collateral margin with portfolioValue in USD
                if isinstance(info, dict) and "accounts" in info:
                    accounts = info.get("accounts", {})
                    if isinstance(accounts, dict):
                        flex_account = accounts.get("flex")
                        if isinstance(flex_account, dict):
                            portfolio_value = flex_account.get("portfolioValue")
                            if portfolio_value is not None:
                                portfolio_usd = float(portfolio_value)
                                if portfolio_usd > 0:
                                    return (portfolio_usd, portfolio_usd)
                
                # Fallback: Try direct USD fields
                total_usd = float(b.get("total", {}).get("USD") or b.get("total", {}).get("usd") or 0.0)
                free_usd = float(b.get("free", {}).get("USD") or b.get("free", {}).get("usd") or 0.0)
                
                if total_usd > 0:
                    return (total_usd, free_usd)
                
                # Last resort: sum all numeric values (may be wrong currency)
                total_dict = b.get("total", {})
                total = float(sum([float(v) for v in total_dict.values() if isinstance(v, (int, float))]))
                return (total, total)
                
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Balance fetch timeout, retry {attempt+1}/{max_retries}")
                    time.sleep(0.5)
                    continue
                else:
                    logging.error(f"❌ Balance fetch timeout after {max_retries} attempts")
                    return (0.0, 0.0)
            except (ccxt.NetworkError, ccxt.ExchangeNotAvailable) as e:
                if attempt < max_retries - 1:
                    logging.warning(f"🔌 Network error fetching balance, retry {attempt+1}/{max_retries}: {e}")
                    time.sleep(1)  # Wait longer for network issues
                    continue
                else:
                    logging.error(f"❌ Balance fetch failed after {max_retries} network errors")
                    return (0.0, 0.0)
            except Exception as e:
                logging.error(f"fetch_balance_usd failed: {e}")
                return (0.0, 0.0)
        
        return (0.0, 0.0)

    def _round_amount(self, sym: str, amount: float) -> float:
        r = self.rules.get(sym, MarketRule())
        amt = max(amount, r.minAmt or r.step)
        return round_step(amt, r.step, r.forceInt)

    def create_market(self, sym: str, side: str, amount: float) -> Any:
        """v1.9.9: Create market order with retry and timeout handling"""
        amt = self._round_amount(sym, amount)
        
        # v1.9.9: Retry logic to prevent bot freezing
        max_retries = 3
        for attempt in range(max_retries):
            try:
                order = self.x.create_order(sym, "market", side, amt, None, {})
                return order
            except ccxt.RequestTimeout as e:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Order timeout attempt {attempt+1}/{max_retries} for {sym}, retrying...")
                    time.sleep(1)
                    continue
                else:
                    logging.error(f"❌ Order failed after {max_retries} attempts: {e}")
                    raise
            except Exception as e:
                logging.error(f"❌ Order creation failed {sym}: {e}")
                raise
        
        return None

    def create_reduce_market(self, sym: str, side: str, amount: float, force_market: bool = False) -> Any:
        """
        v3.5: Smart reduce order with force_market option and better error handling
        
        Args:
            sym: Trading symbol
            side: 'buy' or 'sell'
            amount: Amount to reduce
            force_market: If True, use MARKET order (guaranteed but higher slippage)
                          Use for: timeouts, orphan cleanup, emergency closes
        """
        amt = self._round_amount(sym, amount)
        max_retries = 3
        
        # ─────────────────────────────────────────────────────────────────
        # FORCE MARKET - gwarantowane wykonanie
        # ─────────────────────────────────────────────────────────────────
        if force_market:
            for attempt in range(max_retries):
                try:
                    order = self.x.create_order(
                        sym, "market", side, amt, None, {"reduceOnly": True}
                    )
                    logging.debug(f"FORCE MARKET reduce: {side} {amt} {sym} (attempt {attempt+1})")
                    return order
                    
                except ccxt.RequestTimeout:
                    if attempt < max_retries - 1:
                        logging.warning(f"⏱️ Force market timeout for {sym}, retry {attempt+1}/{max_retries}")
                        time.sleep(1.5)
                        continue
                    logging.error(f"❌ Force market timeout for {sym} after {max_retries} attempts")
                    return None
                    
                except Exception as e:
                    err_str = str(e).lower()
                    if 'wouldnotreduceposition' in err_str or 'would not reduce' in err_str:
                        logging.warning(f"⚠️ Position {sym} already closed (wouldNotReducePosition)")
                        return {"status": "already_closed", "symbol": sym}
                    logging.error(f"Force market reduce failed for {sym}: {e}")
                    return None
            return None
        
        # ─────────────────────────────────────────────────────────────────
        # SMART LIMIT - próbuj limit, fallback do market
        # ─────────────────────────────────────────────────────────────────
        for attempt in range(max_retries):
            try:
                # Get current ticker for mid price (perf/fast-loop: always fresh, bypasses cache)
                ticker = getattr(self, "raw", self.x).fetch_ticker(sym)
                bid = ticker.get('bid')
                ask = ticker.get('ask')
                
                if bid and ask:
                    mid = (float(bid) + float(ask)) / 2.0
                    
                    # Place limit slightly inside spread for better fill
                    if side.lower() in ('sell', 'short'):
                        limit_price = mid * 0.9998  # Trochę poniżej mid
                    else:
                        limit_price = mid * 1.0002  # Trochę powyżej mid
                    
                    # Round price to exchange rules
                    r = self.rules.get(sym, MarketRule())
                    if hasattr(r, 'pstep') and r.pstep > 0:
                        limit_price = round_step(limit_price, r.pstep)
                    
                    try:
                        # Try limit order first (postOnly=False for immediate fill)
                        order = self.x.create_order(
                            sym, "limit", side, amt, limit_price, 
                            {"reduceOnly": True, "postOnly": False}
                        )
                        logging.debug(f"Smart limit reduce: {side} {amt} {sym} @{limit_price:.6f}")
                        return order
                    except Exception:
                        pass  # Fall through to market
                
                # Fallback to market order
                order = self.x.create_order(sym, "market", side, amt, None, {"reduceOnly": True})
                logging.debug(f"Market reduce (fallback): {side} {amt} {sym}")
                return order
                
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Reduce order timeout for {sym}, retry {attempt+1}/{max_retries}")
                    time.sleep(1)
                    continue
                else:
                    logging.error(f"❌ Reduce order timeout for {sym} after {max_retries} attempts")
                    return None
            except Exception as e:
                err_str = str(e).lower()
                # v3.5: Gracefully handle wouldNotReducePosition (position already closed)
                if 'wouldnotreduceposition' in err_str or 'would not reduce' in err_str:
                    logging.warning(f"⚠️ Position {sym} already closed on exchange")
                    return {"status": "already_closed", "symbol": sym}
                logging.error(f"create_reduce failed for {sym}: {e}")
                return None
        
        return None
    
    def get_fill_info(self, sym: str, order: Any, fallback_price: float) -> Tuple[float, float]:
        """v1.9.0: Extract fill price AND filled amount from order with comprehensive retry
        Returns: (fill_price, filled_amount)
        """
        filled_amount = 0.0
        fill_price = fallback_price
        
        try:
            if not order or not isinstance(order, dict):
                return (fallback_price, filled_amount)
            
            # Extract filled amount (normalize field names)
            if 'filled' in order and order['filled']:
                filled_amount = float(order['filled'])
            elif 'amount' in order and order['amount']:
                filled_amount = float(order['amount'])
            elif 'executedQty' in order:  # Binance
                filled_amount = float(order['executedQty'])
            
            # Extract average fill price (normalize field names)
            if 'average' in order and order['average']:
                fill_price = float(order['average'])
            elif 'avgPrice' in order and order['avgPrice']:  # Some exchanges
                fill_price = float(order['avgPrice'])
            elif 'price' in order and order['price']:
                fill_price = float(order['price'])
            # Calculate from fills array if available
            elif 'fills' in order and order['fills']:
                total_cost = 0.0
                total_amount = 0.0
                for fill in order['fills']:
                    if 'price' in fill and 'amount' in fill:
                        amt = float(fill['amount'])
                        prc = float(fill['price'])
                        total_cost += prc * amt
                        total_amount += amt
                if total_amount > 0:
                    fill_price = total_cost / total_amount
                    if filled_amount == 0:
                        filled_amount = total_amount
            
            # Retry with fetch_order if we still don't have good data
            if 'id' in order and order['id'] and (fill_price == fallback_price or filled_amount == 0):
                time.sleep(0.15)  # Longer delay for exchange processing
                for attempt in range(2):  # v1.9.0: Retry up to 2 times
                    try:
                        fetched = self.x.fetch_order(order['id'], sym)
                        if fetched:
                            if 'average' in fetched and fetched['average']:
                                fill_price = float(fetched['average'])
                            if 'filled' in fetched and fetched['filled']:
                                filled_amount = float(fetched['filled'])
                            if fill_price != fallback_price and filled_amount > 0:
                                break
                        time.sleep(0.1)
                    except Exception:
                        continue
        except Exception as e:
            logging.debug(f"get_fill_info failed for {sym}: {e}")
        
        return (fill_price, filled_amount if filled_amount > 0 else 0.0)
    
    def get_fill_price(self, sym: str, order: Any, fallback_price: float) -> float:
        """v1.9.0: Backward compatibility wrapper - returns only price"""
        price, _ = self.get_fill_info(sym, order, fallback_price)
        return price

    def _format_price(self, sym: str, price: float) -> Any:
        """NF1: Format stop price using exchange precision (or MarketRule.pstep fallback)."""
        try:
            p2p = getattr(self.x, "price_to_precision", None)
            if callable(p2p):
                formatted = p2p(sym, float(price))
                if isinstance(formatted, (int, float)):
                    return formatted
                if isinstance(formatted, str):
                    float(formatted)
                    return formatted
        except Exception:
            pass
        rule = getattr(self, "rules", {}).get(sym) if isinstance(getattr(self, "rules", None), dict) else None
        pstep = getattr(rule, "pstep", 0.0) if rule is not None else 0.0
        if pstep and pstep > 0:
            rounded = round(round(float(price) / pstep) * pstep, 10)
            return rounded
        return float(price)

    def verify_order_open(self, sym: str, order_id: str) -> bool:
        """F1: Verify a specific order_id is present in exchange open orders (not just a count)."""
        if not order_id:
            return False
        try:
            orders = self.x.fetch_open_orders(sym)
        except Exception as e:
            logging.warning(f"⚠️ verify_order_open({sym}, {order_id}) failed: {e}")
            return False
        target = str(order_id)
        for o in orders or []:
            if isinstance(o, dict) and str(o.get("id", "")) == target:
                return True
        return False

    def try_native_brackets(
        self,
        sym: str,
        side: str,
        amount: float,
        tp: float = None,
        sl: float = None,
        sl_trigger: Optional[str] = None,
        client_order_id: Optional[str] = None,
    ) -> Tuple[bool, str, str]:
        """v1.9.0 / QRM-7: Place native brackets and return (success, tp_order_id, sl_order_id).
        Verifies specific placed order IDs exist in open orders (F1/NF1/NF3).
        """
        opp = "sell" if side == "buy" else "buy"
        amt = self._round_amount(sym, amount)
        trig = sl_trigger or STOP_TRIGGER
        
        tp_id = ""
        sl_id = ""
        placed_count = 0

        # Try SL first (more critical)
        if sl is not None:
            sl_px = self._format_price(sym, float(sl))
            base_extra: Dict[str, Any] = {"clientOrderId": client_order_id} if client_order_id else {}
            sl_attempts: List[Tuple[str, Dict[str, Any]]] = [
                ("stop",      {"triggerPrice": sl_px, "triggerSignal": trig, "reduceOnly": True, **base_extra}),
                ("stop_loss", {"triggerPrice": sl_px, "triggerSignal": trig, "reduceOnly": True, **base_extra}),
            ]
            for typ, params in sl_attempts:
                try:
                    sl_order = self.x.create_order(sym, typ, opp, amt, None, params)
                    if sl_order and isinstance(sl_order, dict):
                        sl_id = str(sl_order.get('id', ''))
                    placed_count += 1
                    logging.debug(f"Native SL placed: {sl_id}")
                    break
                except Exception as e:
                    logging.debug(f"SL attempt {typ} failed: {e}")
                    continue
        
        # Try TP second
        if tp is not None:
            tp_px = self._format_price(sym, float(tp))
            tp_attempts: List[Tuple[str, Dict[str, Any]]] = [
                ("takeProfit",  {"triggerPrice": tp_px, "triggerSignal": STOP_TRIGGER, "reduceOnly": True}),
                ("take_profit", {"triggerPrice": tp_px, "triggerSignal": STOP_TRIGGER, "reduceOnly": True}),
            ]
            for typ, params in tp_attempts:
                try:
                    tp_order = self.x.create_order(sym, typ, opp, amt, None, params)
                    if tp_order and isinstance(tp_order, dict):
                        tp_id = str(tp_order.get('id', ''))
                    placed_count += 1
                    logging.debug(f"Native TP placed: {tp_id}")
                    break
                except Exception as e:
                    logging.debug(f"TP attempt {typ} failed: {e}")
                    continue
        
        # v1.9.0: VERIFY brackets actually exist
        expected = 0
        if tp is not None: expected += 1
        if sl is not None: expected += 1
        
        if placed_count >= expected:
            # F1: Verify specific order IDs exist in open orders (never rely only on trigger count)
            try:
                time.sleep(0.1)  # Let exchange register orders
                if sl is not None and sl_id:
                    if not self.verify_order_open(sym, sl_id):
                        logging.warning(f"⚠️ Native SL {sl_id} not found in open orders for {sym} - treating placement as failed")
                        return (False, tp_id, sl_id)
                if tp is not None and tp_id:
                    if not self.verify_order_open(sym, tp_id):
                        logging.warning(f"⚠️ Native TP {tp_id} not found in open orders for {sym}")
                        return (False, "", sl_id)
                if (sl is None or sl_id) and (tp is None or tp_id):
                    logging.info(f"✅ Native brackets verified by order ID: tp={tp_id or '-'} sl={sl_id or '-'}")
                    return (True, tp_id, sl_id)
                actual_count = self.count_reduce_only_triggers(sym)
                if actual_count >= expected:
                    logging.info(f"✅ Native brackets verified: {actual_count}/{expected} triggers active")
                    return (True, tp_id, sl_id)
                logging.warning(f"⚠️ Native bracket mismatch: placed {placed_count}, found {actual_count}")
                return (False, tp_id, sl_id)
            except Exception as e:
                logging.warning(f"Native bracket verification failed: {e}")
                return (False, tp_id, sl_id)
        
        return (False, tp_id, sl_id)

    def count_reduce_only_triggers(self, sym: str) -> int:
        try:
            orders = self.x.fetch_open_orders(sym)
        except Exception:
            return 0
        cnt = 0
        for o in orders or []:
            params = o.get("info") or {}
            ro = o.get("reduceOnly")
            ro = bool(ro or (isinstance(params, dict) and str(params.get("reduceOnly", "")).lower() == "true"))
            typ = (o.get("type") or "").lower()
            if ro and typ in ("stop", "takeprofit", "take_profit", "stop_loss"):
                cnt += 1
        return cnt

    def open_notional_usd(self) -> float:
        """Calculate total notional USD exposure from open positions.
        v1.9.9: Added timeout retry protection.
        """
        total = 0.0
        max_retries = 2
        
        for attempt in range(max_retries):
            try:
                poss = self.x.fetch_positions(self.symbols)
                break
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Positions fetch timeout, retry {attempt+1}/{max_retries}")
                    time.sleep(0.5)
                    poss = []
                    continue
                else:
                    logging.error(f"❌ Positions fetch timeout after {max_retries} attempts")
                    poss = []
            except Exception:
                poss = []
                break
        
        for p in poss or []:
            sym = p.get("symbol")
            if sym not in self.symbols:
                continue
            amt = float(p.get("contracts") or p.get("amount") or 0.0)
            if abs(amt) <= 0:
                continue
            last = None
            try:
                last = float(p.get("markPrice") or p.get("indexPrice") or p.get("last") or 0.0)
            except Exception:
                last = 0.0
            if not last:
                last = self.fetch_last_price(sym) or 0.0
            cs = self.rules.get(sym, MarketRule()).contractSize
            total += abs(amt) * abs(last) * max(cs, 1.0)
        return float(total)

# ---------- TA ----------
def ema(values: List[float], period: int) -> List[float]:
    if not values or period <= 0:
        return []
    k = 2 / (period + 1)
    out = []
    ema_prev = values[0]
    for v in values:
        ema_prev = v * k + ema_prev * (1 - k)
        out.append(ema_prev)
    return out

def rsi(values: List[float], period: int = 14) -> List[float]:
    if len(values) < period + 1:
        return [50.0] * len(values)
    gains, losses = [], []
    for i in range(1, period + 1):
        ch = values[i] - values[i-1]
        gains.append(max(ch, 0.0))
        losses.append(abs(min(ch, 0.0)))
    avg_gain = sum(gains) / period
    avg_loss = sum(losses) / period
    out = [50.0] * period
    for i in range(period + 1, len(values)):
        ch = values[i] - values[i-1]
        gain = max(ch, 0.0)
        loss = abs(min(ch, 0.0))
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
        rs = (avg_gain / avg_loss) if avg_loss > 0 else 999.0
        out.append(100 - (100 / (1 + rs)))
    while len(out) < len(values):
        out.insert(0, 50.0)
    return out

def atr(ohlc: List[Dict[str, float]], period: int = 14) -> float:
    if len(ohlc) < period + 1:
        return 0.0
    trs = []
    for i in range(1, len(ohlc)):
        h = float(ohlc[i]["high"]); l = float(ohlc[i]["low"]); c_prev = float(ohlc[i-1]["close"])
        tr = max(h - l, abs(h - c_prev), abs(l - c_prev))
        trs.append(tr)
    return sum(trs[-period:]) / period if len(trs) >= period else (sum(trs) / max(1, len(trs)))

# ---------- trader ----------
@dataclass
class OpenPos:
    symbol: str
    side: str
    entry: float
    size: float
    tp: float
    sl: float
    native_brackets: bool
    last_trail_update: float = 0.0
    opened_at: float = field(default_factory=time.time)  # v1.1: position timestamp
    # v1.8: Layered TP fields
    tp1: float = 0.0  # First TP level (partial close)
    tp1_hit: bool = False  # Whether TP1 was hit
    partial_closed: float = 0.0  # Amount already closed at TP1
    peak_price: float = 0.0  # Peak price for trailing (updated after TP1)
    initial_size: float = 0.0  # Original size before partial close
    # v2.1: Breakeven protection flag
    breakeven_set: bool = False  # Track if breakeven was already activated (prevent loop)
    # v1.9.0: Idempotency & tracking
    tp1_processing: bool = False  # Guard against double TP1 close
    native_tp_id: str = ""  # Native TP order ID for tracking
    native_sl_id: str = ""  # Native SL order ID for tracking
    last_reconcile: float = 0.0  # Last reconciliation timestamp
    # v2.1.6: TP1 timing for reconciliation grace period
    # v3.5: MFE tracking for intelligent timeout
    mfe_pct: float = 0.0  # Maximum Favorable Excursion %
    trailing_active: bool = False  # Whether switched to trailing mode
    last_tp1_time: float = 0.0  # Timestamp of last TP1 partial close (prevent race condition)
    # v2.1.3: Adoption flag
    is_adopted: bool = False  # True if position was adopted from exchange (don't auto partial-close)
    # v2.1.10: Adoption grace period to prevent infinite re-adoption during network issues
    adoption_time: float = 0.0  # Timestamp when position was adopted (prevent immediate removal)
    is_remnant: bool = False  # fix/leftover: True if adopted dust remnant (< REMNANT_NOTIONAL_USD)
    trail_gap_pct: float = 0.0  # feat/donchian-1h: per-position ATR trailing gap override (0 = use default)


# ========== feat/v20-fees-and-donchian-1h: pure signal & backoff helpers ==========

def is_http_503_error(exc: Exception) -> bool:
    """Return True if exception looks like a transient Kraken HTTP 503 / server unavailable error."""
    if isinstance(exc, ccxt.ExchangeNotAvailable):
        return True
    msg = str(exc).lower()
    return ("503" in msg) or ("service unavailable" in msg) or ("no server is available" in msg)


def compute_503_backoff(consecutive_503: int) -> float:
    """Bounded backoff for transient HTTP 503 errors: 5s -> 15s -> 30s cap."""
    idx = max(0, min(int(consecutive_503) - 1, len(HTTP_503_BACKOFF_STEPS) - 1))
    return float(HTTP_503_BACKOFF_STEPS[idx])


def completed_bars_1h(bars: List[Dict[str, float]], now_ms: Optional[int] = None) -> List[Dict[str, float]]:
    """Drop the currently-forming 1h candle if its open timestamp is < 1h ago (no lookahead/repaint)."""
    if not bars:
        return []
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    last_ts = int(bars[-1].get("time") or 0)
    if last_ts > 0 and (now_ms - last_ts) < 3_600_000:
        return list(bars[:-1])
    return list(bars)


def calc_atr_from_bars(bars: List[Dict[str, float]], period: int = 14) -> float:
    """Wilder ATR(period) from OHLCV dicts with keys high, low, close."""
    if len(bars) <= period or period <= 0:
        return 0.0
    trs: List[float] = []
    for i in range(1, len(bars)):
        hi = float(bars[i]["high"])
        lo = float(bars[i]["low"])
        pc = float(bars[i - 1]["close"])
        trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
    if len(trs) < period:
        return 0.0
    atr_val = sum(trs[:period]) / period
    for tr in trs[period:]:
        atr_val = (atr_val * (period - 1) + tr) / period
    return float(atr_val)


def evaluate_btc_trend_1h(
    btc_bars: List[Dict[str, float]],
    fast: int = 20,
    slow: int = 50,
    now_ms: Optional[int] = None,
) -> Optional[str]:
    """Determine BTC 1h trend direction on completed candles: 'buy' if EMA20>EMA50, 'sell' if EMA20<EMA50."""
    closed = completed_bars_1h(btc_bars, now_ms=now_ms)
    if len(closed) < slow:
        return None
    closes = [float(b["close"]) for b in closed]
    e_fast = ema(closes, fast)
    e_slow = ema(closes, slow)
    if not e_fast or not e_slow:
        return None
    if e_fast[-1] > e_slow[-1]:
        return "buy"
    if e_fast[-1] < e_slow[-1]:
        return "sell"
    return None


def completed_bars_1d(bars: List[Dict[str, float]], now_ms: Optional[int] = None) -> List[Dict[str, float]]:
    """Keep ONLY closed D1 candles (time + 86_400_000 <= now_ms) to prevent look-ahead/repaint."""
    if not bars:
        return []
    if now_ms is None:
        now_ms = int(time.time() * 1000)
    out: List[Dict[str, float]] = []
    for b in bars:
        ts = int(b.get("time") or 0)
        if ts > 0 and (ts + 86_400_000) <= now_ms:
            out.append(b)
    return out


def evaluate_btc_d1_regime(
    btc_d1_bars: List[Dict[str, float]],
    period: int = DONCHIAN_BTC_D1_SMA_PERIOD,
    now_ms: Optional[int] = None,
) -> Optional[str]:
    """Determine BTC D1 regime on strictly closed D1 candles: 'buy' if close > SMA(period), 'sell' if close < SMA(period)."""
    if period <= 0:
        return None
    closed = completed_bars_1d(btc_d1_bars, now_ms=now_ms)
    if len(closed) < period:
        return None
    try:
        closes = [float(b["close"]) for b in closed[-period:]]
    except (TypeError, ValueError, KeyError):
        return None
    if not all(math.isfinite(c) for c in closes):
        return None
    sma_val = sum(closes) / float(period)
    last_close = closes[-1]
    if last_close > sma_val:
        return "buy"
    if last_close < sma_val:
        return "sell"
    return None


def evaluate_donchian_1h_signal(
    sym_bars: List[Dict[str, float]],
    btc_trend: Optional[str],
    lookback: int = DONCHIAN_LOOKBACK,
    atr_period: int = DONCHIAN_ATR_PERIOD,
    sl_atr: float = DONCHIAN_SL_ATR_MULT,
    tp1_atr: float = DONCHIAN_TP1_ATR_MULT,
    tp_atr: float = DONCHIAN_TP_ATR_MULT,
    trail_atr: float = DONCHIAN_TRAIL_ATR_MULT,
    sl_min_pct: float = DONCHIAN_SL_MIN_PCT,
    sl_max_pct: float = DONCHIAN_SL_MAX_PCT,
    now_ms: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """Evaluate Donchian(lookback) breakout + EMA20/50 + BTC trend alignment on completed 1h candles."""
    if btc_trend not in ("buy", "sell"):
        return None
    closed = completed_bars_1h(sym_bars, now_ms=now_ms)
    min_bars = max(50, lookback + 2, atr_period + 2)
    if len(closed) < min_bars:
        return None
    closes = [float(b["close"]) for b in closed]
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    if not e20 or not e50:
        return None

    last_bar = closed[-1]
    prior = closed[-(lookback + 1):-1]
    if len(prior) < lookback:
        return None
    hi_lb = max(float(b["high"]) for b in prior)
    lo_lb = min(float(b["low"]) for b in prior)
    price = float(last_bar["close"])
    if price <= 0:
        return None

    side: Optional[str] = None
    if btc_trend == "buy" and price > hi_lb and e20[-1] > e50[-1]:
        side = "buy"
    elif btc_trend == "sell" and price < lo_lb and e20[-1] < e50[-1]:
        side = "sell"
    if side is None:
        return None

    atr_val = calc_atr_from_bars(closed, atr_period)
    if atr_val <= 0:
        return None

    sl_pct = max(sl_min_pct, min(sl_max_pct, (sl_atr * atr_val) / price))
    tp1_pct = max(sl_pct * 1.25, (tp1_atr * atr_val) / price)
    tp_pct = max(sl_pct * 2.5, (tp_atr * atr_val) / price)
    trail_gap_pct = max(0.006, min(0.060, (trail_atr * atr_val) / price))

    return {
        "side": side,
        "close": price,
        "atr": atr_val,
        "sl_pct": sl_pct,
        "tp1_pct": tp1_pct,
        "tp_pct": tp_pct,
        "trail_gap_pct": trail_gap_pct,
        "bar_ts": int(last_bar.get("time") or 0),
        "donchian_high": hi_lb,
        "donchian_low": lo_lb,
    }

# ========== fix/drawdown-trading-pnl (004): trading-PnL ledger ==========
# Kraken multi-collateral ("flex") account:
#   portfolioValue = balanceValue + totalUnrealized
#   balanceValue   = sum(quantity_c * price_c) over collateral currencies c (ALGO, XLM, XRP, USD, ...)
# Between two balance snapshots the change of balanceValue splits into
#   price effect    = sum(q_prev * (p_now - p_prev))          <- collateral revaluation (NOT trading)
#   quantity effect = sum((q_now - q_prev) * p_now)           <- fees, realized PnL, funding,
#                                                               conversion spread, transfers
# The ledger accumulates the quantity effect (realized trading result after costs) and adds
# the change in unrealized PnL: trading equity = basis + realized + d(unrealized).
# NOTE: external flows (deposits/withdrawals/transfers/conversions between collateral
# coins) also change quantities and are therefore counted as PnL (known limitation,
# same as the old equity-based check; no automatic adjustment).


def flex_collateral_snapshot(balance: Any) -> Optional[Dict[str, Any]]:
    """Extract per-currency quantity/price, balanceValue, portfolioValue and unrealized PnL
    from a ccxt fetch_balance() result. Returns None if the flex account is unavailable."""
    try:
        info = balance.get("info", {}) if isinstance(balance, dict) else {}
        accounts = info.get("accounts", {}) if isinstance(info, dict) else {}
        flex = accounts.get("flex") if isinstance(accounts, dict) else None
        if not isinstance(flex, dict):
            return None
        pv = flex.get("portfolioValue")
        if pv is None:
            return None
        pv = float(pv)
        cur = flex.get("currencies") or {}
        qty: Dict[str, float] = {}
        px: Dict[str, float] = {}
        for c, d in cur.items():
            if not isinstance(d, dict):
                continue
            q = float(d.get("quantity") or 0.0)
            v = d.get("value")
            qty[str(c).upper()] = q
            if v is not None and abs(q) > 1e-12:
                px[str(c).upper()] = float(v) / q
        bv = flex.get("balanceValue")
        if bv is None:
            bv = sum(qty[c] * px.get(c, 0.0) for c in qty)
        bv = float(bv)
        upnl = flex.get("totalUnrealized")
        upnl = float(upnl) if upnl is not None else pv - bv
        if pv <= 0:
            return None
        return {"pv": pv, "bv": bv, "upnl": upnl, "qty": qty, "px": px}
    except Exception:
        return None


class TradingPnlLedger:
    """Tracks the bot's trading result after fees independently of collateral prices."""

    def __init__(self) -> None:
        self.ready = False
        self.basis = 0.0            # portfolioValue at first valid snapshot (trading-PnL basis)
        self.realized = 0.0         # accumulated quantity effect (fees, realized PnL, funding, spread)
        self.start_upnl = 0.0
        self.upnl = 0.0
        self.prev: Optional[Dict[str, Any]] = None
        self.peak = 0.0             # peak trading equity

    @property
    def equity(self) -> float:
        """Trading equity = basis + realized trading PnL + change in unrealized PnL."""
        return self.basis + self.realized + (self.upnl - self.start_upnl)

    def update(self, snap: Dict[str, Any]) -> None:
        if not self.ready:
            self.ready = True
            self.basis = snap["pv"]
            self.start_upnl = snap["upnl"]
            self.upnl = snap["upnl"]
            self.prev = snap
            self.peak = self.equity
            logging.info(f"📐 TRADING-PNL drawdown basis initialized: basis=${self.basis:.2f} "
                         f"(portfolioValue), unrealized=${self.start_upnl:.2f}, mode={DRAWDOWN_BASIS}")
            return
        prev = self.prev or snap
        qty_effect = 0.0
        px_effect = 0.0
        for c in set(prev["qty"]) | set(snap["qty"]):
            q0 = prev["qty"].get(c, 0.0)
            q1 = snap["qty"].get(c, 0.0)
            p0 = prev["px"].get(c)
            p1 = snap["px"].get(c)
            p_now = p1 if p1 is not None else p0
            p_prev = p0 if p0 is not None else p1
            if p_now is None or p_prev is None:
                continue
            qty_effect += (q1 - q0) * p_now
            px_effect += q0 * (p_now - p_prev)
        self.realized += qty_effect
        self.upnl = snap["upnl"]
        self.prev = snap
        if self.equity > self.peak:
            self.peak = self.equity

    def drawdown(self) -> float:
        if self.peak <= 0:
            return 0.0
        return max(0.0, (self.peak - self.equity) / self.peak)


class Trader:
    def __init__(self, ex: Exchange):
        self.ex = ex
        self.open: Dict[int, OpenPos] = {}
        self.next_id = 1
        self.streak_losses = 0
        self.pnl_today = 0.0
        self.cooldown_until = 0.0
        self.iteration_count = 0  # v1.5: Track main loop iterations for dashboard heartbeat
        # v1.6.7: ATR Strike Protection - recovery trades before cooldown
        self.recovery_mode = False  # True after 3 losses, before cooldown
        self.recovery_trades_remaining = 0  # How many recovery attempts left
        # v2.0: COOLDOWN BUG FIX - track last close time per symbol (not just open positions!)
        self.symbol_last_close_time: Dict[str, float] = {}  # symbol -> timestamp when last closed
        self.symbol_cooldowns: Dict[str, float] = {}  # symbol -> timestamp when cooldown ends (legacy)
        # v2.0: OVERTRADING FIX - daily trade limits per symbol
        self.symbol_trade_count_daily: Dict[str, int] = {}  # symbol -> count of trades today
        self.daily_counter_reset_date = get_utc_date()  # Track last reset date
        # v2.0: SPACING FIX - prevent rapid-fire entries across all symbols
        self.last_trade_time: float = 0.0  # Global last trade timestamp
        # v2.1: CONNECTION RESILIENCE - prevent bot freezing during internet outage
        self.last_successful_api_call: float = time.time()  # Track API health
        self.consecutive_api_failures: int = 0  # Count failures
        self.degraded_mode: bool = False  # Reduce API calls if connection unstable
        # v1: per-symbol statistics
        self.symbol_stats: Dict[str, SymbolStats] = {}
        try:
            for s in self.ex.symbols:
                self.symbol_stats[s] = SymbolStats(symbol=s, last_reset_date=get_utc_date())
        except Exception:
            self.symbol_stats = {}
        
        # v1.1: drawdown tracking (FIXED: use current equity, not budget!)
        current_equity, _ = self.ex.fetch_balance_usd()
        # v1.6.3 FIX: Peak should be current_equity only (historical peak), NOT budget!
        # Budget increase should not trigger drawdown check on restart
        self.peak_equity = current_equity  # Track actual equity peak, not budget target
        # fix/drawdown-trading-pnl (004): trading-PnL ledger (lazy init on first balance read)
        self.tp_ledger = TradingPnlLedger()
        self._tp_last_warn_ts = 0.0
        self.emergency_mode = False
        
        # Throttle warning logs (don't spam)
        self.last_equity_warning_ts = 0.0
        self.last_testnet_fallback_ts = 0.0
        
        # v1.3: Anti-spam flags for logging
        self._adopted_at_start = False  # Prevent repeated adopt spam
        self._loss_guard_logged_active = False  # Track loss_guard log state
        self._last_watchdog_log_ts = 0.0  # Throttle watchdog logs
        self._filter_db_log_last: Dict[Tuple[str, str], float] = {}  # Throttle volume_filter/daily_limit logs
        self._ohlcv_1h_cache: Dict[str, Tuple[int, List[Dict[str, float]]]] = {}  # (hour_bucket, bars)
        self._donchian_last_bar_ts: Dict[str, int] = {}  # Prevent re-entry on same 1h bar
        self._last_capital_refresh_ts: float = 0.0
        
        # v2.1: PROFIT PROTECTION STATS - track effectiveness
        self.breakeven_triggers = 0  # Count how many times breakeven activated
        self.tp1_hits = 0  # Count TP1 partial closes
        self.trailing_updates = 0  # Count trailing SL updates
        
        logging.info(f"📊 Drawdown tracking initialized: current_equity=${current_equity:.2f}, peak_equity=${self.peak_equity:.2f}, budget=${SESSION_BUDGET_USD:.2f}")
        
        # v2.0: Initialize Adaptive Universe components
        if ADAPTIVE_MODULE_AVAILABLE:
            # Initialize symbol configs
            init_symbol_configs(self.ex.symbols)
            
            # Create adaptive trader engine
            equity, _ = self.ex.fetch_balance_usd()
            self.adaptive = AdaptiveUniverseTrader(
                total_capital=equity if equity > 0 else SESSION_BUDGET_USD,
                symbols=self.ex.symbols,
                max_positions=MAX_OPEN_POSITIONS,
                max_capital_utilization=MAX_CAPITAL_UTILIZATION,  # V3.3 FIX #2: Pass from env
            )
            logging.info(f"🚀 Adaptive Universe Module initialized (utilization={MAX_CAPITAL_UTILIZATION*100:.0f}%)")
        else:
            self.adaptive = None

    # ========== v3.0: PER-SYMBOL INTELLIGENCE ==========
    
    def get_win_rate(self, symbol: str, last_n: int = 20) -> float:
        """
        v3.5 FIXED: Get historical win rate for symbol from last N trades
        Returns value 0.0-1.0 (e.g., 0.65 = 65% win rate)
        FIXED: Use 'pnl' column instead of non-existent 'data' column
        """
        try:
            conn = sqlite3.connect(DB_PATH)
            c = conn.cursor()
            # v3.5: FIXED SQL - use correct column names from schema
            # Schema: ts, kind, symbol, side, size, price, tp, sl, pnl, extra
            c.execute("""
                SELECT pnl FROM events 
                WHERE symbol=? AND kind IN ('close', 'stop_loss', 'take_profit', 'tp1_timeout')
                AND pnl IS NOT NULL
                ORDER BY ts DESC LIMIT ?
            """, (symbol, last_n))
            rows = c.fetchall()
            conn.close()
            
            if not rows:
                logging.debug(f"get_win_rate({symbol}): No history, defaulting to 0.5")
                return 0.5  # Default: assume 50% if no history
            
            wins = 0
            total = 0
            for (pnl_val,) in rows:
                try:
                    pnl = float(pnl_val)
                    # Count as win if PnL > 0 (even small profits)
                    if pnl > 0:
                        wins += 1
                    total += 1
                except:
                    continue
            
            if total == 0:
                return 0.5
            
            win_rate = wins / total
            return win_rate
        except Exception as e:
            logging.debug(f"get_win_rate failed for {symbol}: {e}")
            return 0.5  # Default on error
    
    def get_position_size_multiplier(self, symbol: str) -> float:
        """
        Dynamic position sizing based on historical win rate
        Returns multiplier (0.5 to 1.2) to adjust position size
        """
        win_rate = self.get_win_rate(symbol, last_n=20)
        
        if win_rate > 0.6:  # Excellent performer (>60% WR)
            return 1.2  # 20% larger positions
        elif win_rate > 0.45:  # Good performer (>45% WR)
            return 1.0  # Standard size
        elif win_rate > 0.3:  # Weak performer (30-45% WR)
            return 0.7  # 30% smaller positions
        else:  # Very weak performer (<30% WR)
            return 0.5  # 50% smaller positions
    
    def check_volume_confirmation(self, symbol: str) -> Tuple[bool, float]:
        """
        Check if current volume meets symbol's requirements
        Returns (is_valid, current_ratio)
        """
        try:
            rule = get_symbol_rule(symbol)
            ticker = self.ex.x.fetch_ticker(symbol)
            
            # Get 24h volume (quote currency, e.g., USD)
            volume_24h = ticker.get('quoteVolume', 0)
            
            # For symbols without historical average, use absolute minimum
            # DOGE: $2M+, others: $1M+
            symbol_short = symbol.replace("/USD:USD", "").split("/")[0]
            if symbol_short == "DOGE":
                min_absolute = 2_000_000  # $2M for DOGE
            else:
                min_absolute = 1_000_000  # $1M for others
            
            # Simple check: volume must exceed minimum
            # TODO: Could enhance with rolling average from historical data
            current_ratio = volume_24h / min_absolute if min_absolute > 0 else 1.0
            
            is_valid = current_ratio >= rule.min_volume_ratio
            
            if not is_valid:
                logging.debug(f"📊 VOLUME CHECK {symbol}: ${volume_24h:,.0f} / ${min_absolute:,.0f} = {current_ratio:.2f}x (need {rule.min_volume_ratio:.2f}x)")
            
            return is_valid, current_ratio
        except Exception as e:
            logging.debug(f"Volume check failed for {symbol}: {e}")
            return True, 1.0  # Allow on error (fail-open)
    
    def check_time_of_day(self, symbol: str) -> Tuple[bool, int]:
        """
        Check if current time is within symbol's allowed trading hours (UTC)
        Returns (is_valid, current_hour)
        """
        rule = get_symbol_rule(symbol)
        current_hour = datetime.now(timezone.utc).hour
        
        # Handle hour ranges that wrap around midnight (e.g., 22-2)
        if rule.hour_start <= rule.hour_end:
            is_valid = rule.hour_start <= current_hour <= rule.hour_end
        else:  # Wraps midnight
            is_valid = current_hour >= rule.hour_start or current_hour <= rule.hour_end
        
        return is_valid, current_hour
    
    def check_volatility_requirement(self, symbol: str, last: float, atr: float) -> Tuple[bool, float]:
        """
        Check if ATR meets symbol's minimum volatility requirement
        Returns (is_valid, atr_pct)
        """
        rule = get_symbol_rule(symbol)
        atr_pct = (atr / last) if last > 0 else 0.0
        is_valid = atr_pct >= rule.min_atr_pct
        return is_valid, atr_pct
    
    def select_strategy_for_symbol(self, symbol: str) -> dict:
        """
        v3.1: Select optimal trading parameters for symbol based on backtest analysis
        Returns dict with: sl_pct, tp_pct, tp1_pct, leverage, trail_gap, min_score
        
        KLASY (oparte na backteście):
          STRONG  = ETH, ADA, ATOM, DOT (65-80% WR, full allocation)
          MEDIUM  = XRP, SOL, BTC (40-50% WR, reduced allocation)
          STRICT  = AVAX, UNI, LINK, LTC, DOGE (0-43% WR, minimal allocation + strict filters)
        """
        symbol_short = symbol.replace("/USD:USD", "").split("/")[0]
        
        # Per-symbol strategy definitions (from DEFINITIVE_CONFIG_v3.1)
        strategies = {
            # STRONG performers (65-80% WR)
            "ETH": {
                "sl_pct": 0.012, "tp_pct": 0.036, "tp1_pct": 0.018,
                "leverage": 3, "trail_gap": 0.010, "min_score": 70,
                "notes": "Best performer - keep tight stops"
            },
            "ADA": {
                "sl_pct": 0.018, "tp_pct": 0.054, "tp1_pct": 0.027,
                "leverage": 3, "trail_gap": 0.012, "min_score": 72,
                "notes": "Solid performer - standard params"
            },
            "ATOM": {
                "sl_pct": 0.022, "tp_pct": 0.066, "tp1_pct": 0.033,
                "leverage": 3, "trail_gap": 0.015, "min_score": 72,
                "notes": "80% WR - increased TP for better R:R"
            },
            "DOT": {
                "sl_pct": 0.022, "tp_pct": 0.066, "tp1_pct": 0.033,
                "leverage": 3, "trail_gap": 0.015, "min_score": 72,
                "notes": "71% WR - increased TP for better R:R"
            },
            
            # MEDIUM performers (40-50% WR)
            "XRP": {
                "sl_pct": 0.020, "tp_pct": 0.060, "tp1_pct": 0.030,
                "leverage": 3, "trail_gap": 0.015, "min_score": 80,
                "notes": "31% WR but high R:R (4.70) - stricter entry"
            },
            "SOL": {
                "sl_pct": 0.022, "tp_pct": 0.066, "tp1_pct": 0.033,
                "leverage": 3, "trail_gap": 0.015, "min_score": 78,
                "notes": "40% WR - wider SL (was 1.8%, now 2.2%)"
            },
            "BTC": {
                "sl_pct": 0.010, "tp_pct": 0.030, "tp1_pct": 0.015,
                "leverage": 2, "trail_gap": 0.008, "min_score": 82,
                "notes": "50% WR but R:R 0.21 - PRECISION MODE (tighter SL/TP)"
            },
            "MATIC": {
                "sl_pct": 0.020, "tp_pct": 0.060, "tp1_pct": 0.030,
                "leverage": 3, "trail_gap": 0.015, "min_score": 78,
                "notes": "Medium performer - standard params"
            },
            
            # STRICT performers (0-43% WR) - minimal allocation + strict filters
            "DOGE": {
                "sl_pct": 0.045, "tp_pct": 0.135, "tp1_pct": 0.067,
                "leverage": 2, "trail_gap": 0.020, "min_score": 88,
                "notes": "0% WR, -$17.82 loss - WIDE STOPS (was 2.8%, now 4.5%), STRICT HOURS (9-14 UTC), 200% volume req"
            },
            "AVAX": {
                "sl_pct": 0.030, "tp_pct": 0.090, "tp1_pct": 0.045,
                "leverage": 2, "trail_gap": 0.018, "min_score": 82,
                "notes": "43% WR, -$5.50 loss - wider SL (was 2.2%, now 3.0%)"
            },
            "UNI": {
                "sl_pct": 0.025, "tp_pct": 0.075, "tp1_pct": 0.037,
                "leverage": 2, "trail_gap": 0.015, "min_score": 85,
                "notes": "25% WR, -$1.94 loss - wider SL (was 1.9%, now 2.5%)"
            },
            "LINK": {
                "sl_pct": 0.028, "tp_pct": 0.084, "tp1_pct": 0.042,
                "leverage": 2, "trail_gap": 0.018, "min_score": 85,
                "notes": "0% WR, -$1.59 loss - wider SL (was 2.0%, now 2.8%)"
            },
            "LTC": {
                "sl_pct": 0.025, "tp_pct": 0.075, "tp1_pct": 0.037,
                "leverage": 2, "trail_gap": 0.016, "min_score": 85,
                "notes": "0% WR, -$0.54 loss - wider SL (was 1.8%, now 2.5%)"
            },
        }
        
        # Default strategy for symbols not explicitly defined
        default_strategy = {
            "sl_pct": 0.020, "tp_pct": 0.060, "tp1_pct": 0.030,
            "leverage": 3, "trail_gap": 0.015, "min_score": 75,
            "notes": "Default medium-risk strategy"
        }
        
        return strategies.get(symbol_short, default_strategy)
    
    # ========== v3.1: ADVANCED FILTERS (HOURS, DAILY LIMIT, VOLUME) ==========
    
    def is_symbol_trading_hour(self, sym: str) -> bool:
        """
        v3.1: Sprawdza czy obecna godzina jest w dozwolonym zakresie dla symbolu.
        
        Bazuje na analizie PnL per godzina:
        - ETH: best 09:00, worst 04:00 → 07-17 UTC
        - DOGE: wszystkie godziny stratne → tylko 09-14 UTC
        - etc.
        """
        from datetime import datetime, timezone
        
        current_hour = datetime.now(timezone.utc).hour
        
        # Pobierz dozwolone godziny dla symbolu
        hours_range = _symbol_hours.get(sym, DEFAULT_TRADING_HOURS)
        start_hour, end_hour = hours_range
        
        # Sprawdź czy obecna godzina jest w zakresie
        if start_hour <= end_hour:
            in_range = start_hour <= current_hour <= end_hour
        else:
            # Obsługa przypadku gdy zakres przechodzi przez północ (np. 22-06)
            in_range = current_hour >= start_hour or current_hour <= end_hour
        
        if not in_range:
            logging.debug(f"⏰ v3.1 HOURS FILTER: {sym} blocked at {current_hour}:00 UTC (allowed: {start_hour}-{end_hour})")
        
        return in_range
    
    def _should_log_filter_event(self, kind: str, sym: str, now: Optional[float] = None) -> bool:
        """Throttle repetitive hours_filter/volume_filter/daily_limit DB & INFO logs to once per FILTER_DB_LOG_THROTTLE_SEC."""
        if not hasattr(self, "_filter_db_log_last"):
            self._filter_db_log_last = {}
        ts = time.time() if now is None else float(now)
        key = (kind, sym)
        last = self._filter_db_log_last.get(key)
        if last is None or (ts - last) >= FILTER_DB_LOG_THROTTLE_SEC:
            self._filter_db_log_last[key] = ts
            return True
        return False

    @staticmethod
    def _breakeven_sl(entry: float, side: str) -> float:
        """Compute breakeven SL with optional fee/slippage buffer in the profitable direction."""
        buf = max(0.0, float(BREAKEVEN_BUFFER_PCT))
        if side == "buy":
            return entry * (1.0 + buf)
        return entry * (1.0 - buf)

    @staticmethod
    def _is_breakeven_scratch_exit(op: OpenPos, pnl: float, notional: float = 0.0) -> bool:
        """True if exit is a breakeven/scratch (exact ~$0 or tiny fee/slippage loss after BE was armed)."""
        if abs(pnl) <= 0.001:
            return True
        if getattr(op, "breakeven_set", False) and pnl <= 0.001:
            # Allow tiny slippage/fee loss on a BE stop (up to max($0.05, 0.30% of notional))
            tol = max(0.05, abs(float(notional)) * 0.003)
            if abs(pnl) <= tol:
                return True
        return False

    @staticmethod
    def _compute_emergency_sl(entry: float, side: str, bot_sl: float) -> float:
        """F8: Single source of truth using EMERGENCY_SL_MULTIPLIER (default 2.5)."""
        mult = max(1.0, float(EMERGENCY_SL_MULTIPLIER))
        base_dist = abs(float(bot_sl) - float(entry))
        if base_dist <= 0:
            base_dist = float(entry) * max(float(FIXED_SL_PCT), 0.005)
        em_dist = base_dist * mult
        if side == "buy":
            return max(1e-9, float(entry) - em_dist)
        return float(entry) + em_dist

    @staticmethod
    def _compute_buffered_native_sl(entry: float, side: str, bot_sl: float) -> float:
        """QRM-7 Item 7: Catastrophic native SL placed beyond bot SL so software SL remains primary.
        - Loss side of entry: distance from entry = max(bot_dist * NATIVE_SL_MIN_DIST_MULT, bot_dist + bot_sl * NATIVE_SL_BUFFER_PCT).
        - BE / profit side of entry: bot_sl shifted away from market by NATIVE_SL_BUFFER_PCT.
        """
        buf = max(0.0, float(NATIVE_SL_BUFFER_PCT))
        min_mult = max(1.0, float(NATIVE_SL_MIN_DIST_MULT))
        entry_f = float(entry)
        sl_f = float(bot_sl)
        if side == "buy":
            if sl_f < entry_f:
                bot_dist = entry_f - sl_f
                native_dist = max(bot_dist * min_mult, bot_dist + sl_f * buf)
                return max(1e-9, entry_f - native_dist)
            return max(1e-9, sl_f * (1.0 - buf))
        else:
            if sl_f > entry_f:
                bot_dist = sl_f - entry_f
                native_dist = max(bot_dist * min_mult, bot_dist + sl_f * buf)
                return entry_f + native_dist
            return sl_f * (1.0 + buf)

    @staticmethod
    def _is_valid_stop_side(side: str, stop_price: float, ref_price: float) -> bool:
        """Verify stop_price is on the correct side of market (LONG: < ref, SHORT: > ref)."""
        if stop_price <= 0:
            return False
        if ref_price <= 0:
            return True
        if side == "buy":
            return stop_price < ref_price
        return stop_price > ref_price

    @staticmethod
    def _make_native_sl_cid(sym: str) -> str:
        prefix = NATIVE_SL_CLIENT_ORDER_PREFIX
        ts_part = f"{int(time.time() * 1000) % 1000000:06d}"
        rnd_part = uuid.uuid4().hex[:4]
        max_clean = max(1, 27 - len(prefix) - len(ts_part) - len(rnd_part) - 2)
        clean = "".join(ch for ch in sym.upper() if ch.isalnum())[:max_clean]
        return f"{prefix}{clean}-{ts_part}-{rnd_part}"[:27]

    @staticmethod
    def _classify_reduce_only_order(order: Dict[str, Any], pos_side: str, ref_price: float = 0.0) -> str:
        """F2: Distinguish reduceOnly SL orders from TP orders (returns 'sl', 'tp', or 'other')."""
        if not isinstance(order, dict):
            return "other"
        params = order.get("info") or {}
        ro = order.get("reduceOnly")
        ro = bool(ro or (isinstance(params, dict) and str(params.get("reduceOnly", "")).lower() == "true"))
        if not ro:
            return "other"
        opp = "sell" if pos_side == "buy" else "buy"
        order_side = str(order.get("side") or "").lower()
        if order_side and order_side != opp:
            return "other"
        otype = str(order.get("type") or (params.get("orderType") if isinstance(params, dict) else "") or "").lower()
        if any(k in otype for k in ("take_profit", "takeprofit", "tp")):
            return "tp"
        if any(k in otype for k in ("stop", "stp", "sl")):
            return "sl"
        px = float(order.get("stopPrice") or order.get("triggerPrice") or order.get("price") or 0.0)
        if px > 0 and ref_price > 0:
            if pos_side == "buy":
                return "tp" if px > ref_price else "sl"
            return "tp" if px < ref_price else "sl"
        return "other"

    @staticmethod
    def _is_order_already_gone_error(exc: Exception) -> bool:
        """NF2: Treat ccxt.OrderNotFound and Kraken/ccxt not-found error variants as already closed."""
        if isinstance(exc, ccxt.OrderNotFound):
            return True
        err_low = str(exc).lower()
        return any(
            k in err_low
            for k in (
                "ordernotfound",
                "notfound",
                "not found",
                "does not exist",
                "unknown order",
                "already",
                "filled",
                "cancelled",
                "canceled",
            )
        )

    def _place_sl_order(self, sym: str, side: str, size: float, sl_price: float, cid: Optional[str] = None) -> Tuple[bool, str]:
        """Call try_native_brackets with mark trigger & clientOrderId (backward-compatible with 5-arg mocks)."""
        try:
            sl_placed, _, sl_id = self.ex.try_native_brackets(
                sym, side, size, tp=None, sl=sl_price,
                sl_trigger=NATIVE_SL_TRIGGER, client_order_id=cid,
            )
        except TypeError:
            sl_placed, _, sl_id = self.ex.try_native_brackets(sym, side, size, tp=None, sl=sl_price)
        return bool(sl_placed), str(sl_id or "")

    def _enqueue_pending_cancel(self, sym: str, order_id: str) -> None:
        """F7/NF2/NF3: Track an SL order ID that failed cancel/verify so it can be retried with bounded attempts/TTL."""
        if not order_id:
            return
        if not hasattr(self, "_pending_cancel_sl_ids"):
            self._pending_cancel_sl_ids = {}
        if not hasattr(self, "_pending_cancel_meta"):
            self._pending_cancel_meta = {}
        oid_s = str(order_id)
        bucket = self._pending_cancel_sl_ids.setdefault(sym, [])
        if oid_s not in bucket:
            bucket.append(oid_s)
            self._pending_cancel_meta[(sym, oid_s)] = {"attempts": 0, "first_ts": time.time()}

    def retry_pending_sl_cancels(self, sym: Optional[str] = None, max_attempts: int = 10, ttl_sec: float = 3600.0) -> int:
        """F7/NF2: Retry cancelling pending SL orders with OrderNotFound handling, max_attempts, and TTL."""
        pending = getattr(self, "_pending_cancel_sl_ids", None)
        if not pending:
            return 0
        if not hasattr(self, "_pending_cancel_meta"):
            self._pending_cancel_meta = {}
        meta_map = self._pending_cancel_meta
        now_ts = time.time()
        syms = [sym] if sym else list(pending.keys())
        cleaned = 0
        for s in syms:
            ids = list(pending.get(s, []))
            if not ids:
                continue
            remaining = []
            for oid in ids:
                meta = meta_map.setdefault((s, oid), {"attempts": 0, "first_ts": now_ts})
                if (now_ts - float(meta.get("first_ts", now_ts))) >= ttl_sec:
                    logging.warning(f"⚠️ Dropping stale pending cancel SL {oid} for {s} after TTL ({ttl_sec:.0f}s)")
                    meta_map.pop((s, oid), None)
                    cleaned += 1
                    continue
                try:
                    self.ex.x.cancel_order(oid, s)
                    meta_map.pop((s, oid), None)
                    cleaned += 1
                    logging.info(f"🧹 Cleaned up previously uncancelled SL order {oid} for {s}")
                except Exception as e:
                    if self._is_order_already_gone_error(e):
                        meta_map.pop((s, oid), None)
                        cleaned += 1
                        logging.info(f"🧹 Stale SL order {oid} for {s} already gone: {e}")
                    else:
                        meta["attempts"] = int(meta.get("attempts", 0)) + 1
                        if meta["attempts"] >= max_attempts:
                            logging.warning(
                                f"⚠️ Dropping pending cancel SL {oid} for {s} after {meta['attempts']} failed attempts: {e}"
                            )
                            meta_map.pop((s, oid), None)
                            cleaned += 1
                        else:
                            logging.warning(f"⚠️ Retry cancel failed for SL {oid} ({s}) [attempt {meta['attempts']}/{max_attempts}]: {e}")
                            remaining.append(oid)
            if remaining:
                pending[s] = remaining
            else:
                pending.pop(s, None)
        return cleaned

    def _cancel_native_sl(self, op: OpenPos, reason: str = "close") -> bool:
        """F3/F4/F7/NF2: Cancel tracked native_sl_id on close, clear op.native_sl_id, and enqueue retry on error."""
        oid = getattr(op, "native_sl_id", "") or ""
        op.native_sl_id = ""
        if not oid:
            return True
        try:
            self.ex.x.cancel_order(oid, op.symbol)
            logging.info(f"🧹 Cancelled native SL {oid} for {op.symbol} ({reason})")
            return True
        except Exception as e:
            if self._is_order_already_gone_error(e):
                logging.debug(f"Native SL {oid} for {op.symbol} already closed/cancelled ({reason}): {e}")
                return True
            logging.warning(f"⚠️ Failed to cancel native SL {oid} for {op.symbol} ({reason}): {e} - queued for retry")
            self._enqueue_pending_cancel(op.symbol, oid)
            return False

    def _adopt_algo_native_sl(
        self,
        sym: str,
        side: str,
        size: float,
        entry: float,
        bot_sl: float,
        last_price: float = 0.0,
    ) -> Tuple[str, float]:
        """F2: Safe place-new-then-cancel-old adoption SL management for ALGO mode.
        - Distinguishes SL orders from TP orders (never mistakes TP for SL).
        - Reuses an existing tagged SL if price/size/side already match (no duplicate stops).
        - Respects NATIVE_SL_SYNC_ENABLED; places catastrophic buffered SL (mark trigger) with emergency fallback.
        - Never cancels old SL orders until new SL is verified open; queues failed cancels (F7).
        """
        if not hasattr(self, "_native_sl_sync_meta"):
            self._native_sl_sync_meta = {}
        ref_price = float(last_price) if last_price and last_price > 0 else float(entry)
        existing_sls: List[Dict[str, Any]] = []
        existing_sl_price: Optional[float] = None
        try:
            open_orders = self.ex.x.fetch_open_orders(sym) or []
            for order in open_orders:
                if self._classify_reduce_only_order(order, side, ref_price) == "sl":
                    existing_sls.append(order)
                    px = float(order.get("stopPrice") or order.get("triggerPrice") or order.get("price") or 0.0)
                    if px > 0:
                        if existing_sl_price is None:
                            existing_sl_price = px
                        elif side == "buy" and px > existing_sl_price:
                            existing_sl_price = px
                        elif side == "sell" and px < existing_sl_price:
                            existing_sl_price = px
        except Exception as e:
            logging.warning(f"⚠️ ADOPT: Could not read existing orders for {sym}: {e}")

        effective_bot_sl = float(bot_sl)
        if existing_sl_price is not None and existing_sl_price > 0:
            if (side == "buy" and existing_sl_price > effective_bot_sl and existing_sl_price < ref_price) or (
                side == "sell" and existing_sl_price < effective_bot_sl and existing_sl_price > ref_price
            ):
                effective_bot_sl = existing_sl_price
                logging.info(f"🔄 ADOPT: Preserving better existing SL {existing_sl_price:.4f} (config: {bot_sl:.4f})")

        if not NATIVE_SL_SYNC_ENABLED:
            if existing_sls:
                kept_id = str(existing_sls[0].get("id", ""))
                logging.info(f"🛡️ ADOPT {sym}: NATIVE_SL_SYNC_ENABLED=False - keeping existing SL {kept_id}")
                return kept_id, effective_bot_sl
            em_sl = self._compute_emergency_sl(entry, side, effective_bot_sl)
            if EMERGENCY_SL_MULTIPLIER > 0 and self._is_valid_stop_side(side, em_sl, ref_price):
                try:
                    ok, em_id = self._place_sl_order(sym, side, size, em_sl)
                    if ok and em_id:
                        return em_id, effective_bot_sl
                    if em_id:
                        self._enqueue_pending_cancel(sym, em_id)
                except Exception as e:
                    logging.warning(f"⚠️ ADOPT {sym}: Emergency SL fallback failed: {e}")
            return "", effective_bot_sl

        target_native_sl = self._compute_buffered_native_sl(entry, side, effective_bot_sl)

        for o in existing_sls:
            cid = str(o.get("clientOrderId") or (o.get("info") or {}).get("cliOrdId") or "")
            oid = str(o.get("id", ""))
            px = float(o.get("stopPrice") or o.get("triggerPrice") or o.get("price") or 0.0)
            amt = float(o.get("amount") or o.get("remaining") or 0.0)
            if (
                oid
                and cid.startswith(NATIVE_SL_CLIENT_ORDER_PREFIX)
                and self._is_valid_stop_side(side, px, ref_price)
                and target_native_sl > 0
                and abs(px - target_native_sl) / target_native_sl <= max(NATIVE_SL_SYNC_MIN_DELTA_PCT, 0.0005)
                and amt > 0
                and abs(amt - size) / max(size, 1e-9) <= 0.01
            ):
                logging.info(f"♻️ ADOPT {sym}: Reusing existing tagged native SL {oid} @{px:.4f}")
                self._native_sl_sync_meta[sym] = (time.time(), px)
                for extra in existing_sls:
                    ex_id = str(extra.get("id", ""))
                    if ex_id and ex_id != oid:
                        try:
                            self.ex.x.cancel_order(ex_id, sym)
                        except Exception as ce:
                            logging.warning(f"⚠️ ADOPT {sym}: Failed to cancel duplicate SL {ex_id}: {ce}")
                            self._enqueue_pending_cancel(sym, ex_id)
                return oid, effective_bot_sl

        new_sl_id = ""
        placed_price = 0.0
        if self._is_valid_stop_side(side, target_native_sl, ref_price):
            try:
                ok, cid_id = self._place_sl_order(sym, side, size, target_native_sl, cid=self._make_native_sl_cid(sym))
                if ok and cid_id:
                    new_sl_id = cid_id
                    placed_price = target_native_sl
                elif cid_id:
                    self._enqueue_pending_cancel(sym, cid_id)
            except Exception as e:
                logging.error(f"❌ ADOPT {sym}: Buffered native SL placement failed: {e}")
        else:
            logging.warning(f"⚠️ ADOPT {sym}: Buffered SL {target_native_sl:.4f} on wrong side of market ({ref_price:.4f})")

        if not new_sl_id and not existing_sls:
            em_sl = self._compute_emergency_sl(entry, side, effective_bot_sl)
            if EMERGENCY_SL_MULTIPLIER > 0 and self._is_valid_stop_side(side, em_sl, ref_price):
                try:
                    ok, em_id = self._place_sl_order(sym, side, size, em_sl, cid=self._make_native_sl_cid(sym))
                    if ok and em_id:
                        new_sl_id = em_id
                        placed_price = em_sl
                        logging.warning(f"🛡️ ADOPT FALLBACK {sym}: Placed emergency SL @{em_sl:.4f} (ID: {em_id})")
                    elif em_id:
                        self._enqueue_pending_cancel(sym, em_id)
                except Exception as e:
                    logging.error(f"❌ ADOPT FALLBACK {sym}: Emergency SL failed: {e}")

        if new_sl_id:
            self._native_sl_sync_meta[sym] = (time.time(), placed_price)
            for old in existing_sls:
                old_id = str(old.get("id", ""))
                if old_id and old_id != new_sl_id:
                    try:
                        self.ex.x.cancel_order(old_id, sym)
                        logging.info(f"🔄 ADOPT {sym}: Cancelled superseded SL {old_id} after placing {new_sl_id}")
                    except Exception as ce:
                        logging.warning(f"⚠️ ADOPT {sym}: Failed to cancel old SL {old_id}: {ce} - queued for retry")
                        self._enqueue_pending_cancel(sym, old_id)
            return new_sl_id, effective_bot_sl

        if existing_sls:
            kept_id = str(existing_sls[0].get("id", ""))
            logging.warning(f"⚠️ ADOPT {sym}: New SL failed; existing SL {kept_id} preserved (position stays protected)")
            return kept_id, effective_bot_sl
        return "", effective_bot_sl

    def _place_initial_algo_sl(
        self,
        sym: str,
        side: str,
        size: float,
        fill_price: float,
        bot_sl: float,
        last_price: float = 0.0,
    ) -> str:
        """Place exchange reduceOnly stop on entry in ALGO mode.
        When NATIVE_SL_SYNC_ENABLED=True: places catastrophic buffered SL (mark trigger) with emergency fallback.
        When False (default): preserves legacy emergency_sl-only behavior.
        """
        if not hasattr(self, "_native_sl_sync_meta"):
            self._native_sl_sync_meta = {}
        ref_price = float(last_price) if last_price and last_price > 0 else float(fill_price)
        em_sl = self._compute_emergency_sl(fill_price, side, bot_sl)

        if NATIVE_SL_SYNC_ENABLED and bot_sl > 0:
            native_sl = self._compute_buffered_native_sl(fill_price, side, bot_sl)
            if self._is_valid_stop_side(side, native_sl, ref_price):
                try:
                    sl_placed, sl_id = self._place_sl_order(
                        sym, side, size, native_sl, cid=self._make_native_sl_cid(sym)
                    )
                    if sl_placed and sl_id:
                        self._native_sl_sync_meta[sym] = (time.time(), float(native_sl))
                        logging.info(
                            f"🛡️ NATIVE SL placed on entry {sym}: {native_sl:.4f} "
                            f"(bot_sl={bot_sl:.4f}, trigger={NATIVE_SL_TRIGGER}, ID: {sl_id})"
                        )
                        db_log("native_sl_sync", sym, side, size, ref_price, 0.0, native_sl, 0.0, {
                            "reason": "entry", "bot_sl": bot_sl, "native_sl": native_sl,
                            "trigger": NATIVE_SL_TRIGGER, "order_id": sl_id, "fallback": False,
                        })
                        return sl_id
                    if sl_id:
                        self._enqueue_pending_cancel(sym, sl_id)
                    logging.warning(f"⚠️ NATIVE SL entry placement/verify failed for {sym} @{native_sl:.4f} - falling back to emergency SL @{em_sl:.4f}")
                except Exception as e:
                    logging.warning(f"⚠️ NATIVE SL entry error for {sym}: {e} - falling back to emergency SL @{em_sl:.4f}")

        if EMERGENCY_SL_MULTIPLIER > 0 and self._is_valid_stop_side(side, em_sl, ref_price):
            try:
                em_placed, em_id = self._place_sl_order(sym, side, size, em_sl)
                if em_placed and em_id:
                    self._native_sl_sync_meta[sym] = (time.time(), float(em_sl))
                    logging.info(f"🛡️ EMERGENCY SL placed on exchange {sym}: {em_sl:.4f} ({EMERGENCY_SL_MULTIPLIER}x distance) | ID: {em_id}")
                    db_log("emergency_sl", sym, side, size, fill_price, 0.0, em_sl, 0.0, {
                        "multiplier": EMERGENCY_SL_MULTIPLIER, "bot_sl": bot_sl, "order_id": em_id,
                    })
                    return em_id
                if em_id:
                    self._enqueue_pending_cancel(sym, em_id)
            except Exception as e:
                logging.warning(f"⚠️ Emergency SL placement failed for {sym}: {e}")
        return ""

    def sync_native_sl(
        self,
        op: OpenPos,
        target_sl: float,
        last_price: Optional[float] = None,
        reason: str = "update",
        force: bool = False,
    ) -> bool:
        """Safely synchronize catastrophic Kraken reduceOnly SL with bot SL (QRM-7 hardened)."""
        if not NATIVE_SL_SYNC_ENABLED:
            return False
        if target_sl is None or float(target_sl) <= 0 or op.size <= 0:
            return False
        bot_sl = float(target_sl)
        native_target_sl = self._compute_buffered_native_sl(op.entry, op.side, bot_sl)
        if not hasattr(self, "_native_sl_sync_meta"):
            self._native_sl_sync_meta = {}

        self.retry_pending_sl_cancels(op.symbol)

        ref_price = float(last_price) if (last_price is not None and float(last_price) > 0) else 0.0
        if ref_price <= 0:
            try:
                ref_price = float(self.ex.fetch_last_price(op.symbol) or 0.0)
            except Exception:
                ref_price = 0.0

        if ref_price > 0 and not self._is_valid_stop_side(op.side, native_target_sl, ref_price):
            logging.warning(
                f"⚠️ NATIVE SL SYNC REJECTED ({reason}) {op.symbol}: "
                f"native_sl={native_target_sl:.4f} (bot_sl={bot_sl:.4f}) on wrong side of market "
                f"(side={op.side}, price={ref_price:.4f}) - keeping existing stop"
            )
            return False

        now_ts = time.time()
        old_sl_id = op.native_sl_id or ""
        last_sync_ts, last_synced_sl = self._native_sl_sync_meta.get(op.symbol, (0.0, 0.0))
        if old_sl_id and not force:
            if NATIVE_SL_SYNC_MIN_INTERVAL_S > 0 and (now_ts - last_sync_ts) < NATIVE_SL_SYNC_MIN_INTERVAL_S:
                logging.debug(
                    f"⏳ NATIVE SL SYNC rate-limited {op.symbol} ({now_ts - last_sync_ts:.1f}s < {NATIVE_SL_SYNC_MIN_INTERVAL_S}s)"
                )
                return False
            if last_synced_sl > 0 and NATIVE_SL_SYNC_MIN_DELTA_PCT > 0:
                rel_delta = abs(native_target_sl - last_synced_sl) / last_synced_sl
                if rel_delta < NATIVE_SL_SYNC_MIN_DELTA_PCT:
                    logging.debug(
                        f"⏳ NATIVE SL SYNC delta too small {op.symbol} ({rel_delta*100:.4f}% < {NATIVE_SL_SYNC_MIN_DELTA_PCT*100:.4f}%)"
                    )
                    return False

        try:
            sl_placed, new_sl_id = self._place_sl_order(
                op.symbol, op.side, op.size, native_target_sl, cid=self._make_native_sl_cid(op.symbol)
            )
        except Exception as e:
            logging.error(f"❌ NATIVE SL SYNC ({reason}) {op.symbol}: failed to place stop @{native_target_sl:.4f}: {e}")
            sl_placed, new_sl_id = False, ""

        verified = bool(sl_placed and new_sl_id)  # verified once inside try_native_brackets
        if verified:
            op.native_sl_id = new_sl_id
            self._native_sl_sync_meta[op.symbol] = (now_ts, native_target_sl)
            if old_sl_id and old_sl_id != new_sl_id:
                try:
                    self.ex.x.cancel_order(old_sl_id, op.symbol)
                    logging.debug(f"Cancelled superseded SL order {old_sl_id} for {op.symbol}")
                except Exception as cancel_err:
                    logging.warning(
                        f"⚠️ Failed to cancel old SL {old_sl_id} for {op.symbol} after placing {new_sl_id}: "
                        f"{cancel_err} - queued for retry"
                    )
                    self._enqueue_pending_cancel(op.symbol, old_sl_id)
            logging.info(
                f"✅ NATIVE SL SYNC ({reason}) {op.symbol}: stop @{native_target_sl:.4f} "
                f"(bot_sl={bot_sl:.4f}, size={op.size}, trigger={NATIVE_SL_TRIGGER}, ID: {new_sl_id})"
            )
            db_log("native_sl_sync", op.symbol, op.side, op.size, ref_price, op.tp, native_target_sl, 0.0, {
                "reason": reason, "bot_sl": bot_sl, "native_sl": native_target_sl,
                "trigger": NATIVE_SL_TRIGGER, "old_sl_id": old_sl_id, "new_sl_id": new_sl_id, "fallback": False,
            })
            return True

        if new_sl_id:
            logging.warning(
                f"⚠️ NATIVE SL SYNC ({reason}) {op.symbol}: unverified SL {new_sl_id} queued for cancel/recheck"
            )
            self._enqueue_pending_cancel(op.symbol, new_sl_id)

        if old_sl_id:
            logging.warning(
                f"⚠️ NATIVE SL SYNC ({reason}) {op.symbol}: new stop @{native_target_sl:.4f} not verified open; "
                f"existing stop {old_sl_id} preserved"
            )
            return False

        em_sl = self._compute_emergency_sl(op.entry, op.side, bot_sl)
        if EMERGENCY_SL_MULTIPLIER > 0 and self._is_valid_stop_side(op.side, em_sl, ref_price):
            try:
                em_placed, em_id = self._place_sl_order(
                    op.symbol, op.side, op.size, em_sl, cid=self._make_native_sl_cid(op.symbol)
                )
                if em_placed and em_id:
                    op.native_sl_id = em_id
                    self._native_sl_sync_meta[op.symbol] = (now_ts, em_sl)
                    logging.warning(
                        f"🛡️ NATIVE SL FALLBACK ({reason}) {op.symbol}: placed emergency SL @{em_sl:.4f} (ID: {em_id})"
                    )
                    db_log("native_sl_fallback", op.symbol, op.side, op.size, ref_price, op.tp, em_sl, 0.0, {
                        "reason": reason, "bot_sl": bot_sl, "emergency_sl": em_sl, "order_id": em_id,
                    })
                elif em_id:
                    self._enqueue_pending_cancel(op.symbol, em_id)
            except Exception as em_err:
                logging.error(f"❌ NATIVE SL FALLBACK failed for {op.symbol}: {em_err}")
        return False

    def fetch_recent_trade_costs(
        self,
        sym: str,
        since_ts: float,
        expected_notional: float = 0.0,
        sides: int = 2,
    ) -> Dict[str, Any]:
        """Safely fetch actual Kraken Futures fees & funding for recent fills; never raises."""
        fee_total = 0.0
        funding_total = 0.0
        fills_count = 0
        try:
            since_ms = max(0, int((float(since_ts) - 5.0) * 1000))
            trades = self.ex.x.fetch_my_trades(sym, since=since_ms, limit=30)
            for t in trades or []:
                t_ts = t.get("timestamp")
                if t_ts is not None and int(t_ts) < since_ms:
                    continue
                fills_count += 1
                fee_obj = t.get("fee") or {}
                if isinstance(fee_obj, dict) and fee_obj.get("cost") is not None:
                    fee_total += abs(float(fee_obj["cost"]))
                info = t.get("info") or {}
                if isinstance(info, dict):
                    rf = info.get("realized_funding") or info.get("funding") or 0.0
                    try:
                        funding_total += float(rf)
                    except (TypeError, ValueError):
                        pass
            if fills_count > 0:
                return {
                    "fee": round(fee_total, 6),
                    "funding": round(funding_total, 6),
                    "fills_count": fills_count,
                    "fee_source": "exchange",
                }
        except Exception as e:
            logging.debug(f"fetch_recent_trade_costs({sym}) fallback: {e}")

        est_fee = abs(float(expected_notional)) * TAKER_FEE_FALLBACK_RATE * max(1, int(sides))
        return {
            "fee": round(est_fee, 6),
            "funding": 0.0,
            "fills_count": 0,
            "fee_source": "estimated",
        }

    def fetch_ohlcv_1h(self, sym: str, limit: int = 80) -> List[Dict[str, float]]:
        """Fetch 1h OHLCV candles with per-hour caching so 15s loop iterations do not spam Kraken."""
        if not hasattr(self, "_ohlcv_1h_cache"):
            self._ohlcv_1h_cache = {}
        hour_bucket = int(time.time() // 3600)
        cached = self._ohlcv_1h_cache.get(sym)
        if cached is not None and cached[0] == hour_bucket and len(cached[1]) >= min(limit, 55):
            return list(cached[1])
        try:
            bars = self.ex.x.fetch_ohlcv(sym, timeframe="1h", limit=limit)
            parsed = [
                {"time": b[0], "open": b[1], "high": b[2], "low": b[3], "close": b[4], "vol": b[5], "volume": b[5]}
                for b in (bars or [])
            ]
            if parsed:
                self._ohlcv_1h_cache[sym] = (hour_bucket, parsed)
            return parsed
        except Exception as e:
            logging.debug(f"fetch_ohlcv_1h({sym}) failed: {e}")
            return list(cached[1]) if cached else []

    def get_btc_d1_regime(self, now_ts: Optional[float] = None) -> Optional[str]:
        """Fetch BTC 1d candles and evaluate D1 SMA regime.
        Cache: 900s for a valid regime, 60s for None (F2), invalidated on UTC day change (F3).
        After a fetch exception: 60s cooldown; at most 1 D1 fetch per main-loop iteration (F1).
        """
        if not hasattr(self, "_btc_d1_regime_cache"):
            self._btc_d1_regime_cache = None  # Tuple[float, Optional[str]]
        now = time.time() if now_ts is None else float(now_ts)
        day = int(now // 86400)
        cached = self._btc_d1_regime_cache
        if cached is not None:
            ttl = 900.0 if cached[1] is not None else 60.0
            if int(cached[0] // 86400) == day and 0.0 <= (now - cached[0]) < ttl:
                return cached[1]
        err_ts = getattr(self, "_btc_d1_fetch_error_ts", None)
        if err_ts is not None and 0.0 <= (now - err_ts) < 60.0:
            return None
        it = getattr(self, "iteration_count", None)
        if it is not None and getattr(self, "_btc_d1_fetch_iter", None) == it:
            return None
        self._btc_d1_fetch_iter = it
        limit = max(int(DONCHIAN_BTC_D1_SMA_PERIOD) + 10, 65)
        try:
            bars = self.ex.x.fetch_ohlcv(DONCHIAN_BTC_SYMBOL, timeframe="1d", limit=limit)
            parsed = [
                {"time": b[0], "open": b[1], "high": b[2], "low": b[3], "close": b[4], "vol": b[5], "volume": b[5]}
                for b in (bars or [])
            ]
            regime = evaluate_btc_d1_regime(
                parsed, period=DONCHIAN_BTC_D1_SMA_PERIOD, now_ms=int(now * 1000)
            )
            self._btc_d1_regime_cache = (now, regime)
            self._btc_d1_fetch_error_ts = None
            return regime
        except Exception as e:
            self._btc_d1_fetch_error_ts = now
            logging.debug(f"get_btc_d1_regime({DONCHIAN_BTC_SYMBOL}) failed: {e} (cooldown 60s)")
            return None

    def maybe_refresh_adaptive_capital(self, force: bool = False) -> Optional[float]:
        """Periodically refresh CapitalAllocator.total_capital from live account equity."""
        if not (self.adaptive and ADAPTIVE_MODULE_AVAILABLE):
            return None
        now = time.time()
        last = getattr(self, "_last_capital_refresh_ts", 0.0)
        if not force and (now - last) < CAPITAL_REFRESH_INTERVAL_SEC:
            return None
        self._last_capital_refresh_ts = now
        try:
            equity, _ = self.ex.fetch_balance_usd()
            if equity and equity >= max(50.0, MIN_EQUITY_TO_TRADE * 0.5):
                prev = float(self.adaptive.capital_allocator.total_capital or 0.0)
                self.adaptive.capital_allocator.update_capital(float(equity))
                if prev > 0 and abs(equity - prev) / prev >= 0.01:
                    logging.info(f"💰 Adaptive capital refreshed: {prev:.2f} USD -> {equity:.2f} USD")
                return float(equity)
        except Exception as e:
            logging.debug(f"maybe_refresh_adaptive_capital failed: {e}")
        return None

    def check_symbol_daily_limit(self, sym: str) -> bool:
        """
        v3.1: Sprawdza czy nie przekroczono dziennego limitu transakcji dla symbolu.
        
        Limity oparte na backtestach:
        - STRONG (ETH, ADA): 4/day
        - MEDIUM (XRP, SOL): 3/day
        - STRICT (DOGE, UNI): 2/day
        """
        # Pobierz limit dla symbolu
        daily_limit = _symbol_daily_limit.get(sym, DEFAULT_DAILY_LIMIT)
        
        # Pobierz statystyki symbolu (zakładamy że klasa ma symbol_stats)
        stats = self.symbol_stats.get(sym)
        if stats is None:
            return True  # Brak danych = pozwól
        
        # Sprawdź liczbę transakcji dzisiaj
        stats.reset_if_new_day()
        trades_today = stats.trades
        
        if trades_today >= daily_limit:
            if self._should_log_filter_event("daily_limit_info", sym):
                logging.info(f"📊 v3.1 DAILY LIMIT: {sym} reached {trades_today}/{daily_limit} trades today - blocking")
            return False
        
        return True
    
    def check_symbol_volume_requirement(self, sym: str) -> bool:
        """
        v3.1: Sprawdza czy volume jest wystarczający dla symbolu.
        
        Wyższe wymagania dla STRICT symboli (DOGE=2.0x, LINK=1.8x)
        Niższe dla STRONG symboli (ETH=1.2x)
        """
        try:
            # Pobierz wymagany ratio
            required_ratio = _symbol_volume_ratio.get(sym, DEFAULT_VOLUME_RATIO)
            
            # Pobierz ticker z giełdy
            ticker = self.ex.x.fetch_ticker(sym)
            
            if not ticker:
                return True  # Brak danych = pozwól
            
            # Porównaj z 24h volume
            current_volume = ticker.get('quoteVolume', 0)
            
            # Dla prostoty - sprawdź czy volume > minimum threshold
            # Bazowe minimalne volume per symbol (USD)
            min_volume_usd = {
                'BTC': 5_000_000,
                'ETH': 3_000_000,
                'SOL': 1_000_000,
                'ADA': 500_000,
                'XRP': 500_000,
                'DOGE': 500_000,
                'AVAX': 300_000,
                'LINK': 300_000,
                'UNI': 200_000,
                'DOT': 200_000,
                'ATOM': 200_000,
                'LTC': 200_000,
                'MATIC': 200_000,
            }
            
            # Wyciągnij bazowy symbol
            base = sym.split('/')[0]
            min_vol = min_volume_usd.get(base, 100_000) * required_ratio
            
            if current_volume < min_vol:
                logging.debug(f"📉 v3.1 VOLUME FILTER: {sym} volume ${current_volume:,.0f} < required ${min_vol:,.0f} (ratio {required_ratio:.1f}x)")
                return False
            
            return True
            
        except Exception as e:
            logging.debug(f"Volume check failed for {sym}: {e}")
            return True  # Na wypadek błędu - pozwól

    # ========== END v3.1: ADVANCED FILTERS ==========


    def compute_signal_quality(self, sym: str, side: str, last: float, atr_val: float) -> float:
        """
        v2.1: Enhanced signal quality scoring with multi-confirmation bonus
        Returns 0.0 if trend not aligned (hard filter)
        """
        try:
            score = 0.4  # Base score (lowered from 0.5 to make threshold meaningful)
            
            # Check volatility (ATR as % of price)
            if last > 0 and atr_val > 0:
                atr_pct = (atr_val / last) * 100
                if 1.0 <= atr_pct <= 2.5:  # Sweet spot: enough movement, not chaos
                    score += 0.15  # Increased bonus for ideal volatility
                elif atr_pct > 2.5:  # Too volatile
                    score -= 0.1  # Penalty
                elif atr_pct < 0.5:  # Too quiet
                    score -= 0.1  # Penalty
            
            # v2.1: TREND FILTER + STRENGTH SCORING
            ohlc = self.fetch_ohlcv(sym, 60)
            if len(ohlc) >= 50:
                closes = [c["close"] for c in ohlc]
                highs = [c["high"] for c in ohlc]
                lows = [c["low"] for c in ohlc]
                
                r = rsi(closes, 14)
                rsi_val = r[-1]
                
                e20 = ema(closes, 20)
                e50 = ema(closes, 50)
                
                # HARD FILTER: Block trades against momentum
                if side == "buy" and rsi_val < 40:  # Don't buy in downtrend
                    logging.info(f"🚫 TREND FILTER: {sym} BUY blocked (RSI={rsi_val:.1f} < 40)")
                    return 0.0  # REJECT
                if side == "sell" and rsi_val > 60:  # Don't sell in uptrend
                    logging.info(f"🚫 TREND FILTER: {sym} SELL blocked (RSI={rsi_val:.1f} > 60)")
                    return 0.0  # REJECT
                
                # v2.1: BONUS for trend strength (EMA separation)
                ema_separation = abs(e20[-1] - e50[-1]) / e50[-1]
                if ema_separation > 0.02:  # Strong trend (>2% separation)
                    score += 0.2
                elif ema_separation > 0.01:  # Moderate trend (>1% separation)
                    score += 0.1
                
                # v2.1: BONUS for momentum alignment
                if side == "buy" and 50 <= rsi_val <= 65:  # Healthy buy zone (not overbought)
                    score += 0.15
                elif side == "sell" and 35 <= rsi_val <= 50:  # Healthy sell zone (not oversold)
                    score += 0.15
                elif (side == "buy" and rsi_val > 70) or (side == "sell" and rsi_val < 30):
                    score -= 0.2  # Penalty for extremes (likely reversal)
                
                # v2.1: BONUS for candle strength
                last_candle = ohlc[-1]
                candle_range = last_candle["high"] - last_candle["low"]
                if candle_range > 0:
                    close_position = (last_candle["close"] - last_candle["low"]) / candle_range
                    
                    if side == "buy" and close_position > 0.7:  # Strong bullish candle
                        score += 0.1
                    elif side == "sell" and close_position < 0.3:  # Strong bearish candle
                        score += 0.1
                
                # v2.3: PENALTY for pivot rejection zones (uses configurable threshold)
                SIGNAL_PIVOT_DISTANCE_PCT = getenv_num("SIGNAL_PIVOT_DISTANCE_PCT", 0.005)
                recent_highs = highs[-20:]
                recent_lows = lows[-20:]
                swing_high = max(recent_highs)
                swing_low = min(recent_lows)

                distance_to_high = abs(last - swing_high) / last
                distance_to_low = abs(last - swing_low) / last

                # Apply smaller penalty if near pivots (was hard-coded 0.003, now uses half of threshold)
                if distance_to_high < (SIGNAL_PIVOT_DISTANCE_PCT / 2) or distance_to_low < (SIGNAL_PIVOT_DISTANCE_PCT / 2):
                    score -= 0.10  # Reduced penalty (was -0.15, now -0.10 to allow more trades)
                
            else:
                # v2.1: If no OHLCV data → reject (don't trade blind!)
                logging.warning(f"⚠️ NO OHLCV DATA for {sym} - REJECTING (blind trading unsafe)")
                return 0.0  # REJECT if no data
            
            # Check spread (tighter spread = better quality)
            try:
                ticker = None
                max_retries = 2
                for attempt in range(max_retries):
                    try:
                        ticker = self.ex.x.fetch_ticker(sym)
                        break
                    except ccxt.RequestTimeout:
                        if attempt < max_retries - 1:
                            time.sleep(0.3)
                            continue
                        else:
                            ticker = None
                
                if ticker and ticker.get('bid') and ticker.get('ask'):
                    bid, ask = ticker['bid'], ticker['ask']
                    mid = (bid + ask) / 2
                    if mid > 0:
                        spread_pct = (ask - bid) / mid
                        if spread_pct < 0.002:  # Very tight spread (<0.2%)
                            score += 0.1
                        elif spread_pct < 0.005:  # Tight spread (<0.5%)
                            score += 0.05
            except Exception:
                pass
            
            return max(0.0, min(1.0, score))  # Clamp to [0, 1]
        except Exception as e:
            logging.debug(f"Signal quality calc failed for {sym}: {e}")
            return 0.3  # Fallback to low quality (was 0.5, now more conservative)
    
    def compute_size(self, sym: str, last: float, sl: float, equity: float, signal_quality: float = 0.5) -> float:
        """V1.6.4: Dynamic sizing based on signal quality"""
        r = self.ex.rules.get(sym, MarketRule())
        risk_usd = equity * RISK_PER_TRADE_PCT
        stop_dist = abs(last - sl)
        if stop_dist <= 0:
            stop_dist = max(0.001, last * 0.001)
        
        # V1.6.4: Dynamic PER_TRADE_MAX based on signal quality
        # Quality 0.8-1.0: use full $75
        # Quality 0.5-0.8: scale linearly $40-75
        # Quality 0.0-0.5: use minimum $30
        if signal_quality >= 0.8:
            dynamic_max = PER_TRADE_MAX_USD  # Full size for strong signals
        elif signal_quality >= 0.5:
            # Linear interpolation: 0.5->$40, 0.8->$75
            dynamic_max = 40 + (signal_quality - 0.5) * ((PER_TRADE_MAX_USD - 40) / 0.3)
        else:
            dynamic_max = max(30, PER_TRADE_MAX_USD * 0.4)  # Minimum $30 for weak signals
        
        # === v3.1: Adaptive multiplier based on win rate ===
        adaptive_mult = self.get_position_size_multiplier(sym)
        dynamic_max *= adaptive_mult
        
        if adaptive_mult != 1.0:
            logging.debug(f"📐 v3.1 ADAPTIVE SIZE: {sym} multiplier={adaptive_mult:.1f}x (dynamic_max=${dynamic_max:.0f})")
        
        # Calculate sizes from different constraints
        size_risk = risk_usd / max(1e-9, stop_dist * r.contractSize)
        size_notional_cap = dynamic_max / max(1e-9, last * r.contractSize)
        size_leverage_cap = (equity * MAX_NOTIONAL_PCT * DEFAULT_LEVERAGE) / max(1e-9, last * r.contractSize)
        
        size = min(size_risk, size_notional_cap, size_leverage_cap)
        step = max(r.step, r.precisionAmt)
        size = round_step(max(size, r.minAmt or step), step, r.forceInt)
        
        # v1.9.4: Ensure minimum size for TP1 partial (50% must be >= minAmt)
        # For symbols with minAmt=1.0 (LTC/SOL/DOT/LINK), size=1 is too small for 50% partial
        # Increase to 2 to allow TP1 execution
        if USE_LAYERED_TP and r.minAmt and r.minAmt >= 1.0:
            min_for_tp1 = r.minAmt * 2  # 50% of 2 = 1.0, meets minAmt
            if size < min_for_tp1 and size >= r.minAmt:
                # Only increase if we can afford it
                new_notional = min_for_tp1 * last * r.contractSize
                if new_notional <= dynamic_max * 1.5:  # Allow 50% over budget for TP1 functionality
                    size = min_for_tp1
                    logging.info(f"📊 SIZE INCREASED {sym}: {r.minAmt} -> {size} (enable TP1 partial 50%)")
        
        # Sanity check: reject absurd sizes
        notional_check = size * last * r.contractSize
        if notional_check > PER_TRADE_MAX_USD * 10:  # 10x safety margin
            logging.error(f"❌ SIZING SANITY CHECK FAILED {sym}: size={size:.8f} would create ${notional_check:.2f} notional (max=${PER_TRADE_MAX_USD})")
            size = round_step(PER_TRADE_MAX_USD / max(1e-9, last * r.contractSize), step, r.forceInt)
        
        return max(size, step)

    def _already_open_on(self, sym: str) -> bool:
        return any(op.symbol == sym for op in self.open.values())
    
    def check_connection_health(self) -> bool:
        """v2.1: Check if API connection is healthy, enter degraded mode if needed"""
        # If last successful API call was >5 minutes ago, we have a problem
        time_since_success = time.time() - self.last_successful_api_call
        
        if time_since_success > 300:  # 5 minutes without successful API call
            if not self.degraded_mode:
                logging.error(f"🔴 CONNECTION DEGRADED: No successful API calls for {time_since_success:.0f}s - entering degraded mode")
                self.degraded_mode = True
                db_log("connection_degraded", extra={"time_since_success": time_since_success, "failures": self.consecutive_api_failures})
            return False
        
        # If we have >10 consecutive failures, something is wrong
        if self.consecutive_api_failures > 10:
            if not self.degraded_mode:
                logging.warning(f"⚠️ HIGH API FAILURE RATE: {self.consecutive_api_failures} consecutive failures - entering degraded mode")
                self.degraded_mode = True
                db_log("high_failure_rate", extra={"failures": self.consecutive_api_failures})
            return False
        
        # Connection seems healthy
        if self.degraded_mode and time_since_success < 60 and self.consecutive_api_failures < 3:
            logging.info("✅ CONNECTION RECOVERED: Exiting degraded mode")
            self.degraded_mode = False
            db_log("connection_recovered", extra={"time_since_success": time_since_success})
        
        return True
    
    def adopt_exchange_position(self, sym: str, side: str, size: float, entry: float) -> None:
        """
        v3.5: Adopt orphan position from exchange with MAX_OPEN_POSITIONS enforcement
        Ensures we never exceed position limit by force-closing over-limit orphans
        """
        # ─────────────────────────────────────────────────────────────────
        # v3.5 FIX: TWARDY LIMIT - sprawdź PRZED adopcją
        # ─────────────────────────────────────────────────────────────────
        current_count = len(self.open)
        if current_count >= MAX_OPEN_POSITIONS:
            logging.critical(
                f"🚨 ORPHAN REJECTED: {sym} side={side} size={size} - "
                f"MAX_OPEN_POSITIONS ({MAX_OPEN_POSITIONS}) reached! "
                f"Current positions: {list(self.open.keys())}"
            )
            logging.warning(f"   → Closing orphan {sym} on exchange to maintain risk limits")
            
            try:
                opp = "sell" if side == "buy" else "buy"
                close_order = self.ex.x.create_order(
                    sym, "market", opp, size, None, {"reduceOnly": True}
                )
                if close_order:
                    logging.info(f"✅ Orphan {sym} force-closed on exchange (order: {close_order.get('id', 'N/A')})")
                db_log("orphan_force_closed", sym, side, size, entry, 0, 0, 0.0, {
                    "reason": "max_positions_exceeded",
                    "current_positions": current_count,
                    "max_positions": MAX_OPEN_POSITIONS
                })
            except Exception as e:
                logging.error(f"❌ Failed to close over-limit orphan {sym}: {e}")
                db_log("orphan_close_failed", sym, side, size, entry, 0, 0, 0.0, {
                    "error": str(e),
                    "reason": "max_positions_exceeded"
                })
            return  # NIE adoptuj!
        
        # Sprawdź czy już mamy pozycję na tym symbolu
        for pid, op in self.open.items():
            if op.symbol == sym:
                logging.warning(f"⚠️ Already tracking {sym} (pid={pid}), skipping duplicate adoption")
                return
        
        # v3.5: Kontynuuj z normalną adopcją...
        a = self.est_atr(sym)
        if a <= 0:
            a = entry * 0.01  # Fallback 1% ATR

        # Configure TP/SL same as new positions
        if USE_FIXED_TARGETS:
            sl_dist = entry * FIXED_SL_PCT
            sl = entry - sl_dist if side == "buy" else entry + sl_dist

            if USE_LAYERED_TP:
                tp1_dist = entry * TP1_DISTANCE_PCT
                tp1 = entry + tp1_dist if side == "buy" else entry - tp1_dist
                tp_dist = entry * FIXED_TP_PCT
                tp = entry + tp_dist if side == "buy" else entry - tp_dist
                logging.info(f"ADOPT LAYERED TP {sym}: TP1={TP1_DISTANCE_PCT*100:.2f}%, TP2={FIXED_TP_PCT*100:.2f}%, SL={FIXED_SL_PCT*100:.2f}%")
            else:
                tp_dist = entry * FIXED_TP_PCT
                tp = entry + tp_dist if side == "buy" else entry - tp_dist
                tp1 = 0.0
                logging.info(f"ADOPT FIXED {sym}: TP={FIXED_TP_PCT*100:.2f}%, SL={FIXED_SL_PCT*100:.2f}%")
        else:
            # Legacy ATR-based
            a_scaled = a * max(0.000001, float(ATR_MULTIPLIER))
            sl = entry - a_scaled if side == "buy" else entry + a_scaled
            tp_distance = a_scaled * float(TP_MULTIPLIER)
            tp = entry + tp_distance if side == "buy" else entry - tp_distance
            tp1 = 0.0

        # v2.1.2 CRITICAL FIX: Place SL/TP on exchange after adoption (was missing!)
        native_ok = False
        native_tp_id = ""
        native_sl_id = ""

        # F2: Safe place-new-then-cancel-old adoption SL management for ALGO mode
        if BRACKET_MODE.lower() == "algo":
            adopt_last = self.ex.fetch_last_price(sym) or entry
            native_sl_id, sl = self._adopt_algo_native_sl(sym, side, size, entry, sl, last_price=adopt_last)
            if native_sl_id:
                db_log("adopt_algo_sl", sym, side, size, entry, tp, sl, 0.0, {"sl": sl, "sl_id": native_sl_id})
            else:
                logging.warning(f"⚠️ ADOPTED {sym}: No exchange SL active after adoption!")
            native_ok = False  # Enable algo trailing
            logging.info(f"🤖 ALGO MANAGEMENT enabled for {sym} - trailing TP/SL active")
        elif BRACKET_MODE.lower() in ("native", "exchange"):
            try:
                native_ok, native_tp_id, native_sl_id = self.ex.try_native_brackets(sym, side, size, tp, sl)
                if native_ok:
                    logging.info(f"✅ ADOPTED + BRACKETS placed {sym}: TP={tp} (ID: {native_tp_id}), SL={sl} (ID: {native_sl_id})")
                    db_log("adopt_bracket_place", sym, side, size, entry, tp, sl, 0.0, {"native": True, "tp_id": native_tp_id, "sl_id": native_sl_id})
                else:
                    logging.warning(f"⚠️ ADOPTED {sym}: Bracket placement FAILED - position UNPROTECTED!")
            except Exception as e:
                logging.error(f"❌ ADOPTED {sym}: Bracket placement failed: {e} - position UNPROTECTED!")
                native_ok = False

        # fix/leftover: classify adopted dust remnants (< REMNANT_NOTIONAL_USD)
        cs = self.ex.rules.get(sym, MarketRule()).contractSize or 1.0
        _adopt_px = entry if (entry and entry > 0) else (self.ex.fetch_last_price(sym) or 0.0)
        _adopt_notional = abs(float(size)) * float(_adopt_px) * float(cs)
        _is_remnant = (0.0 < _adopt_notional < REMNANT_NOTIONAL_USD)
        if _is_remnant:
            logging.info(
                f"🧹 ADOPTED REMNANT {side} {size} {sym} (~{_adopt_notional:.2f} USD < {REMNANT_NOTIONAL_USD:.0f} USD) "
                f"- close will not consume daily trade limit"
            )

        # v3.5: Use unique timestamp-based PID to prevent collisions
        pid = generate_unique_pid(sym)
        op = OpenPos(
            symbol=sym,
            side=side,
            size=size,
            entry=entry,
            tp=tp,
            sl=sl,
            partial_closed=0.0,
            native_brackets=native_ok,  # v2.1.3: True only for native mode, False for algo (trailing)
            native_tp_id=native_tp_id,
            native_sl_id=native_sl_id,
            is_adopted=True,  # v2.1.10: Mark as adopted
            adoption_time=time.time(),  # v2.1.10: Record adoption timestamp for grace period
            is_remnant=_is_remnant,
        )

        if USE_LAYERED_TP:
            op.tp1 = tp1
            op.initial_size = size
            op.tp1_hit = False

        self.open[pid] = op
        last = self.ex.fetch_last_price(sym) or entry
        pnl_pct = ((last - entry) / entry * 100) * (1 if side == "buy" else -1)
        logging.info(f"✅ ADOPTED {side} {size} {sym} @entry={entry} now={last} ({pnl_pct:+.2f}%) (tp1={tp1 if USE_LAYERED_TP else 'N/A'}, tp={tp}, sl={sl}) id={pid}{' [algo ✓]' if not native_ok else ' [native ✓]'}")

    def can_open_more(self, sym: Optional[str] = None) -> bool:
        if self.emergency_mode:
            return False
        if len(self.open) >= MAX_OPEN_POSITIONS:
            return False
        if sym and ONE_POS_PER_SYMBOL and self._already_open_on(sym):
            return False
        if time.time() < self.cooldown_until:
            return False
        
        # v2.0: COOLDOWN BUG FIX - check last_close_time (not just open positions!)
        if sym:
            last_close = self.symbol_last_close_time.get(sym, 0)
            cooldown_remaining = SYMBOL_COOLDOWN_SEC - (time.time() - last_close)
            if cooldown_remaining > 0:
                logging.debug(f"⏰ COOLDOWN {sym}: {int(cooldown_remaining)}s remaining")
                return False
        
        # v2.0: DAILY LIMIT CHECK - prevent single symbol from overtrading (SOL had 350 trades!)
        MAX_TRADES_PER_SYMBOL_DAILY = getenv_int("MAX_TRADES_PER_SYMBOL_DAILY", 10)
        if sym:
            daily_count = self.symbol_trade_count_daily.get(sym, 0)
            if daily_count >= MAX_TRADES_PER_SYMBOL_DAILY:
                logging.warning(f"⚠️ DAILY LIMIT {sym}: {daily_count}/{MAX_TRADES_PER_SYMBOL_DAILY} trades today")
                return False
        
        # v2.0: GLOBAL SPACING - prevent rapid-fire entries (min 3 minutes between ANY trades)
        MIN_TIME_BETWEEN_TRADES_SEC = getenv_int("MIN_TIME_BETWEEN_TRADES_SEC", 180)
        time_since_last = time.time() - self.last_trade_time
        if self.last_trade_time > 0 and time_since_last < MIN_TIME_BETWEEN_TRADES_SEC:
            logging.debug(f"⏰ GLOBAL SPACING: {int(MIN_TIME_BETWEEN_TRADES_SEC - time_since_last)}s remaining")
            return False
        equity, _ = self.ex.fetch_balance_usd()
        
        # v1.4 FIX: Kraken API bug - sometimes returns fake equity < $10 (both testnet AND live!)
        # Use SESSION_BUDGET as fallback to prevent false "equity below minimum" blocks
        if equity > 0 and equity < 10:
            now = time.time()
            if now - self.last_testnet_fallback_ts > 60:  # Log only once per minute
                mode_str = "TESTNET" if USE_TESTNET else "LIVE"
                logging.info(f"⚠️ {mode_str}: Using SESSION_BUDGET=${SESSION_BUDGET_USD:.2f} as fallback (API equity=${equity:.2f} looks fake)")
                self.last_testnet_fallback_ts = now
            equity = SESSION_BUDGET_USD
        
        # v1.1: Minimum equity guard (ONLY prevent NEW trades, don't close existing!)
        if equity > 0 and equity < MIN_EQUITY_TO_TRADE:
            # Throttle warning: log only once per minute to avoid spam
            now = time.time()
            if now - self.last_equity_warning_ts > 60:
                logging.warning(f"⚠️ EQUITY BELOW MINIMUM: ${equity:.2f} < ${MIN_EQUITY_TO_TRADE} - will not open new positions (existing positions untouched)")
                self.last_equity_warning_ts = now
            return False
        
        daily_loss_limit = DAILY_LOSS_LIMIT_P * equity if equity > 0 else 0
        # fix/drawdown-trading-pnl (004): daily loss limit as % of the trading-PnL basis
        # (collateral revaluation must not tighten/loosen it). pnl_today itself unchanged.
        if DRAWDOWN_BASIS != "equity":
            _tp_basis = self._trading_pnl_basis_for_limits()
            if _tp_basis is not None and _tp_basis > 0:
                daily_loss_limit = DAILY_LOSS_LIMIT_P * _tp_basis
        # Only block on LOSSES (negative PnL), not profits
        if equity > 0 and self.pnl_today < -daily_loss_limit:
            logging.warning(f"DAILY_LOSS_LIMIT hit: PnL today={self.pnl_today:.2f} < -{daily_loss_limit:.2f} ({DAILY_LOSS_LIMIT_P*100:.1f}% of {equity:.2f})")
            return False
        
        # v1.6.7: ATR Strike Protection - recovery trades before cooldown
        if self.streak_losses >= MAX_CONSEC_LOSSES:
            # First time hitting loss limit - enter recovery mode instead of immediate cooldown
            if not self.recovery_mode and self.recovery_trades_remaining == 0:
                self.recovery_mode = True
                self.recovery_trades_remaining = 2  # Allow 2 recovery attempts
                logging.warning(f"🔄 RECOVERY MODE ACTIVATED: {self.streak_losses} losses - trying 2 trades with ATR×1.5 before cooldown")
                db_log("recovery_mode", extra={"action": "activated", "streak": self.streak_losses, "attempts_left": self.recovery_trades_remaining})
                self._loss_guard_logged_active = True
                return True  # Allow trading in recovery mode
            
            # In recovery mode with remaining attempts
            if self.recovery_mode and self.recovery_trades_remaining > 0:
                return True  # Allow trading
            
            # Recovery attempts exhausted - activate cooldown
            if not self._loss_guard_logged_active or self.recovery_trades_remaining == 0:
                logging.warning(f"🛑 LOSS_GUARD ACTIVATED: {self.streak_losses} consecutive losses (max={MAX_CONSEC_LOSSES})")
                db_log("loss_guard", extra={"action": "activated", "streak": self.streak_losses, "pnl_today": self.pnl_today})
                self._loss_guard_logged_active = True
                self.recovery_mode = False
            return False
        else:
            # Streak recovered - deactivate all guards
            if self._loss_guard_logged_active or self.recovery_mode:
                logging.info(f"✅ LOSS_GUARD DEACTIVATED: streak reset to {self.streak_losses}")
                db_log("loss_guard", extra={"action": "deactivated", "streak": self.streak_losses})
                self._loss_guard_logged_active = False
                self.recovery_mode = False
                self.recovery_trades_remaining = 0
        
        # === v3.1: NOWE FILTRY PER-SYMBOL ===
        
        if sym:
            # 1. Trading hours filter (based on per-hour PnL analysis)
            if not self.is_symbol_trading_hour(sym):
                logging.debug(f"⏰ v3.1: {sym} blocked - outside trading hours")
                if self._should_log_filter_event("hours_filter", sym):
                    db_log("hours_filter", sym, "", 0, 0, 0, 0, 0,
                           {"reason": "outside_trading_hours", "throttled_sec": FILTER_DB_LOG_THROTTLE_SEC})
                return False
            
            # 2. Daily limit filter (per-symbol, stricter than v2.0)
            if not self.check_symbol_daily_limit(sym):
                logging.debug(f"📊 v3.1: {sym} blocked - daily limit reached")
                if self._should_log_filter_event("daily_limit", sym):
                    db_log("daily_limit", sym, "", 0, 0, 0, 0, 0,
                           {"reason": "daily_limit_reached", "throttled_sec": FILTER_DB_LOG_THROTTLE_SEC})
                return False
            
            # 3. Volume requirement filter (STRICT symbols need higher volume)
            if not self.check_symbol_volume_requirement(sym):
                logging.debug(f"📉 v3.1: {sym} blocked - insufficient volume")
                if self._should_log_filter_event("volume_filter", sym):
                    db_log("volume_filter", sym, "", 0, 0, 0, 0, 0,
                           {"reason": "insufficient_volume", "throttled_sec": FILTER_DB_LOG_THROTTLE_SEC})
                return False
        
        return True
    
    def emergency_shutdown(self, reason: str):
        """CRITICAL: Close all positions and stop trading"""
        logging.critical(f"🚨 EMERGENCY SHUTDOWN: {reason}")
        self.emergency_mode = True
        
        # Capture count BEFORE closing (for audit trail)
        positions_count = len(self.open)
        
        # Close all open positions at market
        for pid in list(self.open.keys()):
            try:
                self.close_all(pid)
                logging.info(f"Emergency closed position {pid}")
            except Exception as e:
                logging.error(f"Emergency close FAILED for {pid}: {e}")
        
        # Log to database
        db_log("emergency_shutdown", extra={"reason": reason, "positions_closed": positions_count})
        
        # Check if emergency stop file exists
        if os.path.exists("EMERGENCY_STOP.txt"):
            try:
                os.remove("EMERGENCY_STOP.txt")
                logging.info("Removed EMERGENCY_STOP.txt trigger file")
            except Exception:
                pass
    
    def check_emergency_conditions(self):
        """Check for emergency stop conditions (v1.1)"""
        # 1. Check for EMERGENCY stop file (CLOSES ALL POSITIONS)
        if os.path.exists("EMERGENCY_STOP.txt"):
            self.emergency_shutdown("EMERGENCY_STOP.txt file detected")
            return True
        
        # 2. Check for GRACEFUL stop file (KEEPS POSITIONS OPEN)
        if os.path.exists("STOP_BOT.txt"):
            if not self.emergency_mode:
                logging.warning("⏸️ STOP_BOT.txt detected - pausing trading (positions remain with TP/SL)")
                self.emergency_mode = True
                db_log("bot_paused", extra={"reason": "STOP_BOT.txt file detected", "open_positions": len(self.open)})
            return False  # Don't shutdown, just skip trading
        else:
            # If stop file removed, resume trading
            if self.emergency_mode:
                logging.info("✅ STOP_BOT.txt removed - resuming normal trading")
                self.emergency_mode = False
                db_log("bot_resumed", extra={"reason": "STOP_BOT.txt file removed"})
        
        # 3. Check max drawdown (from PEAK equity, not budget!)
        # fix/drawdown-trading-pnl (004): by default (DRAWDOWN_BASIS=trading_pnl) the drawdown is
        # measured on trading equity (basis + trading PnL after fees + unrealized), so that
        # price moves of collateral coins (ALGO/XLM/XRP) cannot trip or mask the limit.
        # DRAWDOWN_BASIS=equity -> exactly the old equity-based check below.
        if DRAWDOWN_BASIS != "equity":
            handled = self._check_drawdown_trading_pnl()
            if handled is not None:
                return handled
            # trading-PnL snapshot unavailable -> fall back to the equity check (protection stays on)

        # 3. Check max drawdown (from PEAK equity, not budget!)
        equity, _ = self.ex.fetch_balance_usd()
        if equity > 0:
            # v1.4 FIX: Kraken API sometimes returns fake equity < $10 (both testnet AND live!)
            # This happened at 11:34 (equity=$0) and 16:07 (equity=$0.03)
            if equity < 10:
                # Throttle warning to once per 5 minutes (not every 15s!)
                if not hasattr(self, '_last_testnet_equity_warn_ts'):
                    self._last_testnet_equity_warn_ts = 0.0
                now_warn = time.time()
                if now_warn - self._last_testnet_equity_warn_ts > 300:  # 5 minutes
                    mode_str = "TESTNET" if USE_TESTNET else "LIVE"
                    logging.warning(f"⚠️ {mode_str}: Suspicious low equity ${equity:.2f} - likely fake balance, skipping drawdown check (throttled: shown once per 5min)")
                    self._last_testnet_equity_warn_ts = now_warn
                return False
            
            # Update peak if current equity is higher
            if equity > self.peak_equity:
                old_peak = self.peak_equity
                self.peak_equity = equity
                logging.info(f"📈 New peak equity: ${self.peak_equity:.2f} (was ${old_peak:.2f})")
            
            # Calculate drawdown from peak (NOT from budget!)
            current_drawdown = (self.peak_equity - equity) / self.peak_equity
            
            # Only trigger if we're actually in a LOSS from peak
            if current_drawdown > MAX_DRAWDOWN_PCT and equity < self.peak_equity:
                logging.critical(f"🚨 MAX DRAWDOWN EXCEEDED: {current_drawdown*100:.1f}% > {MAX_DRAWDOWN_PCT*100:.0f}%")
                logging.critical(f"Peak: ${self.peak_equity:.2f}, Current: ${equity:.2f}, Loss: ${self.peak_equity - equity:.2f}")
                self.emergency_shutdown(f"Max drawdown {current_drawdown*100:.1f}% exceeded (peak ${self.peak_equity:.2f}, now ${equity:.2f})")
                return True
            
            # v1.4 FIX: Throttle drawdown warning (prevent spam - was 67 lines in 20min!)
            # Log drawdown status if significant (but not emergency)
            if current_drawdown > 0.05:  # >5% drawdown
                if not hasattr(self, '_last_drawdown_warn_ts'):
                    self._last_drawdown_warn_ts = 0.0
                now_dd = time.time()
                if now_dd - self._last_drawdown_warn_ts > 300:  # 5 minutes throttle
                    logging.warning(f"⚠️ Current drawdown: {current_drawdown*100:.1f}% (peak ${self.peak_equity:.2f}, now ${equity:.2f})")
                    self._last_drawdown_warn_ts = now_dd
        
        return False

    # ---- fix/drawdown-trading-pnl (004) helpers ----
    def _tp_snapshot(self) -> Optional[Dict[str, Any]]:
        try:
            bal = self.ex.x.fetch_balance()  # served from the per-iteration perf cache when enabled
        except Exception as e:
            logging.debug(f"trading-pnl: fetch_balance failed: {e}")
            return None
        return flex_collateral_snapshot(bal)

    def _tp_update(self) -> Optional["TradingPnlLedger"]:
        led = getattr(self, "tp_ledger", None)
        if led is None:
            led = self.tp_ledger = TradingPnlLedger()
        snap = self._tp_snapshot()
        if snap is None:
            return None
        # keep the old fake-balance guard: suspicious portfolioValue < $10 is ignored
        if snap["pv"] < 10:
            return led if led.ready else None
        # a balance without any priced collateral currency cannot separate price from quantity
        if not snap["px"]:
            return led if led.ready else None
        led.update(snap)
        return led

    def _trading_pnl_basis_for_limits(self) -> Optional[float]:
        led = self._tp_update()
        if led is None or not led.ready or led.basis <= 0:
            return None
        return led.basis

    def _check_drawdown_trading_pnl(self) -> Optional[bool]:
        """Returns True if emergency shutdown triggered, False if checked OK,
        None if the trading-PnL snapshot is unavailable (caller falls back to equity)."""
        led = self._tp_update()
        if led is None or not led.ready:
            now_w = time.time()
            if now_w - getattr(self, "_tp_last_warn_ts", 0.0) > 300:
                logging.warning("⚠️ TRADING-PNL drawdown: flex collateral snapshot unavailable - using equity-based drawdown check")
                self._tp_last_warn_ts = now_w
            return None
        eq = led.equity
        dd = led.drawdown()
        if dd > MAX_DRAWDOWN_PCT and eq < led.peak:
            logging.critical(f"🚨 MAX DRAWDOWN EXCEEDED (trading PnL): {dd*100:.1f}% > {MAX_DRAWDOWN_PCT*100:.0f}%")
            logging.critical(f"Peak trading equity: ${led.peak:.2f}, Current: ${eq:.2f}, Loss: ${led.peak - eq:.2f} "
                             f"(basis ${led.basis:.2f}, realized ${led.realized:.2f}, unrealized ${led.upnl:.2f})")
            self.emergency_shutdown(f"Max drawdown {dd*100:.1f}% exceeded on trading PnL (peak ${led.peak:.2f}, now ${eq:.2f})")
            return True
        if dd > 0.05:
            if not hasattr(self, '_last_drawdown_warn_ts'):
                self._last_drawdown_warn_ts = 0.0
            now_dd = time.time()
            if now_dd - self._last_drawdown_warn_ts > 300:
                logging.warning(f"⚠️ Current drawdown (trading PnL): {dd*100:.1f}% (peak ${led.peak:.2f}, now ${eq:.2f})")
                self._last_drawdown_warn_ts = now_dd
        return False

    def adopt_positions(self):
        # v1.3: Only adopt ONCE at startup (prevent spam)
        if not ADOPT_EXTERNAL or self._adopted_at_start:
            return
        
        self._adopted_at_start = True  # Mark as adopted
        logging.info("🔍 Adopting existing positions from exchange...")
        
        # v2.1.3 CRITICAL FIX: Fetch ALL positions from exchange (not just self.ex.symbols)
        # self.ex.symbols is filtered by blacklist, but we MUST adopt ALL existing positions!
        poss = []
        max_retries = 3  # More retries at startup (critical)
        for attempt in range(max_retries):
            try:
                # Fetch ALL positions (no filter) - Kraken accepts empty list or None
                poss = self.ex.x.fetch_positions()
                break
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Adoption positions timeout, retry {attempt+1}/{max_retries}")
                    time.sleep(1)
                    continue
                else:
                    logging.error(f"❌ Adoption positions timeout after {max_retries} attempts")
                    poss = []
            except Exception as e:
                logging.error(f"Adoption fetch_positions failed: {e}")
                poss = []
                break
        
        adopted_count = 0
        # v1.9.1: Check if we already have too many positions to adopt
        if len(poss or []) > MAX_OPEN_POSITIONS:
            logging.warning(f"⚠️ ADOPTION WARNING: {len(poss)} positions on exchange but MAX_OPEN_POSITIONS={MAX_OPEN_POSITIONS}")
            logging.warning(f"⚠️ Bot will adopt all {len(poss)} positions (cannot refuse existing positions)")
            logging.warning(f"⚠️ New trades will be BLOCKED until positions close below {MAX_OPEN_POSITIONS}")
        
        for p in poss or []:
            sym = p.get("symbol")
            # v2.1.3 CRITICAL FIX: MUST adopt ALL positions from exchange (ignore blacklist!)
            # Blacklist should only prevent NEW trades, not adoption of EXISTING positions
            if sym not in self.ex.markets:
                logging.warning(f"⚠️ ADOPTION SKIP: {sym} not in markets (may be delisted)")
                continue
            # v1.8.4 FIX: CCXT returns "long"/"short", convert to "buy"/"sell"
            ccxt_side = p.get("side")
            side = "buy" if ccxt_side == "long" else "sell" if ccxt_side == "short" else ccxt_side
            amt = float(p.get("contracts") or p.get("amount") or 0.0)
            if amt <= 0:
                continue
            entry = float(p.get("entryPrice") or p.get("entry_price") or p.get("avgEntryPrice") or 0.0)
            last = self.ex.fetch_last_price(sym) or entry
            a = self.est_atr(sym)
            
            # v1.8.3 FIX: Adoption should use LAYERED TP settings (same as new positions)
            tp1 = 0.0
            if USE_FIXED_TARGETS:
                # Use same layered TP logic as try_open()
                sl_dist = entry * FIXED_SL_PCT
                sl = entry - sl_dist if side == "buy" else entry + sl_dist
                
                if USE_LAYERED_TP:
                    tp1_dist = entry * TP1_DISTANCE_PCT
                    tp1 = entry + tp1_dist if side == "buy" else entry - tp1_dist
                    # v1.9.7: Use FIXED_TP_PCT (1.2%), not 2x TP1 (0.8%)
                    tp_dist = entry * FIXED_TP_PCT
                    tp = entry + tp_dist if side == "buy" else entry - tp_dist
                    logging.info(f"ADOPT LAYERED TP {sym}: TP1={TP1_DISTANCE_PCT*100:.2f}%, TP2={FIXED_TP_PCT*100:.2f}%, SL={FIXED_SL_PCT*100:.2f}%")
                else:
                    tp_dist = entry * FIXED_TP_PCT
                    tp = entry + tp_dist if side == "buy" else entry - tp_dist
                    logging.info(f"ADOPT FIXED {sym}: TP={FIXED_TP_PCT*100:.2f}%, SL={FIXED_SL_PCT*100:.2f}%")
            else:
                # Legacy ATR-based (fallback)
                a_scaled = a * max(0.000001, float(ATR_MULTIPLIER))
                sl = entry - a_scaled if side == "buy" else entry + a_scaled
                tp_distance = a_scaled * float(TP_MULTIPLIER)
                tp = entry + tp_distance if side == "buy" else entry - tp_distance
            
            # v1.8.3 FIX: Adopted positions should have native_brackets=False for algo management
            # UNLESS BRACKET_MODE explicitly set to native/exchange
            native_brackets = BRACKET_MODE.lower() in ("native", "exchange")
            
            oid = self.next_id; self.next_id += 1
            
            # v2.1.3: For ALGO mode adopted positions - start trailing immediately if in profit
            # Don't wait for TP1, begin protecting profits right away
            # v2.1.4 FIX: Don't set tp1_already_hit for profitable positions in ALGO mode
            # Let TP1 execute naturally when price hits target (partial close didn't happen yet!)
            tp1_already_hit = False
            if BRACKET_MODE.lower() == "algo":
                # If position is profitable, log it but DON'T mark tp1_hit
                # Trailing works independently, TP1 partial close still needs to execute
                if (side == "buy" and last > entry) or (side == "sell" and last < entry):
                    profit_pct = ((last - entry) / entry * 100) if side == "buy" else ((entry - last) / entry * 100)
                    logging.info(f"💰 ADOPT: {sym} already profitable (+{profit_pct:.2f}%) - trailing enabled immediately")
            elif tp1 > 0:
                # v1.8.4: Check if already >= TP1 for native mode
                if side == "buy" and last >= tp1:
                    # LONG: TP1 hit if price went UP above TP1
                    tp1_already_hit = True
                    logging.info(f"🎯 ADOPTION: Position {sym} ALREADY at TP1! Current=${last:.4f} >= TP1=${tp1:.4f} (+{((last-entry)/entry)*100:.2f}%)")
                elif side == "sell" and last <= tp1:
                    # SHORT: TP1 hit if price went DOWN TO or below TP1 (profit for short!)
                    # V3.3 FIX #5: Use <= to include exact TP1 price match
                    tp1_already_hit = True
                    logging.info(f"🎯 ADOPTION: Position {sym} ALREADY at TP1! Current=${last:.4f} <= TP1=${tp1:.4f} (+{((entry-last)/entry)*100:.2f}%)")
            
            # v2.1.3: For ALGO mode - cancel existing brackets and enable algo management
            native_sl_id = ""
            native_tp_id = ""
            existing_sl_price = None  # v2.1.7: Track existing SL before cancelling
            adopted_native_sl_id = ""  # v2.1.10: Save SL ID for ALGO mode adoption
            
            if BRACKET_MODE.lower() == "algo":
                # F2: Place-new-then-cancel-old adoption SL (distinguishes SL vs TP, reuses tagged stop, fallback)
                adopted_native_sl_id, sl = self._adopt_algo_native_sl(sym, side, amt, entry, sl, last_price=last)
                if adopted_native_sl_id:
                    db_log("adopt_algo_sl", sym, side, amt, entry, tp, sl, 0.0, {"sl": sl, "sl_id": adopted_native_sl_id})
                else:
                    logging.warning(f"⚠️ ADOPTED {sym}: No exchange SL active after adoption!")
                native_brackets = False  # Enable algo trailing
                logging.info(f"🤖 ALGO MANAGEMENT enabled for {sym} - trailing TP/SL active")
            elif BRACKET_MODE.lower() in ("native", "exchange"):
                try:
                    # Place full native brackets (TP + SL)
                    bracket_ok, native_tp_id, native_sl_id = self.ex.try_native_brackets(sym, side, amt, tp, sl)
                    if bracket_ok:
                        logging.info(f"✅ ADOPTED + BRACKETS {sym}: TP={tp:.4f} (ID: {native_tp_id}), SL={sl:.4f} (ID: {native_sl_id})")
                        db_log("adopt_bracket_place", sym, side, amt, entry, tp, sl, 0.0, {
                            "native": True, 
                            "tp_id": native_tp_id, 
                            "sl_id": native_sl_id
                        })
                        native_brackets = True  # Mark as protected
                    else:
                        logging.warning(f"⚠️ ADOPTED {sym}: Bracket placement FAILED - position UNPROTECTED!")
                except Exception as e:
                    logging.error(f"❌ ADOPTED {sym}: Bracket placement failed: {e} - position UNPROTECTED!")
            
            # v2.1.5: Restore peak_price from exchange SL if trailing was active
            # If SL > emergency_sl, trailing was working - calculate peak from SL
            emergency_sl = entry * (1 - EMERGENCY_SL_MULTIPLIER * FIXED_SL_PCT) if side == "buy" else entry * (1 + EMERGENCY_SL_MULTIPLIER * FIXED_SL_PCT)
            peak_from_sl = last  # Default: current price
            if (side == "buy" and sl > emergency_sl + 0.01) or (side == "sell" and sl < emergency_sl - 0.01):
                # SL was trailed! Restore peak from SL
                peak_from_sl = sl / (1 - ADAPTIVE_TRAIL_GAP) if side == "buy" else sl / (1 + ADAPTIVE_TRAIL_GAP)
                logging.info(f"📈 ADOPT: {sym} SL trailed (${sl:.4f}) - restored peak ${peak_from_sl:.4f} (from SL)")
            else:
                    # V3.3 FIX #8: Peak calculation for adopted positions
                    if side == "buy":
                        # For LONG: peak should be HIGHEST point
                        # If losing (last < entry), peak = current (don't set above entry)
                        # If winning (last >= entry), peak = current
                        peak_from_sl = min(last, entry) if last < entry else last
                    else:  # sell/short
                        # V3.3 FIX #8: For SHORT, peak = current if winning, entry if losing
                        # This ensures trailing can start working immediately
                        if last > entry:  # Losing SHORT position
                            peak_from_sl = entry  # Use entry as baseline
                        else:  # Winning SHORT position
                            peak_from_sl = last  # Use current (best profit point)
                        
                        logging.debug(f"🔧 ADOPT {sym} SHORT: peak={peak_from_sl:.4f} (entry={entry:.4f}, last={last:.4f})")
            # v2.1.8: Detect if breakeven was already set (SL at entry level)
            breakeven_was_set = abs(sl - entry) < 0.01  # Within $0.01 of entry = breakeven
            
            _cs_s = self.ex.rules.get(sym, MarketRule()).contractSize or 1.0
            _notional_s = abs(float(amt)) * float(entry if entry > 0 else last) * float(_cs_s)
            _is_remnant_s = (0.0 < _notional_s < REMNANT_NOTIONAL_USD)
            self.open[oid] = OpenPos(
                symbol=sym, side=side, entry=entry, size=amt, tp=tp, sl=sl, 
                native_brackets=native_brackets,
                native_tp_id=native_tp_id,
                native_sl_id=adopted_native_sl_id if BRACKET_MODE.lower() == "algo" else native_sl_id,  # v2.1.10: Use adopted_native_sl_id for ALGO mode
                tp1=tp1, initial_size=amt, peak_price=peak_from_sl,  # v2.1.5: Restore peak from SL
                tp1_hit=tp1_already_hit,  # v1.8.4: Mark if already profitable
                is_adopted=True,  # v2.1.3: Flag as adopted - don't auto partial-close
                breakeven_set=breakeven_was_set,  # v2.1.8: Restore breakeven flag
                adoption_time=time.time(),  # v2.1.10: Record adoption timestamp for grace period
                is_remnant=_is_remnant_s,
            )
            adopted_count += 1
            
            profit_pct = ((last - entry) / entry * 100) if side == "buy" else ((entry - last) / entry * 100)
            actual_sl_id = adopted_native_sl_id if BRACKET_MODE.lower() == "algo" else native_sl_id
            protection_status = "✓" if (native_brackets or actual_sl_id) else "⚠️ UNPROTECTED"
            logging.info(f"✅ ADOPTED {side} {amt} {sym} @entry={entry:.4f} now={last:.4f} ({profit_pct:+.2f}%) (tp1={tp1:.4f}, tp={tp:.4f}, sl={sl:.4f}) id={oid}{' [TP1✓]' if tp1_already_hit else ''} [{protection_status}]")
            logging.debug(f"  ATR={a:.6f}, ATR_scaled={a * ATR_MULTIPLIER if not USE_FIXED_TARGETS else 'N/A'}")
            db_log("adopt", sym, side, amt, entry, tp, sl, 0.0, {
                "atr": a, 
                "native_brackets": native_brackets,
                "tp1": tp1,
                "layered_tp": USE_LAYERED_TP
            })
        
        if adopted_count > 0:
            logging.info(f"✅ Adoption complete: {adopted_count} positions adopted (algo management {'enabled' if BRACKET_MODE.lower() == 'algo' else 'disabled'})")
            # v1.9.1: Critical error if exceeded limit
            if adopted_count > MAX_OPEN_POSITIONS:
                logging.error(f"❌ CRITICAL: Adopted {adopted_count} positions > MAX_OPEN_POSITIONS={MAX_OPEN_POSITIONS}!")
                logging.error(f"❌ NEW TRADES BLOCKED until positions close below {MAX_OPEN_POSITIONS}")
                logging.error(f"❌ Consider: 1) Close some positions manually, 2) Increase MAX_OPEN_POSITIONS in ENV")
        else:
            logging.info("✅ Adoption complete: no existing positions to adopt")

    def fetch_ohlcv(self, sym: str, limit: int = 60) -> List[Dict[str, float]]:
        """Fetch OHLCV data with timeout protection (v1.9.9)"""
        max_retries = 2
        for attempt in range(max_retries):
            try:
                bars = self.ex.x.fetch_ohlcv(sym, timeframe="1m", limit=limit)
                return [{"time": b[0], "open": b[1], "high": b[2], "low": b[3], "close": b[4], "vol": b[5]} for b in bars or []]
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ OHLCV timeout for {sym}, retry {attempt+1}/{max_retries}")
                    time.sleep(0.5)
                    continue
                else:
                    logging.error(f"❌ OHLCV timeout for {sym} after {max_retries} attempts")
                    return []
            except Exception:
                return []

    def est_atr(self, sym: str) -> float:
        ohlc = self.fetch_ohlcv(sym, 60)
        last = self.ex.fetch_last_price(sym) or 0.0
        fallback = max(0.001, last * 0.002)  # 0.2% of price as minimum
        
        if len(ohlc) < 20:
            return fallback
        
        atr_val = atr(ohlc, period=14)
        # If ATR is zero (static testnet data), use fallback
        if atr_val <= 0:
            return fallback
        
        return atr_val

    def gen_signal(self, sym: str) -> Optional[str]:
        """v2.1: MULTI-CONFIRMATION signal generation for higher quality entries"""
        if SIGNAL_MODE.lower() == "none":
            ohlc = self.fetch_ohlcv(sym, 3)
            if len(ohlc) < 2:
                return None
            return "buy" if ohlc[-1]["close"] >= ohlc[-2]["close"] else "sell"

        ohlc = self.fetch_ohlcv(sym, 60)
        if len(ohlc) < 50:  # Need more data for quality checks
            return None
        
        closes = [c["close"] for c in ohlc]
        highs = [c["high"] for c in ohlc]
        lows = [c["low"] for c in ohlc]
        
        e20 = ema(closes, 20)
        e50 = ema(closes, 50)
        r = rsi(closes, 14)
        last = float(closes[-1])
        
        # --- Load signal thresholds from ENV (with fallback defaults) ---
        SIGNAL_EMA_SEPARATION = getenv_num("SIGNAL_EMA_SEPARATION", 0.0010)  # 0.10%
        SIGNAL_RSI_MIN = getenv_num("SIGNAL_RSI_MIN", 20)
        SIGNAL_RSI_MAX = getenv_num("SIGNAL_RSI_MAX", 80)
        SIGNAL_CANDLE_BUY = getenv_num("SIGNAL_CANDLE_BUY", 0.50)
        SIGNAL_CANDLE_SELL = getenv_num("SIGNAL_CANDLE_SELL", 0.50)
        SIGNAL_MIN_ATR_PCT = getenv_num("SIGNAL_MIN_ATR_PCT", 0.0003)
        SIGNAL_PIVOT_DISTANCE_PCT = getenv_num("SIGNAL_PIVOT_DISTANCE_PCT", 0.005)  # v2.3: Configurable pivot distance

        # v2.1: CONFIRMATION #1 - Strong trend (20 EMA vs 50 EMA)
        ema_separation = abs(e20[-1] - e50[-1]) / e50[-1]
        if ema_separation < SIGNAL_EMA_SEPARATION:
            logging.info(f"❌ REJECT {sym}: Weak trend (EMA sep {ema_separation*100:.2f}% < {SIGNAL_EMA_SEPARATION*100:.2f}%)")
            return None

        # v2.1: CONFIRMATION #2 - Momentum alignment (RSI not extreme)
        if r[-1] > SIGNAL_RSI_MAX or r[-1] < SIGNAL_RSI_MIN:
            logging.info(f"❌ REJECT {sym}: RSI extreme ({r[-1]:.1f}, need {SIGNAL_RSI_MIN}-{SIGNAL_RSI_MAX})")
            return None

        # v2.1: CONFIRMATION #3 - Candle strength (close in top/bottom X% of range)
        last_candle = ohlc[-1]
        candle_range = last_candle["high"] - last_candle["low"]
        if candle_range > 0:
            close_position = (last_candle["close"] - last_candle["low"]) / candle_range

            if last > e20[-1] and close_position < SIGNAL_CANDLE_BUY:
                logging.info(f"❌ REJECT {sym} BUY: Weak candle (close {close_position*100:.0f}%, need >{SIGNAL_CANDLE_BUY*100:.0f}%)")
                return None

            if last < e20[-1] and close_position > SIGNAL_CANDLE_SELL:
                logging.info(f"❌ REJECT {sym} SELL: Weak candle (close {close_position*100:.0f}%, need <{SIGNAL_CANDLE_SELL*100:.0f}%)")
                return None

        # v2.1: ATR filter (volatility)
        a = self.est_atr(sym)
        if a / last < SIGNAL_MIN_ATR_PCT:
            logging.info(f"❌ REJECT {sym}: ATR too low ({a/last*100:.3f}% < {SIGNAL_MIN_ATR_PCT*100:.3f}%)")
            return None
        
        # v2.3: CONFIRMATION #4 - Pivot rejection zones (NOW CONFIGURABLE!)
        # Check if price near recent swing high/low (resistance/support)
        # v2.3: Changed from hard-coded 0.005 (0.5%) to ENV variable for flexibility
        recent_highs = highs[-20:]
        recent_lows = lows[-20:]
        swing_high = max(recent_highs)
        swing_low = min(recent_lows)

        # Distance check using configurable threshold from .env
        distance_to_high = abs(last - swing_high) / last
        distance_to_low = abs(last - swing_low) / last

        # Allow breakout entries in strong trends: skip rejection on the side of trend
        trend_up = e20[-1] > e50[-1]
        trend_down = e20[-1] < e50[-1]
        allow_breakout_up = trend_up and last >= e20[-1] and ema_separation >= SIGNAL_EMA_SEPARATION
        allow_breakout_down = trend_down and last <= e20[-1] and ema_separation >= SIGNAL_EMA_SEPARATION

        if distance_to_high < SIGNAL_PIVOT_DISTANCE_PCT and not allow_breakout_up:
            logging.info(f"❌ REJECT {sym}: Near swing high (${swing_high:.2f}, dist {distance_to_high*100:.2f}%)")
            return None

        if distance_to_low < SIGNAL_PIVOT_DISTANCE_PCT and not allow_breakout_down:
            logging.info(f"❌ REJECT {sym}: Near swing low (${swing_low:.2f}, dist {distance_to_low*100:.2f}%)")
            return None
        
        # v2.1: CONFIRMATION #5 - RSI momentum cross (with hysteresis)
        # Require RSI to cross 50 with conviction (not just touch)
        rsi_prev = r[-2]
        rsi_current = r[-1]
        
        # BUY: All confirmations pass
        if (last > e20[-1] and  # Price above 20 EMA
            e20[-1] > e50[-1] and  # 20 EMA above 50 EMA (uptrend)
            45 <= rsi_current <= 75 and  # RSI in buy zone (relaxed from 50-70)
            rsi_current > rsi_prev):  # RSI rising (momentum up, removed crossover requirement)
            
            logging.info(f"✅ MULTI-CONFIRM BUY {sym}: Trend={ema_separation*100:.1f}%, RSI={rsi_current:.1f}, Candle={close_position*100:.0f}%")
            return "buy"
        
        # SELL: All confirmations pass
        if (last < e20[-1] and  # Price below 20 EMA
            e20[-1] < e50[-1] and  # 20 EMA below 50 EMA (downtrend)
            25 <= rsi_current <= 55 and  # RSI in sell zone (relaxed from 30-50)
            rsi_current < rsi_prev):  # RSI falling (momentum down, removed crossover requirement)
            
            logging.info(f"✅ MULTI-CONFIRM SELL {sym}: Trend={ema_separation*100:.1f}%, RSI={rsi_current:.1f}, Candle={close_position*100:.0f}%")
            return "sell"
        
        return None

    def try_open(self, sym: str) -> None:
        if not self.can_open_more(sym):
            return

        # v2.0: Use Adaptive Universe if available
        if self.adaptive and ADAPTIVE_MODULE_AVAILABLE:
            self._try_open_adaptive(sym)
            return
        
        # Legacy code continues below...
        side = self.gen_signal(sym) if AUTO_OPEN else None
        if side is None:
            return

        last = self.ex.fetch_last_price(sym)
        if last is None:
            return
        
        # ========== v3.0: PER-SYMBOL ADVANCED FILTERS ==========
        
        # FILTER 1: Time-of-day check (trade only in allowed hours)
        time_ok, current_hour = self.check_time_of_day(sym)
        if not time_ok:
            rule = get_symbol_rule(sym)
            logging.info(f"⏰ TIME FILTER: {sym} blocked (hour {current_hour} outside {rule.hour_start}-{rule.hour_end} UTC)")
            db_log("time_filter_skip", sym, side, 0.0, last, 0.0, 0.0, 0.0, {
                "current_hour": current_hour, 
                "allowed_start": rule.hour_start, 
                "allowed_end": rule.hour_end
            })
            return
        
        # FILTER 2: Volume confirmation (especially for high-volatility symbols)
        volume_ok, volume_ratio = self.check_volume_confirmation(sym)
        if not volume_ok:
            rule = get_symbol_rule(sym)
            logging.info(f"📊 VOLUME FILTER: {sym} blocked (ratio {volume_ratio:.2f}x < {rule.min_volume_ratio:.2f}x required)")
            db_log("volume_filter_skip", sym, side, 0.0, last, 0.0, 0.0, 0.0, {
                "volume_ratio": volume_ratio, 
                "min_required": rule.min_volume_ratio
            })
            return
        
        # FILTER 3: Get ATR early for volatility check
        a = self.est_atr(sym)
        if a <= 0:
            return
        
        # Check symbol-specific volatility requirement
        volatility_ok, atr_pct = self.check_volatility_requirement(sym, last, a)
        if not volatility_ok:
            rule = get_symbol_rule(sym)
            logging.info(f"📉 VOLATILITY FILTER: {sym} blocked (ATR {atr_pct*100:.3f}% < {rule.min_atr_pct*100:.2f}% required)")
            db_log("volatility_filter_skip", sym, side, 0.0, last, 0.0, 0.0, 0.0, {
                "atr_pct": atr_pct, 
                "min_required": rule.min_atr_pct,
                "atr_value": a
            })
            return
        
        # ========== END v3.0: PER-SYMBOL ADVANCED FILTERS ==========
        
        # V1: Spread filter - avoid opening during high spread
        # v1.9.9: Added timeout retry protection
        try:
            ticker = None
            max_retries = 2
            for attempt in range(max_retries):
                try:
                    ticker = self.ex.x.fetch_ticker(sym)
                    break
                except ccxt.RequestTimeout:
                    if attempt < max_retries - 1:
                        time.sleep(0.3)
                        continue
                    else:
                        ticker = None
            
            if ticker and ticker.get('bid') and ticker.get('ask'):
                bid, ask = ticker['bid'], ticker['ask']
                mid = (bid + ask) / 2
                if mid > 0:
                    spread_pct = (ask - bid) / mid
                    if spread_pct > MAX_SPREAD_PCT:
                        logging.info(f"SPREAD filter: {spread_pct*100:.2f}% > {MAX_SPREAD_PCT*100:.0f}% for {sym} -> skip")
                        db_log("spread_skip", sym, side if side else "", 0.0, last, 0.0, 0.0, 0.0, {"spread_pct": spread_pct, "max_spread_pct": MAX_SPREAD_PCT})
                        return
        except Exception as e:
            logging.debug(f"Spread check failed for {sym}: {e}")
        
        a = self.est_atr(sym)
        if a <= 0:
            return

        # V1: volatility filter — require ATR to be at least a fraction of price
        # (NOTE: This is now redundant with per-symbol volatility check above, but kept for legacy compatibility)
        if last and MIN_ATR_FOR_SIGNAL_PCT > 0 and a < (last * MIN_ATR_FOR_SIGNAL_PCT):
            logging.info(f"VOL filter: ATR {a:.6f} < {MIN_ATR_FOR_SIGNAL_PCT*100:.2f}% of price for {sym} -> skip")
            db_log("volatility_skip", sym, side, 0.0, last, 0.0, 0.0, 0.0, {"atr": a, "min_pct": MIN_ATR_FOR_SIGNAL_PCT})
            return

        # ========== v3.0: PER-SYMBOL STRATEGY SELECTION ==========
        # Get optimal strategy parameters for this symbol
        strategy = self.select_strategy_for_symbol(sym)
        
        # Override global settings with per-symbol strategy
        symbol_sl_pct = strategy.get("sl_pct", FIXED_SL_PCT)
        symbol_tp_pct = strategy.get("tp_pct", FIXED_TP_PCT)
        symbol_tp1_pct = strategy.get("tp1_pct", TP1_DISTANCE_PCT)
        symbol_trail_gap = strategy.get("trail_gap", ADAPTIVE_TRAIL_GAP)
        
        logging.info(f"🎯 STRATEGY {sym}: SL={symbol_sl_pct*100:.2f}%, TP={symbol_tp_pct*100:.2f}%, TP1={symbol_tp1_pct*100:.2f}%, trail={symbol_trail_gap*100:.2f}%")
        if "notes" in strategy:
            logging.debug(f"  📝 {strategy['notes']}")
        # ========== END v3.0: PER-SYMBOL STRATEGY ==========

        # v1.7: Scalping mode - use FIXED percentage TP/SL instead of ATR-based
        tp1 = 0.0  # v1.8: First partial TP level
        if USE_FIXED_TARGETS:
            # v3.0: Use per-symbol strategy percentages
            sl_dist = last * symbol_sl_pct
            sl = last - sl_dist if side == "buy" else last + sl_dist
            
            # v1.8: Layered TP - TP1 for partial close, TP2 (final) further out
            if USE_LAYERED_TP:
                tp1_dist = last * symbol_tp1_pct
                tp1 = last + tp1_dist if side == "buy" else last - tp1_dist
                # v3.0: Use per-symbol TP percentage
                tp_dist = last * symbol_tp_pct
                tp = last + tp_dist if side == "buy" else last - tp_dist
                logging.info(f"LAYERED TP {sym}: TP1={symbol_tp1_pct*100:.2f}% (close {TP1_CLOSE_FRACTION*100:.0f}%), TP2={symbol_tp_pct*100:.2f}% (trail), SL={symbol_sl_pct*100:.2f}%")
            else:
                # Single TP mode (legacy)
                tp_dist = last * symbol_tp_pct
                tp = last + tp_dist if side == "buy" else last - tp_dist
                logging.info(f"FIXED TARGETS {sym}: SL={symbol_sl_pct*100:.2f}% (${sl_dist:.4f}), TP={symbol_tp_pct*100:.2f}% (${tp_dist:.4f})")
        else:
            # Legacy ATR-based mode (for larger swings)
            atr_mult = float(ATR_MULTIPLIER)
            if self.recovery_mode and self.recovery_trades_remaining > 0:
                atr_mult = 3.0  # Even larger SL in recovery mode (was 1.5)
                logging.info(f"🔄 RECOVERY MODE: Using ATR×3.0 (safer SL) - {self.recovery_trades_remaining} attempts left")
            a_scaled = a * max(0.000001, atr_mult)
            sl = last - a_scaled if side == "buy" else last + a_scaled
            tp_distance = a_scaled * float(TP_MULTIPLIER)
            tp = last + tp_distance if side == "buy" else last - tp_distance
        
        # v1.7: Minimum profit filter - skip if potential profit < MIN_PROFIT_PCT
        profit_pct = abs(tp - last) / last
        if profit_pct < MIN_PROFIT_PCT:
            logging.info(f"PROFIT filter: potential profit {profit_pct*100:.3f}% < {MIN_PROFIT_PCT*100:.2f}% for {sym} -> skip")
            db_log("profit_filter_skip", sym, side, 0.0, last, tp, sl, 0.0, {"profit_pct": profit_pct, "min_required": MIN_PROFIT_PCT})
            return

        # V1.6.4: Compute signal quality for dynamic sizing
        signal_quality = self.compute_signal_quality(sym, side, last, a)
        
        # v2.0.1: Per-symbol signal quality threshold (stricter for weak performers)
        min_quality_threshold = _symbol_signal_scores.get(sym, MIN_SIGNAL_QUALITY)
        
        # v1.9.4: Reject weak signals (quality < threshold)
        if signal_quality < min_quality_threshold:
            threshold_info = f"{min_quality_threshold:.2f}" + (f" (symbol override from {MIN_SIGNAL_QUALITY:.2f})" if sym in _symbol_signal_scores else "")
            logging.info(f"QUALITY filter: signal quality {signal_quality:.2f} < {threshold_info} for {sym} {side} -> REJECT")
            db_log("quality_filter_skip", sym, side, 0.0, last, tp, sl, 0.0, {
                "quality": signal_quality, 
                "min_required": min_quality_threshold,
                "default_min": MIN_SIGNAL_QUALITY,
                "has_override": sym in _symbol_signal_scores
            })
            return
        
        equity, _ = self.ex.fetch_balance_usd()
        
        # TESTNET FIX: Use SESSION_BUDGET as fallback if equity is suspiciously low
        if USE_TESTNET and equity > 0 and equity < 10:
            equity = SESSION_BUDGET_USD
            
        base_equity = equity if equity > 0 else SESSION_BUDGET_USD
        size = self.compute_size(sym, last, sl, base_equity, signal_quality)
        if size <= 0:
            return
        
        # ========== v3.0: DYNAMIC POSITION SIZING BASED ON WIN RATE ==========
        win_rate_multiplier = self.get_position_size_multiplier(sym)
        if win_rate_multiplier != 1.0:
            win_rate = self.get_win_rate(sym, last_n=20)
            old_size = size
            r = self.ex.rules.get(sym, MarketRule())
            step = max(r.step, r.precisionAmt)
            size = round_step(max(size * win_rate_multiplier, r.minAmt or step), step, r.forceInt)
            logging.info(f"🎯 WIN RATE SIZING {sym}: {win_rate*100:.1f}% WR → multiplier {win_rate_multiplier:.2f}x → size {old_size:.4f} → {size:.4f}")
            db_log("win_rate_sizing", sym, side, size, last, 0, 0, 0.0, {
                "win_rate": win_rate, 
                "multiplier": win_rate_multiplier, 
                "original_size": old_size,
                "adjusted_size": size
            })
        # ========== END v3.0: DYNAMIC POSITION SIZING ==========
        
        # V1.6.4: Log signal quality and sizing decision
        cs = self.ex.rules.get(sym, MarketRule()).contractSize or 1.0
        notional = size * last * cs
        logging.info(f"📊 SIGNAL QUALITY {sym}: score={signal_quality:.2f}, size=${notional:.2f} (base={PER_TRADE_MAX_USD})")
        db_log("signal_quality", sym, side, size, last, tp, sl, 0.0, {
            "quality": signal_quality, 
            "notional": notional,
            "atr": a,
            "profit_pct_target": profit_pct
        })

        # V1: soft sizing reduction after consecutive losses
        try:
            if self.streak_losses > 0 and SOFT_SIZE_REDUCTION_PCT > 0:
                r = self.ex.rules.get(sym, MarketRule())
                step = max(r.step, r.precisionAmt)
                factor = max(float(MIN_SIZE_FACTOR), 1.0 - float(SOFT_SIZE_REDUCTION_PCT) * float(self.streak_losses))
                if factor < 1.0:
                    old_size = size
                    size = round_step(max(size * factor, r.minAmt or step), step, r.forceInt)
                    logging.info(f"SOFT size reduction {sym}: {old_size:.8f} -> {size:.8f} (streak_losses={self.streak_losses}, factor={factor:.3f})")
                    db_log("soft_size", sym, side, size, last, tp, sl, 0.0, {"from": old_size, "factor": factor, "streak": self.streak_losses})
        except Exception:
            pass

        # ------- SESSION BUDGET ENFORCEMENT -------
        if SESSION_BUDGET_ENF:
            cs = self.ex.rules.get(sym, MarketRule()).contractSize or 1.0
            new_notional = size * last * cs
            open_notional = 0.0
            try:
                open_notional = self.ex.open_notional_usd()
            except Exception:
                open_notional = 0.0
            remaining = max(0.0, SESSION_BUDGET_USD - open_notional)
            if remaining <= 0.0:
                logging.info(f"BUDGET guard: open_notional≈{open_notional:.2f} USD ≥ session_budget={SESSION_BUDGET_USD:.2f} — skip {sym}.")
                db_log("budget_skip", sym, side, 0.0, last, tp, sl, 0.0, {"open_notional": open_notional})
                return
            if new_notional > remaining:
                r = self.ex.rules.get(sym, MarketRule())
                clamped = remaining / max(1e-9, last * cs)
                clamped = round_step(max(clamped, r.minAmt or r.step), r.step, r.forceInt)
                if clamped <= 0 or clamped < (r.minAmt or r.step):
                    logging.info(f"BUDGET guard: remaining={remaining:.2f} USD too small for {sym} (min step {r.step}); skip.")
                    db_log("budget_skip", sym, side, 0.0, last, tp, sl, 0.0, {"remaining": remaining})
                    return
                
                # v2.0.1: CRITICAL - After rounding, verify notional doesn't exceed budget
                # For BTC with step=1, round_step can increase size from 0.004 to 1.0 (250x!)
                clamped_notional = clamped * last * cs
                if clamped_notional > remaining * 1.1:  # Allow 10% margin for rounding
                    logging.info(f"BUDGET guard: {sym} minimum size {clamped} × ${last:.2f} = ${clamped_notional:.2f} exceeds remaining ${remaining:.2f} (after rounding to step={r.step}); skip.")
                    db_log("budget_skip", sym, side, 0.0, last, tp, sl, 0.0, {
                        "remaining": remaining,
                        "min_size": clamped,
                        "min_notional": clamped_notional,
                        "step": r.step,
                        "reason": "min_size_too_large_after_rounding"
                    })
                    return
                
                if clamped < size:
                    logging.info(f"BUDGET clamp {sym}: {size:.8f} -> {clamped:.8f} (remaining {remaining:.2f} USD)")
                    db_log("budget_clamp", sym, side, clamped, last, tp, sl, 0.0,
                           {"from": size, "remaining": remaining, "open_notional": open_notional})
                    size = clamped
        # ------------------------------------------

        # v1.9.3: PRE-TRADE VERIFICATION - Check if we already have this position on exchange
        # v1.9.9: Added timeout retry protection
        exchange_positions = []
        max_retries = 2
        for attempt in range(max_retries):
            try:
                exchange_positions = self.ex.x.fetch_positions([sym])
                break
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Pre-trade positions timeout for {sym}, retry {attempt+1}/{max_retries}")
                    time.sleep(0.5)
                    continue
                else:
                    logging.error(f"❌ Pre-trade positions timeout for {sym} after {max_retries} attempts")
                    exchange_positions = []
            except Exception as e:
                logging.error(f"Pre-trade fetch_positions failed for {sym}: {e}")
                exchange_positions = []
                break
        
        try:
            for pos in exchange_positions or []:
                pos_sym = pos.get('symbol')
                pos_side = normalize_side(pos.get('side', ''))
                pos_contracts = abs(float(pos.get('contracts') or pos.get('amount') or 0))
                
                if pos_sym == sym and pos_contracts > 0:
                    # Found existing position on exchange for this symbol
                    bot_has_it = any(op.symbol == sym for op in self.open.values())
                    
                    if not bot_has_it:
                        # CRITICAL: Exchange has position but bot doesn't know about it!
                        logging.error(f"🚨 SYNC ERROR: Exchange has {pos_side} {pos_contracts} {sym} but bot memory has NOTHING!")
                        logging.error(f"   Refusing to open new {side} {size} {sym} - would cause position conflict!")
                        logging.error(f"   ACTION REQUIRED: Restart bot to re-adopt exchange positions")
                        db_log("sync_error_pre_trade", sym, side, size, last, tp, sl, 0.0, {
                            "exchange_side": pos_side,
                            "exchange_size": pos_contracts,
                            "bot_has_position": False,
                            "attempted_side": side,
                            "attempted_size": size
                        })
                        return  # ABORT TRADE
                    
                    # Bot knows about it - verify size matches
                    bot_pos = next((op for op in self.open.values() if op.symbol == sym), None)
                    if bot_pos:
                        size_diff = abs(pos_contracts - bot_pos.size)
                        if size_diff > 0.01:  # Tolerance for rounding
                            logging.warning(f"⚠️ SIZE MISMATCH {sym}: Exchange={pos_contracts}, Bot={bot_pos.size} (diff={size_diff})")
                            logging.warning(f"   Updating bot memory to match exchange...")
                            bot_pos.size = pos_contracts  # Sync to exchange
                            db_log("sync_size_correction", sym, bot_pos.side, pos_contracts, last, 0, 0, 0.0, {
                                "old_bot_size": bot_pos.size,
                                "exchange_size": pos_contracts,
                                "diff": size_diff
                            })
        except Exception as e:
            logging.warning(f"Pre-trade verification failed for {sym}: {e}")

        # v1.9.9: PRE-ENTRY SLIPPAGE CHECK - prevent bad fills like ATOM +0.235%
        try:
            ticker = None
            max_retries = 2
            for attempt in range(max_retries):
                try:
                    ticker = self.ex.x.fetch_ticker(sym)
                    break
                except ccxt.RequestTimeout:
                    if attempt < max_retries - 1:
                        time.sleep(0.3)
                        continue
                    else:
                        ticker = None
            
            if ticker:
                bid = ticker.get('bid', last)
                ask = ticker.get('ask', last)
                
                # Calculate expected slippage
                expected_fill = ask if side == "buy" else bid
                expected_slippage_pct = abs((expected_fill - last) / last)
                
                if expected_slippage_pct > MAX_SLIPPAGE_PCT:
                    logging.info(f"⛔ SLIPPAGE FILTER {sym}: Expected {expected_slippage_pct*100:.3f}% > {MAX_SLIPPAGE_PCT*100:.3f}% limit - SKIP")
                    db_log("slippage_filter", sym, side, size, last, tp, sl, 0.0, {
                        "bid": bid, "ask": ask, "expected_slippage": expected_slippage_pct, "max_allowed": MAX_SLIPPAGE_PCT
                    })
                    return
        except Exception as e:
            logging.debug(f"Slippage pre-check failed for {sym}: {e}")

        order = None
        try:
            order = self.ex.create_market(sym, side, size)
        except Exception as e:
            msg = str(e).lower()
            if "amount" in msg and "minimum" in msg:
                r = self.ex.rules.get(sym, MarketRule())
                size = max(size, r.step, r.minAmt)
                size = round_step(size, r.step, r.forceInt)
                try:
                    order = self.ex.create_market(sym, side, size)
                except Exception as e2:
                    logging.error(f"Entry failed {sym}: {e2}")
                    db_log("entry_failed", sym, side, size, last, tp, sl, 0.0, {"err": str(e2)})
                    return
            else:
                logging.error(f"Entry failed {sym}: {e}")
                db_log("entry_failed", sym, side, size, last, tp, sl, 0.0, {"err": str(e)})
                return

        # v1.9.0 CRITICAL FIX: Use fill price AND filled amount from order response
        fill_price, filled_amount = self.ex.get_fill_info(sym, order, last)
        
        # v1.9.0: Verify we got a fill, use filled_amount if available
        actual_size = filled_amount if filled_amount > 0 else size
        
        if abs(fill_price - last) > last * 0.001:  # Log if slippage > 0.1%
            slippage_pct = ((fill_price - last) / last) * 100
            logging.info(f"⚠️ SLIPPAGE {sym}: ticker={last:.6f}, fill={fill_price:.6f} ({slippage_pct:+.3f}%)")
        
        if abs(actual_size - size) > size * 0.05:  # Log if partial fill > 5%
            fill_pct = (actual_size / size) * 100
            logging.warning(f"⚠️ PARTIAL FILL {sym}: requested={size:.4f}, filled={actual_size:.4f} ({fill_pct:.1f}%)")
        
        # v1.9.0: Recalculate TP/SL based on actual fill price
        if USE_FIXED_TARGETS:
            sl = fill_price - (fill_price * FIXED_SL_PCT) if side == "buy" else fill_price + (fill_price * FIXED_SL_PCT)
            tp = fill_price + (fill_price * FIXED_TP_PCT) if side == "buy" else fill_price - (fill_price * FIXED_TP_PCT)
        else:
            a_scaled = a * max(0.000001, float(ATR_MULTIPLIER))
            sl = fill_price - a_scaled if side == "buy" else fill_price + a_scaled
            tp_distance = a_scaled * float(TP_MULTIPLIER)
            tp = fill_price + tp_distance if side == "buy" else fill_price - tp_distance
        
        # v1.9.0: Recalculate TP1 based on fill price
        if USE_LAYERED_TP:
            tp1 = fill_price + (fill_price * TP1_DISTANCE_PCT) if side == "buy" else fill_price - (fill_price * TP1_DISTANCE_PCT)
        
        # log entry order (if returned) for later auditing
        try:
            db_log("entry_order", sym, side, actual_size, fill_price, tp, sl, 0.0, {
                "order": str(order), 
                "ticker_last": last, 
                "slippage": fill_price - last,
                "requested_size": size,
                "filled_size": actual_size
            })
        except Exception:
            pass

        native_ok = False
        native_tp_id = ""
        native_sl_id = ""
        emergency_sl = None  # v1.8.1: Wide SL for emergency protection
        
        # v1.8.1: Always place emergency SL on exchange (even in algo mode)
        # This protects against bot crashes - bot manages tight SL, exchange has wide backup
        # v1.8.3 FIX: Don't set native_ok=True in algo mode (prevents algorithmic management)
        if BRACKET_MODE.lower() == "algo":
            native_sl_id = self._place_initial_algo_sl(sym, side, actual_size, fill_price, sl, last_price=last)
        
        elif BRACKET_MODE.lower() in ("native", "exchange"):
            try:
                # v1.9.0: Capture order IDs from native bracket placement
                native_ok, native_tp_id, native_sl_id = self.ex.try_native_brackets(sym, side, actual_size, tp, sl)
                if native_ok:
                    logging.info(f"BRACKETS placed on exchange {sym}: TP={tp} (ID: {native_tp_id}), SL={sl} (ID: {native_sl_id})")
                    db_log("bracket_place", sym, side, actual_size, fill_price, tp, sl, 0.0, {"native": True, "tp_id": native_tp_id, "sl_id": native_sl_id})
            except Exception as e:
                logging.error(f"BRACKET failed {sym}: {e}")
                native_ok = False

        # If brackets not native, still log the attempt for audit
        if not native_ok and BRACKET_MODE.lower() not in ("algo",):
            try:
                db_log("bracket_place", sym, side, size, fill_price, tp, sl, 0.0, {"native": False})
            except Exception:
                pass

        oid = self.next_id; self.next_id += 1
        # v1.9.0 CRITICAL FIX: Use fill_price for entry, store native order IDs
        self.open[oid] = OpenPos(
            symbol=sym, side=side, entry=fill_price, size=actual_size, tp=tp, sl=sl, native_brackets=native_ok,
            tp1=tp1, initial_size=actual_size, peak_price=fill_price,  # v1.8: Store TP1 level and initial size
            native_tp_id=native_tp_id, native_sl_id=native_sl_id  # v1.9.0: Track native order IDs
        )
        
        # v2.0: INCREMENT DAILY COUNTER and update last trade time (prevent overtrading)
        self.symbol_trade_count_daily[sym] = self.symbol_trade_count_daily.get(sym, 0) + 1
        self.last_trade_time = time.time()
        
        logging.info(f"OPEN {side} {actual_size} {sym} @{fill_price:.6f} (tp1 {tp1 if tp1 > 0 else 'N/A'}, tp {tp}, sl {sl}) id={oid}{' [native ✓]' if native_ok else ''} [daily count: {self.symbol_trade_count_daily[sym]}/{getenv_int('MAX_TRADES_PER_SYMBOL_DAILY', 10)}]")
        db_log("open", sym, side, size, fill_price, tp, sl, 0.0, {"native_brackets": native_ok, "tp1": tp1, "ticker_last": last, "daily_count": self.symbol_trade_count_daily[sym]})

    def reduce_any(self, pid: int, frac: float) -> None:
        op = self.open.get(pid)
        if not op: return
        qty = op.size * max(0.0, min(1.0, frac))
        if qty <= 0: return
        try:
            opp = "sell" if op.side == "buy" else "buy"
            self.ex.create_reduce_market(op.symbol, opp, qty)
            op.size -= qty
            logging.info(f"PARTIAL close {op.symbol}: reduced {qty:.8f}/{(qty/frac if frac>0 else 0):.8f}")
            db_log("partial", op.symbol, op.side, qty, 0.0, op.tp, op.sl, 0.0, {})
        except Exception as e:
            logging.warning(f"Partial reduce failed for {op.symbol}: {e}")

    def _try_open_adaptive(self, sym: str) -> None:
        """v3.3: Open position using Adaptive Universe system with mandatory per-symbol filters"""
        
        # ═══════════════════════════════════════════════════════════════════════════
        # V3.3 CRITICAL FIX #1: Enforce per-symbol filters BEFORE adaptive processing
        # Without this, adaptive mode bypasses all v3.0 safety filters!
        # ═══════════════════════════════════════════════════════════════════════════
        
        # 1. Check trading hours
        if hasattr(self, 'is_symbol_trading_hour') and not self.is_symbol_trading_hour(sym):
            logging.debug(f"⏰ ADAPTIVE BLOCKED {sym}: Outside allowed trading hours")
            return
        
        # 2. Check daily trade limit
        if hasattr(self, 'check_symbol_daily_limit') and not self.check_symbol_daily_limit(sym):
            logging.debug(f"📊 ADAPTIVE BLOCKED {sym}: Daily trade limit reached")
            return
        
        # 3. Check volume requirement
        if hasattr(self, 'check_symbol_volume_requirement') and not self.check_symbol_volume_requirement(sym):
            logging.debug(f"📉 ADAPTIVE BLOCKED {sym}: Volume requirement not met")
            return
        
        # Get symbol config
        sym_cfg = get_symbol_config(sym)
        
        if not sym_cfg.enabled:
            logging.debug(f"{sym} is disabled (low win rate)")
            return
        
        # Refresh adaptive capital periodically from live equity
        self.maybe_refresh_adaptive_capital()

        # Check if can open
        can_open, reason = self.adaptive.capital_allocator.can_open_position(sym, sym_cfg)
        if not can_open:
            _now_blk = time.time()
            if not hasattr(self, "_last_alloc_block_log"):
                self._last_alloc_block_log = {}
            _last_blk = self._last_alloc_block_log.get(reason, 0.0)
            if _now_blk - _last_blk >= 300.0:
                self._last_alloc_block_log[reason] = _now_blk
                if len(self.open) < MAX_OPEN_POSITIONS and "Max positions" in reason:
                    logging.warning(
                        f"⚠️ ADAPTIVE ALLOCATOR BLOCK ({sym}): {reason} "
                        f"(tracked open={len(self.open)}, allocator={list(self.adaptive.capital_allocator.positions.keys())})"
                    )
                else:
                    logging.info(f"ℹ️ ADAPTIVE BLOCK ({sym}): {reason}")
            else:
                logging.debug(f"Cannot open {sym}: {reason}")
            return
        
        # feat/v20-fees-and-donchian-1h: Optional 1h Donchian(20) + BTC trend + ATR engine
        if SIGNAL_ENGINE == "donchian_1h_btc":
            last = self.ex.fetch_last_price(sym)
            if last is None or last <= 0:
                return
            btc_bars = self.fetch_ohlcv_1h(DONCHIAN_BTC_SYMBOL, limit=80)
            btc_trend = evaluate_btc_trend_1h(btc_bars)
            if btc_trend is None:
                return
            if DONCHIAN_BTC_D1_REGIME_FILTER:
                btc_d1_regime = self.get_btc_d1_regime()
                if btc_d1_regime is None or btc_d1_regime != btc_trend:
                    logging.debug(
                        f"⛔ DONCHIAN-1H D1 REGIME FILTER {sym}: blocked "
                        f"(btc_1h={btc_trend}, btc_d1={btc_d1_regime})"
                    )
                    return
            sym_bars = btc_bars if sym == DONCHIAN_BTC_SYMBOL else self.fetch_ohlcv_1h(sym, limit=80)
            sig = evaluate_donchian_1h_signal(sym_bars, btc_trend)
            if sig is None:
                return
            if not hasattr(self, "_donchian_last_bar_ts"):
                self._donchian_last_bar_ts = {}
            if self._donchian_last_bar_ts.get(sym) == sig["bar_ts"]:
                return

            # Spread guard
            try:
                ticker = self.ex.x.fetch_ticker(sym)
                if ticker and ticker.get("bid") and ticker.get("ask"):
                    mid = (ticker["bid"] + ticker["ask"]) / 2
                    if mid > 0 and ((ticker["ask"] - ticker["bid"]) / mid) > sym_cfg.spread_max_pct:
                        return
            except Exception:
                pass

            side = sig["side"]
            sl_pct = sig["sl_pct"]
            tp1_pct = sig["tp1_pct"]
            tp_pct = sig["tp_pct"]
            trail_gap_pct = sig["trail_gap_pct"]

            alloc = self.adaptive.capital_allocator
            target_notional = min(
                DONCHIAN_TRADE_NOTIONAL_USD,
                alloc.available_capital,
                max(DONCHIAN_TRADE_NOTIONAL_USD, alloc.total_capital * 0.35),
            )
            if target_notional < max(30.0, sym_cfg.min_notional * 0.5):
                return

            sl = last * (1.0 - sl_pct) if side == "buy" else last * (1.0 + sl_pct)
            tp1 = (last * (1.0 + tp1_pct) if side == "buy" else last * (1.0 - tp1_pct)) if USE_LAYERED_TP else 0.0
            tp = last * (1.0 + tp_pct) if side == "buy" else last * (1.0 - tp_pct)

            r = self.ex.rules.get(sym, MarketRule())
            cs = r.contractSize or 1.0
            size = round_step(max(target_notional / (last * cs), r.minAmt or r.step), r.step, r.forceInt)
            if size <= 0:
                return

            logging.info(
                f"🚀 DONCHIAN-1H TRADE {sym} ({sym_cfg.symbol_class}): {side.upper()} "
                f"{target_notional:.0f} USD | BTC={btc_trend} | SL={sl_pct*100:.2f}% TP1={tp1_pct*100:.2f}% "
                f"TP={tp_pct*100:.2f}% Trail={trail_gap_pct*100:.2f}%"
            )

            order = None
            try:
                order = self.ex.create_market(sym, side, size)
            except Exception as e:
                logging.error(f"❌ DONCHIAN-1H ORDER FAILED {sym}: {e}")
                return
            if not order:
                return

            fill_price, filled_amount = self.ex.get_fill_info(sym, order, last)
            actual_size = filled_amount if filled_amount > 0 else size
            if actual_size <= 0:
                return

            sl = fill_price * (1.0 - sl_pct) if side == "buy" else fill_price * (1.0 + sl_pct)
            tp1 = (fill_price * (1.0 + tp1_pct) if side == "buy" else fill_price * (1.0 - tp1_pct)) if USE_LAYERED_TP else 0.0
            tp = fill_price * (1.0 + tp_pct) if side == "buy" else fill_price * (1.0 - tp_pct)

            # Place brackets / emergency SL on exchange (exact same safety net as adaptive path)
            native_ok = False
            native_tp_id = ""
            native_sl_id = ""
            if BRACKET_MODE.lower() == "algo":
                native_sl_id = self._place_initial_algo_sl(sym, side, actual_size, fill_price, sl, last_price=last)
            elif BRACKET_MODE.lower() in ("native", "exchange"):
                try:
                    native_ok, native_tp_id, native_sl_id = self.ex.try_native_brackets(sym, side, actual_size, tp, sl)
                except Exception as e:
                    logging.warning(f"⚠️ DONCHIAN-1H native brackets failed {sym}: {e}")

            oid = self.next_id
            self.next_id += 1
            self.open[oid] = OpenPos(
                symbol=sym, side=side, entry=fill_price, size=actual_size,
                tp=tp, sl=sl, native_brackets=native_ok, tp1=tp1,
                peak_price=fill_price, initial_size=actual_size,
                native_tp_id=native_tp_id, native_sl_id=native_sl_id,
                trail_gap_pct=trail_gap_pct,
            )
            self._donchian_last_bar_ts[sym] = sig["bar_ts"]
            self.adaptive.record_trade_open(sym, target_notional, sym_cfg.symbol_class)
            self.symbol_trade_count_daily[sym] = self.symbol_trade_count_daily.get(sym, 0) + 1
            self.last_trade_time = time.time()
            db_log("open_adaptive", sym, side, actual_size, fill_price, tp, sl, 0.0, {
                "engine": "donchian_1h_btc",
                "btc_trend": btc_trend,
                "notional": target_notional,
                "atr": sig["atr"],
                "sl_pct": sl_pct,
                "tp1_pct": tp1_pct,
                "tp_pct": tp_pct,
                "trail_gap_pct": trail_gap_pct,
                "bar_ts": sig["bar_ts"],
            })
            return

        # Fetch market data
        ohlc = self.fetch_ohlcv(sym, 60)
        if len(ohlc) < 50:
            return
        
        last = self.ex.fetch_last_price(sym)
        if last is None:
            return
        
        # Calculate indicators
        closes = [c["close"] for c in ohlc]
        ema_short = ema(closes, 20)
        ema_long = ema(closes, 50)
        rsi_values = rsi(closes, 14)
        atr_value = self.est_atr(sym)
        
        # Get ticker for spread check
        try:
            ticker = self.ex.x.fetch_ticker(sym)
        except Exception:
            ticker = {'last': last}
        
        # 4. Check spread (nie wchodź przy szerokim spreadzie)
        if ticker.get('bid') and ticker.get('ask'):
            mid = (ticker['bid'] + ticker['ask']) / 2
            if mid > 0:
                spread_pct = (ticker['ask'] - ticker['bid']) / mid
                if spread_pct > sym_cfg.spread_max_pct:
                    logging.info(f"📏 ADAPTIVE BLOCKED {sym}: Spread {spread_pct*100:.3f}% > max {sym_cfg.spread_max_pct*100:.2f}%")
                    return
        
        # 5. Check trend hard block (nie wchodź pod silny trend)
        if TREND_HARD_BLOCK_PCT > 0:
            try:
                bars = self.fetch_ohlcv(sym, limit=10)
                if len(bars) >= 2:
                    recent_change = abs(bars[-1]['close'] - bars[-2]['close']) / bars[-2]['close']
                    if recent_change > TREND_HARD_BLOCK_PCT:
                        logging.debug(f"📈 ADAPTIVE BLOCKED {sym}: Trend too strong ({recent_change*100:.2f}% > {TREND_HARD_BLOCK_PCT*100:.2f}%)")
                        return
            except Exception:
                pass
        
        # 6. Cost-based profitability filter (nie otwieraj jeśli koszty > 30% zysku)
        try:
            if ticker and last:
                # Estimate position size
                estimated_notional = min(PER_TRADE_MAX_USD, MIN_POSITION_SIZE_USD * 2)
                
                # Estimate costs
                taker_fee_rate = 0.001  # 0.1% (2x 0.05%)
                estimated_fees = estimated_notional * taker_fee_rate
                estimated_funding = estimated_notional * 0.0001 * 8  # ~8h hold, 0.01%/h
                total_estimated_cost = estimated_fees + estimated_funding
                
                # Estimate profit (TP1 partial)
                estimated_profit = estimated_notional * TP1_DISTANCE_PCT * TP1_CLOSE_FRACTION
                
                # Check profitability
                if total_estimated_cost > estimated_profit * 0.30:
                    logging.debug(f"💰 ADAPTIVE BLOCKED {sym}: Cost/profit ratio too high "
                                 f"(cost=${total_estimated_cost:.3f} > 30% of profit=${estimated_profit:.3f})")
                    return
        except Exception:
            pass
        
        # Process signal through adaptive system
        side = self.adaptive.process_symbol(
            symbol=sym,
            ohlcv=ohlc,
            ticker=ticker,
            ema_short=ema_short,
            ema_long=ema_long,
            rsi_values=rsi_values,
            atr_value=atr_value,
        )
        
        if side is None:
            return
        
        # Get trade parameters from adaptive system
        # fix/critical-v20 (001): request ONLY this symbol's signal. Previously
        # get_next_trade() returned the best queued signal of ANY symbol, and the
        # order below was placed on 'sym' in 'side' direction with the other
        # symbol's SL/TP/notional.
        trade = self.adaptive.get_next_trade(symbol=sym)
        if trade is None:
            return
        if trade.get('symbol') != sym or trade.get('side') != side:
            logging.warning(f"⚠️ ADAPTIVE SKIP {sym}: signal mismatch "
                            f"(trade={trade.get('symbol')} {trade.get('side')}, current={sym} {side})")
            return
        
        # Use per-symbol TP/SL
        sl_pct = trade['sl_pct']
        tp_pct = trade['tp_pct']
        tp1_pct = trade['tp1_pct']
        
        # Calculate prices
        sl_dist = last * sl_pct
        sl = last - sl_dist if side == "buy" else last + sl_dist
        
        tp1 = 0.0
        if USE_LAYERED_TP:
            tp1_dist = last * tp1_pct
            tp1 = last + tp1_dist if side == "buy" else last - tp1_dist
        
        tp_dist = last * tp_pct
        tp = last + tp_dist if side == "buy" else last - tp_dist
        
        # Calculate size based on notional
        r = self.ex.rules.get(sym, MarketRule())
        cs = r.contractSize or 1.0
        size = trade['notional'] / (last * cs)
        size = round_step(max(size, r.minAmt or r.step), r.step, r.forceInt)
        
        logging.info(f"📊 ADAPTIVE TRADE {sym} ({trade['symbol_class']}): "
                    f"${trade['notional']:.0f} @ {trade['leverage']:.1f}x | "
                    f"TP={tp_pct*100:.1f}% SL={sl_pct*100:.1f}% | Score={trade['score']:.0f}")
        
        # Execute order
        order = None
        try:
            order = self.ex.create_market(sym, side, size)
        except Exception as e:
            logging.error(f"Entry failed {sym}: {e}")
            return
        
        # Get fill info
        fill_price, filled_amount = self.ex.get_fill_info(sym, order, last)
        actual_size = filled_amount if filled_amount > 0 else size
        
        # Recalculate TP/SL based on fill price
        sl = fill_price - (fill_price * sl_pct) if side == "buy" else fill_price + (fill_price * sl_pct)
        tp = fill_price + (fill_price * tp_pct) if side == "buy" else fill_price - (fill_price * tp_pct)
        if USE_LAYERED_TP:
            tp1 = fill_price + (fill_price * tp1_pct) if side == "buy" else fill_price - (fill_price * tp1_pct)
        
        # Place brackets
        native_ok = False
        native_tp_id = ""
        native_sl_id = ""
        
        if BRACKET_MODE.lower() == "algo":
            native_sl_id = self._place_initial_algo_sl(sym, side, actual_size, fill_price, sl, last_price=last)
        elif BRACKET_MODE.lower() in ("native", "exchange"):
            try:
                native_ok, native_tp_id, native_sl_id = self.ex.try_native_brackets(sym, side, actual_size, tp, sl)
            except Exception:
                pass
        
        # Record position
        oid = self.next_id
        self.next_id += 1
        
        self.open[oid] = OpenPos(
            symbol=sym, side=side, entry=fill_price, size=actual_size, 
            tp=tp, sl=sl, native_brackets=native_ok,
            tp1=tp1, initial_size=actual_size, 
            # v2.1.9 CRITICAL: Initialize peak at entry for both LONG and SHORT
            # For LONG: peak tracks upward (starts at entry, goes up)
            # For SHORT: peak tracks downward (starts at entry, goes down)
            peak_price=fill_price,
            native_tp_id=native_tp_id, native_sl_id=native_sl_id
        )
        
        # Record in adaptive system
        self.adaptive.record_trade_open(sym, trade['notional'], trade['symbol_class'])
        
        # Update counters
        self.symbol_trade_count_daily[sym] = self.symbol_trade_count_daily.get(sym, 0) + 1
        self.last_trade_time = time.time()
        
        logging.info(f"✅ OPEN {side} {actual_size:.4f} {sym} @{fill_price:.6f} "
                    f"(tp1={tp1:.4f}, tp={tp:.4f}, sl={sl:.4f}) id={oid}")
        
        db_log("open_adaptive", sym, side, actual_size, fill_price, tp, sl, 0.0, {
            "native_brackets": native_ok,
            "tp1": tp1,
            "signal_score": trade['score'],
            "symbol_class": trade['symbol_class'],
            "notional": trade['notional'],
            "leverage": trade['leverage'],
        })

    def close_all(self, pid: int) -> None:
        op = self.open.get(pid)
        if not op: return
        try:
            # v2.1.9 + fix/leftover: Check live exchange size and close the ENTIRE position on exchange
            close_size = op.size
            try:
                ex_positions = self.ex.x.fetch_positions([op.symbol])
                exchange_size = 0.0
                for p in ex_positions or []:
                    if p.get('symbol') == op.symbol:
                        sz = abs(float(p.get('contracts') or p.get('amount') or 0) or 0.0)
                        if sz > 1e-8:
                            exchange_size = sz
                            break
                if exchange_size <= 1e-8:
                    logging.info(f"⚠️ SKIP CLOSE {op.symbol}: position already closed on exchange (likely by SL/TP)")
                    # Position closed by exchange - let reconciliation handle cleanup
                    return
                if abs(exchange_size - op.size) > 1e-9:
                    logging.info(f"📐 CLOSE {op.symbol}: using live exchange size {exchange_size} (tracked {op.size})")
                close_size = exchange_size
            except Exception as check_err:
                logging.debug(f"Position check failed for {op.symbol}: {check_err} - proceeding with close attempt")
            
            last = self.ex.fetch_last_price(op.symbol) or op.entry
            cs = self.ex.rules.get(op.symbol, MarketRule()).contractSize or 1.0
            # v1.8.9: Use consistent PnL calculation
            pnl = calculate_pnl(op.entry, last, close_size, op.side, cs)
            opp = "sell" if op.side == "buy" else "buy"
            # v3.5: Use force_market=True for timeouts (guaranteed execution)
            order = self.ex.create_reduce_market(op.symbol, opp, close_size, force_market=True)
            if order is None:
                logging.error(f"❌ CLOSE FAILED {op.symbol}: Order returned None (check create_reduce errors above)")
                return  # Don't remove from memory if order failed!
            
            is_remnant = bool(getattr(op, "is_remnant", False))
            logging.info(f"CLOSE detected for {op.symbol}, id={pid}" + (" [remnant]" if is_remnant else ""))
            _close_costs = self.fetch_recent_trade_costs(
                op.symbol, op.opened_at, expected_notional=abs(close_size * last * cs), sides=2
            )
            _net_pnl = pnl - _close_costs["fee"] + _close_costs["funding"]
            db_log("close", op.symbol, op.side, close_size, last, op.tp, op.sl, pnl, {
                "is_remnant": is_remnant,
                "gross_pnl": pnl,
                "fee": _close_costs["fee"],
                "funding": _close_costs["funding"],
                "net_pnl": _net_pnl,
                "fee_source": _close_costs["fee_source"],
                "fills_count": _close_costs["fills_count"],
            })
            if not is_remnant:
                # V1: record per-symbol stats
                try:
                    ss = self.symbol_stats.get(op.symbol)
                    if ss is not None:
                        ss.record_trade(pnl)
                except Exception:
                    pass
                
                # v2.0: COOLDOWN BUG FIX - record close time to enforce cooldown!
                self.symbol_last_close_time[op.symbol] = time.time()
                logging.info(f"⏰ COOLDOWN SET {op.symbol}: {SYMBOL_COOLDOWN_SEC}s (will unblock at {time.strftime('%H:%M:%S', time.localtime(time.time() + SYMBOL_COOLDOWN_SEC))})")
            else:
                logging.info(f"🧹 REMNANT CLOSED {op.symbol}: daily trade limit and cooldown unchanged")
            
            # v2.0: Record in adaptive system (for remnants, only if actually allocated)
            if self.adaptive and ADAPTIVE_MODULE_AVAILABLE:
                if (not is_remnant) or (op.symbol in self.adaptive.capital_allocator.positions):
                    is_be_scratch = self._is_breakeven_scratch_exit(op, pnl, notional=abs(close_size * last * cs))
                    is_win = pnl > 0.001
                    try:
                        self.adaptive.record_trade_close(op.symbol, pnl, is_win, is_breakeven=is_be_scratch)
                    except TypeError:
                        self.adaptive.record_trade_close(op.symbol, pnl, is_win)
            
            # F3/F4: Cancel tracked native SL on full close and clear native_sl_id
            self._cancel_native_sl(op, reason="close_all")
            # v1.9.2: Only remove from memory if close succeeded
            self.open.pop(pid, None)
        except Exception as e:
            logging.error(f"Close failed {op.symbol}: {e}")

    def bracket_watchdog(self, pid: int, op: OpenPos) -> None:
        if not op.native_brackets or BRACKET_MODE.lower() not in ("native", "exchange"):
            return
        cnt = self.ex.count_reduce_only_triggers(op.symbol)
        if cnt < 1:
            # v1.3: Throttle watchdog logs (log only once per 60s per symbol to avoid spam)
            now = time.time()
            should_log = (now - self._last_watchdog_log_ts) > 60
            
            try:
                ok = self.ex.try_native_brackets(op.symbol, op.side, op.size, op.tp, op.sl)
                if ok:
                    if should_log:
                        logging.warning(f"Bracket watchdog: re-armed {op.symbol}")
                        self._last_watchdog_log_ts = now
                    db_log("watchdog_rearm", op.symbol, op.side, op.size, 0.0, op.tp, op.sl, 0.0, {})
            except Exception as e:
                logging.warning(f"Bracket watchdog failed {op.symbol}: {e}")

    def manage(self) -> None:
        # F7: Clean up any previously failed old_sl_id cancellations
        self.retry_pending_sl_cancels()
        # v2.0: Update market regime (based on BTC)
        if self.adaptive and ADAPTIVE_MODULE_AVAILABLE:
            try:
                btc_ohlc = self.fetch_ohlcv('BTC/USD:USD', 30)
                if len(btc_ohlc) > 20:
                    closes = [c['close'] for c in btc_ohlc]
                    last = closes[-1]
                    atr_val = atr(btc_ohlc, 14)
                    vol = atr_val / last if last > 0 else 0.01
                    
                    e20 = ema(closes, 20)
                    e50 = ema(closes, 50) if len(closes) >= 50 else e20
                    trend = (e20[-1] - e50[-1]) / e50[-1] if e50[-1] > 0 else 0
                    
                    # Volume with fallback (may not be available)
                    try:
                        volumes = [c.get('volume', 0) for c in btc_ohlc[-20:] if c.get('volume')]
                        if volumes:
                            avg_vol = sum(volumes) / len(volumes)
                            current_vol = btc_ohlc[-1].get('volume', avg_vol)
                            vol_ratio = current_vol / avg_vol if avg_vol > 0 else 1.0
                        else:
                            vol_ratio = 1.0  # Neutral if no volume data
                    except (KeyError, IndexError, TypeError):
                        vol_ratio = 1.0  # Fallback
                    
                    btc_data = {
                        'volatility': vol,
                        'trend_strength': trend,
                        'volume_ratio': vol_ratio,
                    }
                    self.adaptive.update_market_regime(btc_data)
            except Exception as e:
                logging.debug(f"Regime update failed: {e}")
        
        # v1: reset daily stats if UTC date changed
        try:
            for ss in self.symbol_stats.values():
                ss.reset_if_new_day()
        except Exception:
            pass
        
        # Reset pnl_today each UTC day
        try:
            from datetime import datetime, timezone
            current_date = datetime.now(timezone.utc).date()
            if not hasattr(self, 'last_reset_date'):
                self.last_reset_date = current_date
                logging.info(f"Daily reset initialized: date={current_date}")
            elif current_date > self.last_reset_date:
                old_pnl = self.pnl_today
                self.pnl_today = 0.0
                self.last_reset_date = current_date
                logging.info(f"Daily reset: pnl_today reset from {old_pnl:.2f} to 0.00 (new UTC day: {current_date})")
                db_log("daily_reset", extra={"old_pnl": old_pnl, "date": str(current_date)})
        except Exception as e:
            logging.error(f"Daily reset failed: {e}")
        
        # v2.0: DAILY COUNTER RESET - clear trade counts at midnight UTC
        try:
            current_date_str = get_utc_date()
            if current_date_str != self.daily_counter_reset_date:
                old_counts = dict(self.symbol_trade_count_daily)
                self.symbol_trade_count_daily.clear()
                self.daily_counter_reset_date = current_date_str
                logging.info(f"📊 DAILY COUNTER RESET: trade counts cleared (new UTC day: {current_date_str}, old counts: {old_counts})")
                db_log("daily_counter_reset", extra={"old_counts": old_counts, "date": current_date_str})
        except Exception as e:
            logging.error(f"Daily counter reset failed: {e}")
        
        now = time.time()
        to_close: List[int] = []
        for pid, op in list(self.open.items()):
            last = self.ex.fetch_last_price(op.symbol)
            if last is None:
                continue

            self.bracket_watchdog(pid, op)
            
            # v1.9.0: Native closure reconciliation - check if position closed on exchange
            if op.native_brackets and (op.native_tp_id or op.native_sl_id):
                if now - op.last_reconcile > 30.0:  # Check every 30s
                    try:
                        # Fetch recent trades to detect native fills (v1.9.9: with timeout retry)
                        since_ts = int((op.opened_at - 300) * 1000)  # 5 min before open
                        trades = []
                        max_retries = 2
                        for attempt in range(max_retries):
                            try:
                                trades = self.ex.x.fetch_my_trades(op.symbol, since=since_ts, limit=100)
                                break
                            except ccxt.RequestTimeout:
                                if attempt < max_retries - 1:
                                    logging.warning(f"⏱️ Trades fetch timeout for {op.symbol}, retry {attempt+1}/{max_retries}")
                                    time.sleep(0.5)
                                    continue
                                else:
                                    logging.error(f"❌ Trades fetch timeout for {op.symbol} after {max_retries} attempts")
                                    trades = []
                        
                        for trade in trades:
                            trade_order_id = trade.get('order', '')
                            if trade_order_id in (op.native_tp_id, op.native_sl_id):
                                # Native bracket was filled on exchange
                                fill_price = float(trade.get('price', last))
                                fill_amount = float(trade.get('amount', 0))
                                fee = float(trade.get('fee', {}).get('cost', 0))
                                
                                # Calculate PnL
                                pnl = calculate_pnl(op.entry, fill_price, fill_amount, op.side)
                                pnl -= fee  # Subtract fee
                                
                                hit_type = "TP" if trade_order_id == op.native_tp_id else "SL"
                                logging.info(f"🔔 NATIVE {hit_type} FILLED {op.symbol}: {fill_amount:.4f} @{fill_price:.6f} PnL={pnl:+.2f} (fee={fee:.2f})")
                                
                                # Log to DB
                                db_log(f"native_{hit_type.lower()}", op.symbol, op.side, fill_amount, fill_price, op.tp, op.sl, pnl, {
                                    "order_id": trade_order_id,
                                    "entry": op.entry,
                                    "fee": fee,
                                    "reconciled": True
                                })
                                
                                # Update stats
                                self.pnl_today += pnl
                                self.session_pnl += pnl
                                
                                # Remove from open positions
                                to_close.append(pid)
                                break  # Found the fill
                        
                        op.last_reconcile = now
                    except Exception as e:
                        logging.debug(f"Reconciliation check failed for {op.symbol}: {e}")
            
            # ═══════════════════════════════════════════════════════════════════════════
            # V3.3 FIX #4: TIME-BASED STAGNATION EXIT
            # Close positions that don't move enough over time
            # Prevents: funding fees, blocked capital, dead positions
            # ═══════════════════════════════════════════════════════════════════════════
            MAX_HOLD_TIME_MINUTES = getenv_int("MAX_HOLD_TIME_MINUTES", 360)  # 6h default
            MIN_MOMENTUM_PCT_PER_HOUR = getenv_num("MIN_MOMENTUM_PCT_PER_HOUR", 0.4)
            
            position_age_minutes = (now - op.opened_at) / 60
            
            # Stage 1: After MAX_HOLD_TIME, check momentum
            if MAX_HOLD_TIME_MINUTES > 0 and position_age_minutes > MAX_HOLD_TIME_MINUTES:
                hours_held = position_age_minutes / 60
                required_change_pct = hours_held * MIN_MOMENTUM_PCT_PER_HOUR
                actual_change_pct = abs(last - op.entry) / op.entry * 100 if op.entry > 0 else 0
                
                if actual_change_pct < required_change_pct:
                    logging.warning(f"⏰ TIME EXIT {op.symbol}: stagnant position "
                                   f"({position_age_minutes:.0f}min, moved {actual_change_pct:.2f}% "
                                   f"< required {required_change_pct:.2f}%)")
                    to_close.append(pid)
                    db_log("time_exit", op.symbol, op.side, op.size, last, op.tp, op.sl, 0.0, {
                        "age_minutes": position_age_minutes,
                        "actual_move_pct": actual_change_pct,
                        "required_move_pct": required_change_pct
                    })
                    continue
            
            # ─────────────────────────────────────────────────────────────────
            # v3.5: INTELIGENTNY TP1 TIMEOUT
            # Zamyka TYLKO pozycje które są faktycznie "martwe", NIE te które pracują
            # ─────────────────────────────────────────────────────────────────
            TP1_TIMEOUT_MINUTES = getenv_int("TP1_TIMEOUT_MINUTES", 240)  # Zwiększony do 4h (było 2h)
            
            if TP1_TIMEOUT_MINUTES > 0 and position_age_minutes > TP1_TIMEOUT_MINUTES and not op.tp1_hit:
                # Oblicz aktualny PnL%
                if op.side == "buy":
                    pnl_pct = (last - op.entry) / op.entry * 100
                else:
                    pnl_pct = (op.entry - last) / op.entry * 100
                
                # Aktualizuj MFE (Maximum Favorable Excursion)
                if pnl_pct > op.mfe_pct:
                    op.mfe_pct = pnl_pct
                
                # v3.5: Logika decyzji - zamykaj TYLKO "martwe" pozycje
                should_timeout = False
                timeout_reason = ""
                
                # Przypadek 1: Pozycja traci > 0.3% - zamknij
                if pnl_pct <= -0.3:
                    should_timeout = True
                    timeout_reason = "losing"
                
                # Przypadek 2: Pozycja przy breakeven/małej stracie i NIGDY nie pokazała przewagi
                elif pnl_pct <= 0 and op.mfe_pct < 0.35:
                    should_timeout = True
                    timeout_reason = "no_edge"
                
                # Przypadek 3: Pozycja >= 0.3% zysku - przełącz na trailing (NIE zamykaj!)
                elif pnl_pct >= 0.3:
                    if not op.trailing_active:
                        op.trailing_active = True
                        if not op.peak_price or op.peak_price == 0:
                            op.peak_price = last
                        logging.info(
                            f"🔄 TIMEOUT→TRAIL {op.symbol}: PnL={pnl_pct:+.2f}% after "
                            f"{position_age_minutes:.0f}min → switching to trail mode"
                        )
                        db_log("tp1_timeout_to_trail", op.symbol, op.side, op.size, last, 
                               op.tp, op.sl, 0.0, {
                                   "age_minutes": position_age_minutes,
                                   "pnl_pct": round(pnl_pct, 3),
                                   "action": "switch_to_trail"
                               })
                # Przypadek 4: pnl_pct między 0 a 0.3% - zostaw, może jeszcze pójdzie
                else:
                    logging.debug(
                        f"⏳ TP1 TIMEOUT SKIP {op.symbol}: PnL={pnl_pct:+.2f}% - waiting for direction"
                    )
                
                if should_timeout:
                    logging.warning(
                        f"⏰ TP1 TIMEOUT {op.symbol}: age={position_age_minutes:.0f}min, "
                        f"PnL={pnl_pct:+.2f}%, MFE={op.mfe_pct:.2f}%, reason={timeout_reason} → closing"
                    )
                    to_close.append(pid)
                    db_log("tp1_timeout", op.symbol, op.side, op.size, last, op.tp, op.sl, 0.0, {
                        "age_minutes": position_age_minutes,
                        "pnl_pct": round(pnl_pct, 3),
                        "mfe_pct": round(op.mfe_pct, 3),
                        "reason": timeout_reason
                    })
                    continue
            
            # v1.1: Position timeout check (legacy fallback)
            position_age_hours = (now - op.opened_at) / 3600
            if MAX_POSITION_AGE_HOURS > 0 and position_age_hours > MAX_POSITION_AGE_HOURS:
                logging.warning(f"Position {pid} {op.symbol} TIMEOUT after {position_age_hours:.1f}h (max={MAX_POSITION_AGE_HOURS}h) - force close")
                db_log("position_timeout", op.symbol, op.side, op.size, last, op.tp, op.sl, 0.0, {"age_hours": position_age_hours})
                to_close.append(pid)
                continue

            if not op.native_brackets:
                hit_tp = (last >= op.tp) if op.side == "buy" else (last <= op.tp)
                hit_sl = (last <= op.sl) if op.side == "buy" else (last >= op.sl)

                a = self.est_atr(op.symbol)
                if a > 0:
                    # v2.1.3: DON'T auto partial-close adopted positions
                    # v1.8.4: If position adopted with tp1_hit=True, execute partial close immediately
                    # v1.9.2: Skip if partial_closed=-1 (size too small, already logged)
                    if USE_LAYERED_TP and op.tp1 > 0 and op.tp1_hit and op.partial_closed == 0 and not op.is_adopted:
                        close_amount = op.initial_size * TP1_CLOSE_FRACTION
                        # v1.8.8: Check minimum contract size
                        min_contract = 1.0
                        if close_amount >= min_contract and close_amount <= op.size:
                            try:
                                opp = "sell" if op.side == "buy" else "buy"
                                close_order = self.ex.create_reduce_market(op.symbol, opp, close_amount)
                                # v1.9.2: Verify order succeeded
                                if close_order is None:
                                    logging.error(f"❌ ADOPTED TP1 FAILED {op.symbol}: Order returned None")
                                    continue
                                # v1.8.9: Verify actual filled amount from order response
                                actual_filled = close_amount  # Default fallback
                                if close_order and isinstance(close_order, dict):
                                    if 'filled' in close_order and close_order['filled']:
                                        actual_filled = float(close_order['filled'])
                                    elif 'amount' in close_order and close_order['amount']:
                                        actual_filled = float(close_order['amount'])
                                
                                op.size -= actual_filled
                                op.partial_closed += actual_filled
                                op.peak_price = last  # Start tracking peak
                                logging.info(f"🎯 ADOPTED TP1 CLOSE {op.symbol}: Closed {TP1_CLOSE_FRACTION*100:.0f}% ({actual_filled:.4f}), remaining {op.size:.4f}")
                                db_log("adopted_tp1_partial", op.symbol, op.side, actual_filled, last, op.tp, op.sl, 0.0, {"remaining": op.size, "requested": close_amount})
                                
                                # Move to breakeven after TP1
                                # v2.1.9: Update on exchange
                                be_sl = self._breakeven_sl(op.entry, op.side)
                                if BREAKEVEN_AFTER_TP1 and op.sl != be_sl:
                                    old_sl = op.sl
                                    op.sl = be_sl
                                    op.breakeven_set = True  # v2.1: Mark breakeven as set
                                    if self.sync_native_sl(op, be_sl, last_price=last, reason="adopted_tp1_be", force=True):
                                        logging.info(f"🔒 BREAKEVEN {op.symbol}: SL {old_sl:.4f} -> {be_sl:.4f} after adopted TP1 - updated on exchange")
                                    else:
                                        logging.info(f"🔒 BREAKEVEN {op.symbol}: SL moved to breakeven {be_sl:.4f} after adopted TP1")
                                else:
                                    # F3: op.size shrank -> always resize native SL even when sl == be_sl or BREAKEVEN_AFTER_TP1=False
                                    self.sync_native_sl(op, op.sl, last_price=last, reason="adopted_tp1_size_sync", force=True)
                            except Exception as e:
                                logging.error(f"Adopted TP1 partial close failed for {op.symbol}: {e}")
                        elif close_amount < min_contract:
                            # v1.9.2: Set partial_closed to prevent spam logging
                            if op.partial_closed == 0:
                                logging.info(f"⚠️ ADOPTED {op.symbol} size {op.initial_size} too small for TP1 partial, skipping to trailing")
                                op.partial_closed = -1  # Flag: TP1 skipped (size too small)
                            be_sl = self._breakeven_sl(op.entry, op.side)
                            if BREAKEVEN_AFTER_TP1 and op.sl != be_sl:
                                op.sl = be_sl
                                op.breakeven_set = True  # v2.1: Mark breakeven as set
                                logging.info(f"🔒 BREAKEVEN {op.symbol}: SL moved to breakeven {be_sl}")
                    
                    # v2.1: BREAKEVEN AT PROFIT - move SL to entry when profitable (ONCE ONLY!)
                    # v2.1.10 CRITICAL FIX: Don't override trailing protection!
                    # Skip breakeven if trailing already activated (even if SL not yet at entry level)
                    # Trailing takes priority - it provides dynamic protection vs static breakeven
                    should_check_breakeven = False
                    be_sl = self._breakeven_sl(op.entry, op.side)
                    if BREAKEVEN_AT_PROFIT_PCT > 0 and not op.breakeven_set and op.last_trail_update == 0:
                        # Only check breakeven if trailing hasn't started yet (last_trail_update == 0)
                        if op.side == "buy":
                            # LONG: Only trigger if SL still below breakeven target
                            should_check_breakeven = op.sl < be_sl
                        else:  # sell/short
                            # SHORT: Only trigger if SL still above breakeven target
                            should_check_breakeven = op.sl > be_sl
                    
                    if should_check_breakeven:
                        # Calculate current profit percentage
                        if op.side == "buy":
                            profit_pct = (last - op.entry) / op.entry if op.entry > 0 else 0
                        else:  # sell
                            profit_pct = (op.entry - last) / op.entry if op.entry > 0 else 0
                        
                        # Move to breakeven if profitable enough (FIRST TIME ONLY)
                        if profit_pct >= BREAKEVEN_AT_PROFIT_PCT:
                            old_sl = op.sl
                            op.sl = be_sl
                            op.breakeven_set = True  # v2.1: Mark as set - never reset again!
                            if op.side == "buy":
                                op.peak_price = max(op.peak_price, last) if op.peak_price > 0 else last
                            else:
                                op.peak_price = min(op.peak_price, last) if op.peak_price > 0 else last
                            
                            # Sync exchange SL safely (place-before-cancel + side check + fallback)
                            if self.sync_native_sl(op, be_sl, last_price=last, reason="breakeven", force=True):
                                logging.info(f"🔒 BREAKEVEN {op.symbol}: SL {old_sl:.4f} -> {be_sl:.4f} (+{profit_pct*100:.2f}% profit) - updated on exchange")
                            else:
                                logging.info(f"🔒 BREAKEVEN {op.symbol}: SL {old_sl:.4f} -> {be_sl:.4f} (+{profit_pct*100:.2f}% profit)")
                            
                            self.breakeven_triggers += 1  # v2.1: Track stats
                            
                            db_log("breakeven", op.symbol, op.side, op.size, last, op.tp, be_sl, 0.0, {"old_sl": old_sl, "profit_pct": profit_pct, "buffer_pct": BREAKEVEN_BUFFER_PCT})
                    
                    # v1.8: Layered TP logic - check TP1 first
                    hit_tp1 = False
                    if USE_LAYERED_TP and op.tp1 > 0 and not op.tp1_hit:
                        # v1.9.0: Idempotency guard - prevent double TP1 execution
                        if op.tp1_processing:
                            logging.debug(f"TP1 already processing for {op.symbol}, skipping")
                            continue
                        
                        # v2.1.9 CRITICAL FIX: For SHORT, peak_price=0 causes min(last,0)=0 bug!
                        # Check current price vs TP1, NOT peak (peak is for trailing only)
                        # v2.1: Use peak_price for TP1 check (not last) - catches price spikes
                        # BUT: Only if peak is initialized (>0 for SHORT, set for LONG)
                        if op.side == "buy":
                            # LONG: Check if price reached TP1 (using peak to catch spikes)
                            check_price = max(last, op.peak_price) if op.peak_price > 0 else last
                            hit_tp1 = check_price >= op.tp1
                        else:  # sell/short
                            # SHORT: Check if price reached TP1
                            # CRITICAL: peak_price is 0 until trailing starts, use current price!
                            check_price = min(last, op.peak_price) if op.peak_price > 0 else last
                            hit_tp1 = check_price <= op.tp1
                            
                        # v2.1.9 CRITICAL: Verify position is actually PROFITABLE before TP1!
                        # Bug: TP1 can trigger on losing position if price spikes
                        if hit_tp1:
                            if op.side == "buy":
                                is_profitable = last > op.entry
                            else:  # short
                                is_profitable = last < op.entry
                            
                            if not is_profitable:
                                logging.warning(f"⚠️ TP1 BLOCKED {op.symbol}: Price at TP1 level but position LOSING (entry={op.entry:.4f}, last={last:.4f})")
                                hit_tp1 = False
                        
                        if hit_tp1:
                            op.tp1_processing = True  # Set guard
                            try:
                                # Partial close at TP1
                                close_amount = op.initial_size * TP1_CLOSE_FRACTION
                                # v1.8.8: Check if close_amount meets minimum contract size (typically 1.0)
                                min_contract = 1.0  # Most futures require min 1.0
                                if close_amount >= min_contract and close_amount <= op.size:
                                    try:
                                        opp = "sell" if op.side == "buy" else "buy"
                                        close_order = self.ex.create_reduce_market(op.symbol, opp, close_amount)
                                        # v1.9.2: Verify order succeeded
                                        if close_order is None:
                                            logging.error(f"❌ TP1 FAILED {op.symbol}: Order returned None")
                                            op.tp1_processing = False
                                            continue
                                        
                                        # v2.1.9 CRITICAL FIX: Wait longer for limit order to fill
                                        # Problem: Limit orders may take time to fill, causing duplicate orders
                                        # Solution: Wait up to 5 seconds, checking every 1s
                                        order_filled = False
                                        for wait_attempt in range(5):  # Check 5 times over 5 seconds
                                            time.sleep(1.0)  # Wait 1 second between checks
                                            
                                            # Check ACTUAL position size on exchange after close
                                            positions = []
                                            max_retries = 2
                                            for attempt in range(max_retries):
                                                try:
                                                    positions = self.ex.x.fetch_positions([op.symbol])
                                                    break
                                                except ccxt.RequestTimeout:
                                                    if attempt < max_retries - 1:
                                                        logging.warning(f"⏱️ TP1 verify timeout for {op.symbol}, retry {attempt+1}/{max_retries}")
                                                        time.sleep(0.5)
                                                        continue
                                                    else:
                                                        logging.error(f"❌ TP1 verify timeout for {op.symbol} after {max_retries} attempts")
                                                        positions = []
                                            
                                            try:
                                                exchange_size = 0
                                                for pos in positions or []:
                                                    if pos.get('symbol') == op.symbol:
                                                        exchange_size = abs(float(pos.get('contracts') or pos.get('amount') or 0))
                                                        break
                                                
                                                if exchange_size > 0:
                                                    # Calculate how much was ACTUALLY closed
                                                    actual_filled = op.size - exchange_size
                                                    if actual_filled > 0.5:  # Significant fill (> 0.5 contracts)
                                                        op.size = exchange_size  # Use EXCHANGE size as truth
                                                        op.partial_closed += actual_filled
                                                        op.tp1_hit = True
                                                        op.peak_price = last
                                                        op.last_tp1_time = time.time()  # v2.1.6: Track TP1 time
                                                        logging.info(f"✅ TP1 HIT {op.symbol}: Closed {actual_filled:.4f}, remaining {op.size:.4f} (verified after {wait_attempt+1}s)")
                                                        self.tp1_hits += 1
                                                        _tp1_cs = self.ex.rules.get(op.symbol, MarketRule()).contractSize or 1.0
                                                        _tp1_gross = calculate_pnl(op.entry, last, actual_filled, op.side, _tp1_cs)
                                                        _tp1_costs = self.fetch_recent_trade_costs(
                                                            op.symbol, time.time() - 60.0,
                                                            expected_notional=abs(actual_filled * last * _tp1_cs), sides=1
                                                        )
                                                        _tp1_net = _tp1_gross - _tp1_costs["fee"] + _tp1_costs["funding"]
                                                        db_log("tp1_partial", op.symbol, op.side, actual_filled, last, op.tp, op.sl, _tp1_gross, {
                                                            "remaining": op.size,
                                                            "requested": close_amount,
                                                            "wait_time": wait_attempt+1,
                                                            "gross_pnl": _tp1_gross,
                                                            "fee": _tp1_costs["fee"],
                                                            "funding": _tp1_costs["funding"],
                                                            "net_pnl": _tp1_net,
                                                            "fee_source": _tp1_costs["fee_source"],
                                                        })
                                                        order_filled = True
                                                        break  # Order filled successfully!
                                                    elif wait_attempt < 4:  # Not last attempt
                                                        logging.debug(f"⏳ TP1 {op.symbol}: Waiting for fill... (attempt {wait_attempt+1}/5, exchange_size={exchange_size})")
                                                        continue  # Wait more
                                                    else:  # Last attempt, no fill
                                                        logging.warning(f"⚠️ TP1 CLOSE {op.symbol}: No fill after {wait_attempt+1}s (exchange still has {exchange_size})")
                                                        # v2.1.9: Keep guard ACTIVE - don't retry for at least 60s
                                                        if not hasattr(op, 'tp1_last_attempt'):
                                                            op.tp1_last_attempt = time.time()
                                                        # Don't release guard - will retry next cycle if 60s passed
                                                        break
                                                else:
                                                    # Position fully closed -> F3/F4: cancel & clear native_sl_id
                                                    logging.info(f"✅ TP1 FULL CLOSE {op.symbol}: Position closed completely")
                                                    op.size = 0.0
                                                    self._cancel_native_sl(op, reason="tp1_full_close")
                                                    op.tp1_hit = True
                                                    op.tp1_processing = False
                                                    order_filled = True
                                                    break
                                            except Exception as e:
                                                logging.error(f"❌ TP1 verification failed {op.symbol}: {e}")
                                                if wait_attempt == 4:  # Last attempt
                                                    op.tp1_processing = False  # Release on exception
                                                break
                                        
                                        # v2.1.9: Only proceed to breakeven if order actually filled
                                        if not order_filled:
                                            # Check if we should retry (60s cooldown between attempts)
                                            if hasattr(op, 'tp1_last_attempt'):
                                                time_since_attempt = time.time() - op.tp1_last_attempt
                                                if time_since_attempt > 60:  # 60s passed, allow retry
                                                    logging.info(f"🔄 TP1 {op.symbol}: Retry allowed after {time_since_attempt:.0f}s")
                                                    op.tp1_processing = False  # Allow retry
                                                    delattr(op, 'tp1_last_attempt')
                                            continue  # Skip breakeven, try again later
                                        
                                        # Move to breakeven after TP1
                                        # v2.1.9: CRITICAL - Must update on exchange, not just memory!
                                        if op.size > 0:
                                            be_sl = self._breakeven_sl(op.entry, op.side)
                                            if BREAKEVEN_AFTER_TP1 and op.sl != be_sl:
                                                old_sl = op.sl
                                                op.sl = be_sl
                                                op.breakeven_set = True  # v2.1: Mark breakeven as set
                                                if self.sync_native_sl(op, be_sl, last_price=last, reason="tp1_breakeven", force=True):
                                                    logging.info(f"🔒 BREAKEVEN {op.symbol}: SL {old_sl:.4f} -> {be_sl:.4f} after TP1 - updated on exchange")
                                                else:
                                                    logging.info(f"🔒 BREAKEVEN {op.symbol}: SL moved to breakeven {be_sl:.4f} after TP1")
                                            else:
                                                # F3: op.size shrank -> always resize native SL even when sl == be_sl or BREAKEVEN_AFTER_TP1=False
                                                self.sync_native_sl(op, op.sl, last_price=last, reason="tp1_size_sync", force=True)
                                    except Exception as e:
                                        logging.error(f"TP1 partial close failed for {op.symbol}: {e}")
                                elif close_amount < min_contract:
                                    # Position too small for partial TP - skip to full trailing
                                    op.tp1_hit = True
                                    op.peak_price = last
                                    logging.info(f"⚠️ {op.symbol} size {op.initial_size} too small for TP1 partial ({close_amount:.2f} < {min_contract}), moving to trailing")
                                    
                                    # v2.1.9: Update breakeven on exchange
                                    be_sl = self._breakeven_sl(op.entry, op.side)
                                    if BREAKEVEN_AFTER_TP1 and op.sl != be_sl:
                                        old_sl = op.sl
                                        op.sl = be_sl
                                        op.breakeven_set = True  # v2.1: Mark breakeven as set
                                        
                                        if self.sync_native_sl(op, be_sl, last_price=last, reason="tp1_small_breakeven", force=True):
                                            logging.info(f"🔒 BREAKEVEN {op.symbol}: SL {old_sl:.4f} -> {be_sl:.4f} (size too small for TP1) - updated on exchange")
                                        else:
                                            logging.info(f"🔒 BREAKEVEN {op.symbol}: SL moved to breakeven {be_sl:.4f}")
                            finally:
                                op.tp1_processing = False  # Release guard
                    
                    # v2.1: Adaptive trailing - immediate or after TP1 (configurable)
                    should_trail = True
                    if USE_LAYERED_TP and TRAIL_START_AFTER_TP1:
                        should_trail = bool(op.tp1_hit or op.trailing_active)  # Trail after TP1 or timeout->trail switch
                    
                    # v2.1.8 FIX: DON'T trail losing positions! Only protect profits!
                    # Trail ONLY if position is profitable (above entry for LONG, below for SHORT)
                    # AND has minimum profit threshold to avoid trailing on microscopic gains
                    if should_trail:
                        # Calculate current profit percentage
                        if op.side == "buy":
                            profit_pct = (last - op.entry) / op.entry if op.entry > 0 else 0
                        else:  # sell
                            profit_pct = (op.entry - last) / op.entry if op.entry > 0 else 0
                        
                        # Block trailing if losing OR profit too small
                        if profit_pct <= 0:
                            should_trail = False  # Losing position
                            logging.debug(f"🚫 TRAIL BLOCKED {op.symbol}: losing position (profit={profit_pct*100:.2f}%)")
                        elif profit_pct < TRAILING_MIN_PROFIT_PCT:
                            should_trail = False  # Profit too small
                            logging.debug(f"🚫 TRAIL BLOCKED {op.symbol}: profit too small ({profit_pct*100:.2f}% < {TRAILING_MIN_PROFIT_PCT*100:.2f}%)")
                    
                    if should_trail and now - op.last_trail_update >= TRAIL_UPDATE_MIN_S:
                        # v2.1.9 CRITICAL FIX: Peak tracking for profit protection!
                        # LONG: Peak = HIGHEST price reached (track upward movement)
                        # SHORT: Peak = LOWEST price reached (track downward movement)
                        # ONLY update peak when price moves IN OUR FAVOR (profit increases)
                        
                        old_peak = op.peak_price
                        
                        if op.side == "buy":
                            # LONG: Update peak only when price goes UP (more profit)
                            if last > op.peak_price:
                                op.peak_price = last
                        else:  # sell/short
                            # SHORT: Update peak only when price goes DOWN (more profit)
                            # V3.3 FIX #6: Initialize peak if 0 or invalid (prevents trailing from never working)
                            if op.peak_price <= 0 or op.peak_price > op.entry * 1.1:
                                # Peak not initialized or invalid - set to entry as baseline
                                op.peak_price = op.entry
                                logging.debug(f"🔧 TRAIL FIX {op.symbol}: Initialized SHORT peak_price to entry {op.entry:.4f}")
                            
                            # Now update if price improves (goes DOWN for SHORT)
                            if last < op.peak_price:
                                op.peak_price = last
                        
                        # v3.0 / feat/donchian-1h: Use position ATR trail_gap_pct if set, else per-symbol trail gap
                        strategy = self.select_strategy_for_symbol(op.symbol)
                        symbol_trail_gap = (
                            op.trail_gap_pct
                            if getattr(op, "trail_gap_pct", 0.0) > 0
                            else strategy.get("trail_gap", ADAPTIVE_TRAIL_GAP)
                        )
                        
                        # Calculate SL position based on peak
                        trail_dist = op.peak_price * symbol_trail_gap
                        
                        if op.side == "buy":
                            # LONG: SL below peak, moves UP as peak rises
                            # v2.1.9: Never lower SL - only raise it!
                            new_sl = max(op.sl, op.peak_price - trail_dist)
                            
                            # v2.1.10 CRITICAL: Minimum distance from entry to prevent trailing too close!
                            # LONG positions need cushion - market noise can trigger SL at breakeven
                            # Minimum 0.5% below entry to avoid premature stops
                            min_sl_distance = op.entry * 0.005  # 0.5% minimum below entry
                            max_allowed_sl = op.entry - min_sl_distance
                            
                            # Ensure SL stays at least 0.5% below entry (unless breakeven set)
                            if not op.breakeven_set:
                                new_sl = min(new_sl, max_allowed_sl)
                            
                            # CRITICAL: If breakeven was set, ensure we never go below breakeven SL
                            if op.breakeven_set:
                                new_sl = max(new_sl, self._breakeven_sl(op.entry, op.side))
                        else:  # sell/short
                            # SHORT: SL above peak, should ONLY MOVE DOWN as peak lowers
                            # v2.1.9 CRITICAL: For SHORT, "improving" = lowering SL = more profit secured
                            # ONLY lower SL when peak improves (goes down)
                            # NEVER raise SL (that would risk more profit!)
                            new_sl_candidate = op.peak_price + trail_dist
                            
                            # v2.1.10 CRITICAL: Minimum distance from entry to prevent trailing too close!
                            # SHORT positions need cushion - market noise can trigger SL at breakeven
                            # Example: DOT entry=2.145, peak=2.137, gap=0.6% → SL=2.1498 (0.22% from entry)
                            # If price bounces 0.22% → LOSS! Need minimum 0.5% buffer.
                            min_sl_distance = op.entry * 0.005  # 0.5% minimum above entry
                            min_allowed_sl = op.entry + min_sl_distance
                            
                            # CRITICAL: Only update if it IMPROVES (lowers) our SL
                            # Peak improved = went down (less than old peak)
                            if op.peak_price < old_peak:  # Peak improved (went down)
                                new_sl = min(op.sl, new_sl_candidate)  # Lower SL (protect more profit)
                                # v2.1.10: Ensure SL stays at least 0.5% above entry (unless breakeven set)
                                if not op.breakeven_set:
                                    new_sl = max(new_sl, min_allowed_sl)
                            else:  # Peak didn't improve (price went back up)
                                new_sl = op.sl  # Keep current SL (don't change)
                            
                            # CRITICAL: If breakeven was set, ensure we never go above breakeven SL
                            if op.breakeven_set:
                                new_sl = min(new_sl, self._breakeven_sl(op.entry, op.side))
                        
                        logging.debug(f"TRAIL CHECK {op.symbol}: peak={op.peak_price:.4f}, current_sl={op.sl:.4f}, new_sl={new_sl:.4f}, changed={new_sl != op.sl}")
                        
                        if new_sl != op.sl:
                            # v2.1.9: Calculate and display secured profit
                            if op.side == "buy":
                                secured_profit_pct = (new_sl - op.entry) / op.entry * 100 if op.entry > 0 else 0
                                current_profit_pct = (last - op.entry) / op.entry * 100 if op.entry > 0 else 0
                            else:  # short
                                secured_profit_pct = (op.entry - new_sl) / op.entry * 100 if op.entry > 0 else 0
                                current_profit_pct = (op.entry - last) / op.entry * 100 if op.entry > 0 else 0
                            
                            logging.info(f"📈 TRAIL {op.symbol}: SL {op.sl:.4f} -> {new_sl:.4f} (peak {op.peak_price:.4f}, gap {symbol_trail_gap*100:.2f}%) | Secured: {secured_profit_pct:+.2f}% of {current_profit_pct:+.2f}% profit")
                            self.trailing_updates += 1  # v2.1: Track stats
                            
                            # Sync exchange SL safely (place-before-cancel, side check, rate-limit, fallback)
                            self.sync_native_sl(op, new_sl, last_price=last, reason="trail", force=False)
                            
                            db_log("trail", op.symbol, op.side, op.size, last, op.tp, new_sl, 0.0, {"peak": op.peak_price})
                            op.sl = new_sl
                        op.last_trail_update = now
                    
                    # v1.8.6 FIX: Only use legacy logic if Layered TP is disabled
                    if not USE_LAYERED_TP:
                        # Legacy breakeven/trailing logic (only if not using layered TP)
                        level = op.entry + PARTIAL_TP_LEVEL * a if op.side == "buy" else op.entry - PARTIAL_TP_LEVEL * a
                        if (last >= level and op.side == "buy") or (last <= level and op.side == "sell"):
                            if op.size > 0:
                                self.reduce_any(pid, PARTIAL_TP_FRAC)

                        be_level = op.entry + BREAKEVEN_ARM_ATR * a if op.side == "buy" else op.entry - BREAKEVEN_ARM_ATR * a
                        if (last >= be_level and op.side == "buy") or (last <= be_level and op.side == "sell"):
                            be_sl = self._breakeven_sl(op.entry, op.side)
                            if op.sl != be_sl:
                                logging.info(f"BE ARM {op.symbol}: move SL -> {be_sl}")
                            op.sl = be_sl
                            op.breakeven_set = True  # v2.1: Mark breakeven as set

                        if ((last >= op.entry + TRAIL_ARM_ATR * a and op.side == "buy") or
                            (last <= op.entry - TRAIL_ARM_ATR * a and op.side == "sell")):
                            if now - op.last_trail_update >= TRAIL_UPDATE_MIN_S:
                                if op.side == "buy":
                                    new_sl = max(op.sl, last - TRAIL_GAP_ATR * a)
                                else:
                                    new_sl = min(op.sl, last + TRAIL_GAP_ATR * a)
                                if new_sl != op.sl:
                                    logging.info(f"TRAIL {op.symbol}: SL {op.sl} -> {new_sl}")
                                    db_log("trail", op.symbol, op.side, op.size, last, op.tp, new_sl, 0.0, {})
                                    op.sl = new_sl
                                op.last_trail_update = now

                if hit_tp or hit_sl:
                    # v1.8.9: Use consistent PnL calculation
                    pnl = calculate_pnl(op.entry, last, op.size, op.side, 1.0)
                    self.pnl_today += pnl
                    # v1.4.1 FIX: Streak counting moved to reconcile_positions() only (for native brackets)
                    # Manual bracket watchdog shouldn't count streak - it's legacy code
                    to_close.append(pid)

        for pid in to_close:
            self.close_all(pid)
        
        # V1.2: Reconcile positions with exchange (detect native bracket closures)
        # v1.9.3: ENHANCED - Also verify SIZE matches for existing positions
        # v2.1.3 CRITICAL FIX: Fetch ALL positions (not just self.ex.symbols filtered by blacklist!)
        exchange_positions = []
        fetch_ok = False  # fix/critical-v20 (002)
        max_retries = 2
        for attempt in range(max_retries):
            try:
                # Fetch ALL positions - must match adopt_positions() logic!
                exchange_positions = self.ex.x.fetch_positions()
                fetch_ok = exchange_positions is not None
                break
            except ccxt.RequestTimeout:
                if attempt < max_retries - 1:
                    logging.warning(f"⏱️ Reconcile positions timeout, retry {attempt+1}/{max_retries}")
                    time.sleep(0.5)
                    continue
                else:
                    logging.error(f"❌ Reconcile positions timeout after {max_retries} attempts")
                    exchange_positions = []
            except Exception as e:
                logging.error(f"Reconcile fetch_positions failed: {e}")
                exchange_positions = []
                break
        
        # fix/critical-v20 (002): a FAILED fetch is not "no positions".
        # Previously the empty list made the third pass delete every tracked
        # position (with an estimated PnL / streak update) and the next cycle
        # re-adopted them as orphans with fresh SL/TP and lost trailing state.
        # Now: skip reconciliation for this cycle and keep the in-memory state.
        if not fetch_ok:
            self.reconcile_fetch_failures = getattr(self, 'reconcile_fetch_failures', 0) + 1
            logging.warning(f"⚠️ RECONCILE SKIPPED: fetch_positions failed "
                            f"({self.reconcile_fetch_failures} consecutive) - keeping {len(self.open)} tracked position(s)")
            return
        if getattr(self, 'reconcile_fetch_failures', 0):
            logging.info(f"✅ Reconcile fetch recovered after {self.reconcile_fetch_failures} failed cycle(s)")
        self.reconcile_fetch_failures = 0
        
        try:
            # Build dict of active positions by symbol from exchange
            exchange_by_symbol = {}
            for pos in exchange_positions or []:
                try:
                    sym = pos.get('symbol')
                    amt = float(pos.get('contracts') or pos.get('amount') or 0.0)
                    side_raw = pos.get('side', '')
                    if sym and abs(amt) > 0:
                        exchange_by_symbol[sym] = {
                            'size': abs(amt),
                            'side': normalize_side(side_raw),
                            'entry': float(pos.get('entryPrice') or pos.get('markPrice') or 0)
                        }
                except (ValueError, TypeError):
                    continue
            
            # v1.9.3: First pass - verify SIZE for positions bot knows about
            for pid, op in list(self.open.items()):
                if op.symbol in exchange_by_symbol:
                    ex_data = exchange_by_symbol[op.symbol]
                    size_diff = abs(ex_data['size'] - op.size)
                    
                    if size_diff > 0.01:  # Significant difference (> 0.01 contracts)
                        logging.error(f"🚨 SIZE SYNC ERROR {op.symbol}: Exchange={ex_data['size']}, Bot={op.size} (diff={size_diff:.4f})")
                        logging.error(f"   Bot thinks: {op.side} {op.size} @ {op.entry}")
                        logging.error(f"   Exchange has: {ex_data['side']} {ex_data['size']} @ {ex_data['entry']}")
                        
                        # CRITICAL: Update bot to match exchange (source of truth)
                        old_size = op.size
                        op.size = ex_data['size']
                        op.initial_size = ex_data['size']  # Update initial too
                        
                        logging.warning(f"   ✅ FORCE SYNC: Updated bot memory {op.symbol} from {old_size} to {ex_data['size']}")
                        # F3: Sync native SL order amount to updated position size
                        self.sync_native_sl(op, op.sl, reason="reconcile_size_sync", force=True)
                        db_log("reconcile_size_sync", op.symbol, op.side, ex_data['size'], ex_data['entry'], op.tp, op.sl, 0.0, {
                            "pid": pid,
                            "old_bot_size": old_size,
                            "exchange_size": ex_data['size'],
                            "diff": size_diff,
                            "sync_forced": True
                        })
            
            # v1.9.3: Second pass - detect positions bot DOESN'T know about
            bot_symbols = {op.symbol for op in self.open.values()}
            for sym, ex_data in exchange_by_symbol.items():
                if sym not in bot_symbols:
                    # v1.9.5: AUTO-ADOPT orphan position instead of requiring restart
                    logging.warning(f"🚨 ORPHAN POSITION DETECTED: Exchange has {ex_data['side']} {ex_data['size']} {sym} @ {ex_data['entry']}")
                    logging.warning(f"   Bot has NO RECORD of this position in memory!")
                    logging.warning(f"   ✅ AUTO-ADOPTING orphan position to prevent conflicts...")
                    
                    try:
                        # Re-use adoption logic from startup
                        self.adopt_exchange_position(sym, ex_data['side'], ex_data['size'], ex_data['entry'])
                        logging.info(f"✅ ORPHAN ADOPTED: {ex_data['side']} {ex_data['size']} {sym} @ {ex_data['entry']}")
                        db_log("reconcile_orphan_adopted", sym, ex_data['side'], ex_data['size'], ex_data['entry'], 0, 0, 0.0, {
                            "exchange_size": ex_data['size'],
                            "auto_adopted": True,
                            "requires_restart": False
                        })
                    except Exception as e:
                        logging.error(f"❌ ORPHAN ADOPTION FAILED {sym}: {e}")
                        logging.error(f"   ACTION REQUIRED: Restart bot to re-adopt all exchange positions")
                        db_log("reconcile_orphan_failed", sym, ex_data['side'], ex_data['size'], ex_data['entry'], 0, 0, 0.0, {
                            "exchange_size": ex_data['size'],
                            "auto_adopt_failed": True,
                            "error": str(e),
                            "requires_restart": True
                        })
            
            # Third pass - Check for positions closed by exchange (TP/SL hit, or external closure)
            # v1.8.5 FIX: Check ALL positions, not just native_brackets
            # (adopted positions in algo mode can also disappear from exchange)
            # v2.1.6 FIX: Grace period after TP1 - exchange may not update immediately!
            # v2.1.10 FIX: Grace period after ADOPTION - prevent infinite re-adoption during network issues
            for pid in list(self.open.keys()):
                op = self.open[pid]
                
                # v2.1.10: ADOPTION GRACE PERIOD - Skip if position adopted in last 120 seconds
                # Critical fix: During network issues, fetch_positions() fails → exchange_by_symbol = {}
                # Bot adopts orphan → adds to self.open → Third pass sees "missing" → deletes from self.open
                # Next cycle: same orphan detected → INFINITE LOOP! Grace period prevents this.
                if op.adoption_time > 0 and (time.time() - op.adoption_time) < 120:
                    logging.debug(f"Reconcile: Skipping {op.symbol} - adoption grace period ({time.time() - op.adoption_time:.1f}s ago)")
                    continue
                
                # v2.1.6: GRACE PERIOD - Skip if TP1 happened in last 60 seconds
                # Race condition: TP1 partial close order sent, but exchange hasn't updated fetch_positions() yet
                # If we reconcile immediately, we see position "missing" and close remainder prematurely!
                # UPDATED: 30s -> 60s (Kraken needs more time after partial close)
                if op.last_tp1_time > 0 and (time.time() - op.last_tp1_time) < 60:
                    logging.debug(f"Reconcile: Skipping {op.symbol} - TP1 grace period ({time.time() - op.last_tp1_time:.1f}s ago)")
                    continue
                
                if op.symbol not in exchange_by_symbol:
                    # Position was closed by exchange (no longer exists there)
                    last = self.ex.fetch_last_price(op.symbol)
                    if last:
                        # Estimate PnL (won't be exact without fill price, but close)
                        cs = self.ex.rules.get(op.symbol, MarketRule()).contractSize or 1.0
                        pnl = (last - op.entry) * op.size * (1 if op.side == "buy" else -1) * cs
                        self.pnl_today += pnl
                        # v1.4.1 FIX: Removed old streak_losses counting (moved to lines below with break-even fix)
                        closure_type = "native bracket" if op.native_brackets else "algo/external"
                        logging.info(f"RECONCILE: Position {pid} {op.symbol} closed by exchange ({closure_type}) - estimated PnL: {pnl:.2f} USD")
                        _rec_costs = self.fetch_recent_trade_costs(
                            op.symbol, op.opened_at, expected_notional=abs(op.size * last * cs), sides=2
                        )
                        _rec_net = pnl - _rec_costs["fee"] + _rec_costs["funding"]
                        db_log("reconcile_close", op.symbol, op.side, op.size, last, op.tp, op.sl, pnl, {
                            "pid": pid,
                            "estimated": True,
                            "native_brackets": op.native_brackets,
                            "gross_pnl": pnl,
                            "fee": _rec_costs["fee"],
                            "funding": _rec_costs["funding"],
                            "net_pnl": _rec_net,
                            "fee_source": _rec_costs["fee_source"],
                            "fills_count": _rec_costs["fills_count"],
                        })
                        
                        is_remnant = bool(getattr(op, "is_remnant", False))
                        if not is_remnant:
                            # Update symbol stats
                            if op.symbol in self.symbol_stats:
                                self.symbol_stats[op.symbol].record_trade(pnl)
                            
                            # v1.6.7 / Pakiet 3: Track losses and wins; BE/scratch exits are neutral
                            is_be_scratch = self._is_breakeven_scratch_exit(
                                op, pnl, notional=abs(op.size * last * cs)
                            )
                            if is_be_scratch:
                                logging.info(f"➖ BREAKEVEN/SCRATCH {op.symbol}: PnL={pnl:+.4f} USD (streak_losses unchanged={self.streak_losses})")
                            elif pnl < -0.001:  # True loss (with 0.1 cent tolerance for rounding)
                                self.streak_losses += 1
                                # Decrement recovery attempts if in recovery mode
                                if self.recovery_mode and self.recovery_trades_remaining > 0:
                                    self.recovery_trades_remaining -= 1
                                    logging.warning(f"🔄 RECOVERY TRADE LOST: {self.recovery_trades_remaining} attempts remaining")
                            elif pnl > 0.001:  # Win
                                self.streak_losses = 0
                                # Exit recovery mode on win
                                if self.recovery_mode:
                                    logging.info(f"✅ RECOVERY SUCCESSFUL: Win after {MAX_CONSEC_LOSSES} losses - streak reset")
                                    self.recovery_mode = False
                                    self.recovery_trades_remaining = 0
                            
                            # v2.0: COOLDOWN BUG FIX - record close time (not cooldown end time!)
                            self.symbol_last_close_time[op.symbol] = time.time()
                            self.symbol_cooldowns[op.symbol] = time.time() + SYMBOL_COOLDOWN_SEC  # legacy
                            logging.info(f"⏰ COOLDOWN SET {op.symbol}: {SYMBOL_COOLDOWN_SEC}s after native close")
                        else:
                            logging.info(f"🧹 RECONCILE REMNANT CLOSED {op.symbol}: daily trade limit and cooldown unchanged")

                        # fix/reconcile-allocator: release adaptive slot/capital on exchange-side close!
                        if self.adaptive and ADAPTIVE_MODULE_AVAILABLE:
                            if (not is_remnant) or (op.symbol in self.adaptive.capital_allocator.positions):
                                _rec_is_be = self._is_breakeven_scratch_exit(
                                    op, pnl, notional=abs(op.size * last * cs)
                                )
                                try:
                                    try:
                                        self.adaptive.record_trade_close(op.symbol, pnl, pnl > 0.001, is_breakeven=_rec_is_be)
                                    except TypeError:
                                        self.adaptive.record_trade_close(op.symbol, pnl, pnl > 0.001)
                                except Exception as _ad_err:
                                    logging.error(f"RECONCILE adaptive record_trade_close failed for {op.symbol}: {_ad_err}")
                        
                        # F3: Clear native_sl_id on exchange-side close and remove from memory
                        op.native_sl_id = ""
                        del self.open[pid]

            # fix/reconcile-allocator: defensive ghost-allocation sync against tracked open positions
            if self.adaptive and ADAPTIVE_MODULE_AVAILABLE:
                _tracked_syms = {op.symbol for op in self.open.values()}
                _alloc_syms = list(self.adaptive.capital_allocator.positions.keys())
                for _ghost_sym in _alloc_syms:
                    if _ghost_sym not in _tracked_syms:
                        logging.warning(f"🧹 RECONCILE: Freed ghost adaptive allocation for {_ghost_sym} (not in tracked open positions)")
                        self.adaptive.capital_allocator.deallocate(_ghost_sym)
                        self.adaptive.current_positions.pop(_ghost_sym, None)
                for _ghost_sym in list(self.adaptive.current_positions.keys()):
                    if _ghost_sym not in _tracked_syms:
                        self.adaptive.current_positions.pop(_ghost_sym, None)
        except Exception as e:
            logging.error(f"Position reconciliation failed: {e}")
            # v1.4.3 FIX: Don't let exceptions break watchdog - exit cleanly and retry next cycle
            # Previous bug: 'pass' continued executing corrupted code instead of exiting
            return  # Exit function cleanly, watchdog will retry in 24 seconds
        
        # v1.6.7: Set cooldown only after recovery mode exhausted
        # v2.1.9: Throttle cooldown warning to prevent spam (log only once per cooldown period)
        if self.streak_losses >= MAX_CONSEC_LOSSES and not self.recovery_mode and self.recovery_trades_remaining == 0:
            now = time.time()
            # Only set cooldown if not already in cooldown (prevent repeated warnings)
            if not hasattr(self, 'cooldown_until') or now >= self.cooldown_until:
                self.cooldown_until = now + LOSS_GUARD_COOLDOWN * 60
                logging.warning(f"⏰ COOLDOWN ACTIVATED: {LOSS_GUARD_COOLDOWN}min wait after recovery attempts exhausted")
            # else: already in cooldown, don't spam warnings

    def heartbeat(self):
        # v1.3: Reduce heartbeat database spam - log less frequently or omit completely
        # Heartbeats generated 5864 times yesterday - too much noise
        # Only log to DB if there's significant info (open positions)
        try:
            on = self.ex.open_notional_usd()
            # Only log heartbeat to DB if we have open positions (otherwise skip)
            if len(self.open) > 0:
                try:
                    stats = {s: {"wins": ss.wins, "losses": ss.losses, "trades": ss.trades, "pnl": ss.pnl_total, "win_rate": ss.win_rate} for s, ss in self.symbol_stats.items()}
                except Exception:
                    stats = {}
                db_log("heartbeat", extra={"open_notional": on, "positions_count": len(self.open), "symbol_stats": stats})
        except Exception:
            pass  # Silent fail on heartbeat - don't spam logs
        
        logging.debug("heartbeat ✓")  # Changed to DEBUG level (not INFO)
        
        # Export status to JSON for dashboard (this is important, keep it)
        try:
            equity, _ = self.ex.fetch_balance_usd()
            # UI fix: if API returns suspiciously low equity, use budget for display
            if equity > 0 and equity < 10:
                equity = SESSION_BUDGET_USD
            
            # Prepare open positions details for dashboard
            open_positions = []
            for pid, pos in self.open.items():
                try:
                    # v1.9.9: Added timeout retry protection (non-critical, for dashboard only)
                    ticker = None
                    max_retries = 1  # Only 1 retry for dashboard (non-critical)
                    for attempt in range(max_retries + 1):
                        try:
                            ticker = self.ex.x.fetch_ticker(pos.symbol)
                            break
                        except ccxt.RequestTimeout:
                            if attempt < max_retries:
                                time.sleep(0.3)
                                continue
                            else:
                                ticker = None
                    
                    current_price = ticker.get('last', pos.entry) if ticker else pos.entry
                    # v1.8.9: Use consistent PnL calculation with normalized side
                    cs = self.ex.rules.get(pos.symbol, MarketRule()).contractSize or 1.0
                    pnl = calculate_pnl(pos.entry, current_price, pos.size, pos.side, cs)
                    age_hours = (time.time() - pos.opened_at) / 3600
                    
                    open_positions.append({
                        'symbol': pos.symbol,
                        'side': pos.side,
                        'size': pos.size,
                        'entry_price': pos.entry,
                        'current_price': current_price,
                        'tp': pos.tp,
                        'sl': pos.sl,
                        'pnl': pnl,
                        'age_hours': age_hours
                    })
                except Exception as e:
                    logging.warning(f"Failed to get details for position {pid}: {e}")
            
            status_data = {
                "status": "stopped" if self.emergency_mode else "running",
                "emergency_mode": self.emergency_mode,
                "timestamp": time.time(),
                "last_heartbeat": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                "iteration_count": self.iteration_count,
                "initial_capital": SESSION_BUDGET_USD,
                "current_equity": equity,
                "peak_equity": self.peak_equity,
                "open_positions_count": len(self.open),
                "open_positions": open_positions,
                "session_budget": SESSION_BUDGET_USD,
                "per_trade_max": PER_TRADE_MAX_USD,
                "risk_per_trade": RISK_PER_TRADE_PCT,
                "leverage": DEFAULT_LEVERAGE,
                "max_positions": MAX_OPEN_POSITIONS,
                "atr_multiplier": ATR_MULTIPLIER,
                "tp_multiplier": TP_MULTIPLIER,
                "min_profit_pct": MIN_PROFIT_PCT,
                # v2.1: PROFIT PROTECTION MONITORING
                "protection_config": {
                    "breakeven_at_profit_pct": BREAKEVEN_AT_PROFIT_PCT,
                    "tp1_distance_pct": TP1_DISTANCE_PCT,
                    "adaptive_trail_gap_pct": ADAPTIVE_TRAIL_GAP,
                    "trail_start_after_tp1": TRAIL_START_AFTER_TP1,
                    "trail_update_min_secs": TRAIL_UPDATE_MIN_S
                },
                # v2.1: PROFIT PROTECTION STATS - track effectiveness
                "protection_stats": {
                    "breakeven_triggers": self.breakeven_triggers,
                    "tp1_hits": self.tp1_hits,
                    "trailing_updates": self.trailing_updates
                }
            }
            with open("bot_status.json", "w") as f:
                json.dump(status_data, f, indent=2)
        except Exception as e:
            logging.warning(f"Failed to export status JSON: {e}")

# ---------- main ----------
def _write_bot_pid_file(pid_path: str = BOT_PID_FILE) -> None:
    """F5: Write current PID to bot.pid at startup so external watchdog has accurate startup grace."""
    if not pid_path:
        return
    try:
        pid = os.getpid()
        tmp = f"{pid_path}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(f"{pid}\n")
        os.replace(tmp, pid_path)

        def _cleanup_pid() -> None:
            try:
                if os.path.isfile(pid_path) and open(pid_path, "r", encoding="utf-8").read().strip() == str(pid):
                    os.remove(pid_path)
            except OSError:
                pass

        import atexit
        atexit.register(_cleanup_pid)
    except OSError as e:
        logging.warning(f"⚠️ Failed to write PID file {pid_path}: {e}")


def main():
    _write_bot_pid_file(BOT_PID_FILE)
    logging.info(f"ENV -> mode={BOT_MODE}, testnet={USE_TESTNET}, api_key={'**' if API_KEY else '(missing)'}, budget={SESSION_BUDGET_USD:.2f}")
    logging.info(f"EMERGENCY SAFEGUARDS: max_drawdown={MAX_DRAWDOWN_PCT*100:.0f}%, close_on_shutdown={CLOSE_ALL_ON_SHUTDOWN}, max_pos_age={MAX_POSITION_AGE_HOURS:.0f}h, min_equity=${MIN_EQUITY_TO_TRADE:.0f}")
    
    # v2.1.3: WATCHDOG - separate thread to detect hangs and force exit
    heartbeat = {"last_update": time.time(), "alive": True}
    watchdog_timeout = 180  # 3 minutes max without heartbeat
    
    def watchdog_thread():
        """v2.1.3: Watchdog thread - monitors heartbeat and kills bot if frozen"""
        while heartbeat["alive"]:
            time.sleep(60)  # Check every 60 seconds
            if not heartbeat["alive"]:
                break
            
            elapsed = time.time() - heartbeat["last_update"]
            if elapsed > watchdog_timeout:
                logging.critical(f"🚨 WATCHDOG CRITICAL: Bot frozen for {elapsed:.0f}s! Force exiting...")
                try:
                    db_log("watchdog_force_exit", extra={"freeze_time": elapsed})
                except Exception:
                    pass
                # Force exit - this will terminate the entire process
                os._exit(1)  # Hard exit (will be restarted by start script)
            elif elapsed > 120:  # Warning after 2 minutes
                logging.warning(f"⚠️ WATCHDOG WARNING: No heartbeat for {elapsed:.0f}s (will force exit at {watchdog_timeout}s)")
    
    # Start watchdog thread
    watchdog = threading.Thread(target=watchdog_thread, daemon=True, name="Watchdog")
    watchdog.start()
    logging.info("🛡️ Watchdog thread started (timeout: 180s)")
    
    db_init(DB_PATH)
    ex = Exchange()
    tr = Trader(ex)
    if ADOPT_EXTERNAL:
        tr.adopt_positions()

    iter_durations: List[float] = []  # perf/fast-loop
    while True:
        try:
            # v2.1.3: HEARTBEAT - update timestamp so watchdog knows we're alive
            heartbeat["last_update"] = time.time()
            
            # v1.5: Increment iteration counter (shows bot is alive on dashboard)
            tr.iteration_count += 1
            
            # v1.9.9: Loop start timestamp
            loop_start = time.time()

            # perf/fast-loop: new iteration -> drop cached market data, keep last stats
            try:
                ex.begin_iteration()
            except Exception as e:
                logging.debug(f"perf: begin_iteration failed: {e}")
            
            # v2.1: CONNECTION HEALTH CHECK - enter degraded mode if needed
            connection_ok = tr.check_connection_health()
            if not connection_ok:
                logging.warning("⚠️ Connection degraded - skipping trading, will retry in 30s")
                time.sleep(30)  # Wait longer between retries when connection is bad
                heartbeat["last_update"] = time.time()  # Update after sleep
                continue
            
            # v1.1: Check emergency conditions first
            if tr.check_emergency_conditions():
                logging.critical("Emergency shutdown triggered - stopping bot")
                break
            
            # v1.9.8 FIX: STOP LOOP if emergency_mode (e.g., max drawdown)
            if tr.emergency_mode:
                logging.critical("⛔ Emergency mode active - stopping bot completely")
                break
            
            # Normal operation - with per-symbol timeout protection
            for sym in ex.symbols:
                try:
                    # v2.1: Skip trading in degraded mode (only monitor positions)
                    if tr.degraded_mode:
                        continue
                    
                    # v2.1.3: Update heartbeat before try_open
                    heartbeat["last_update"] = time.time()
                    
                    tr.try_open(sym)
                    
                    # v2.1: Track successful operations
                    tr.last_successful_api_call = time.time()
                    tr.consecutive_api_failures = 0
                    tr._consecutive_503 = 0
                    
                except (ccxt.NetworkError, ccxt.ExchangeNotAvailable, ccxt.RequestTimeout) as e:
                    # v2.1 + feat/503-backoff: bounded backoff on 503 Service Unavailable
                    tr.consecutive_api_failures += 1
                    if is_http_503_error(e):
                        tr._consecutive_503 = getattr(tr, "_consecutive_503", 0) + 1
                        wait_s = compute_503_backoff(tr._consecutive_503)
                        logging.warning(f"🔌 Kraken 503 on {sym} (streak={tr._consecutive_503}) - backing off {wait_s:.0f}s")
                        time.sleep(wait_s)
                        break
                    logging.warning(f"🔌 Network error on {sym}: {type(e).__name__} - skipping symbol")
                    continue
                except Exception as e:
                    logging.error(f"❌ try_open failed for {sym}: {e}")
                    tr.consecutive_api_failures += 1
                    # Continue with other symbols instead of crashing
                    continue
            
            # v2.1.3: Update heartbeat before manage()
            heartbeat["last_update"] = time.time()

            # perf/fast-loop: manage() (SL/TP/trailing) always gets prices fetched right now
            try:
                ex.invalidate_tickers()
            except Exception:
                pass
            
            try:
                tr.manage()
                tr.last_successful_api_call = time.time()
                tr.consecutive_api_failures = 0
            except (ccxt.NetworkError, ccxt.ExchangeNotAvailable, ccxt.RequestTimeout) as e:
                logging.warning(f"🔌 Network error in manage(): {type(e).__name__}")
                tr.consecutive_api_failures += 1
            except Exception as e:
                logging.error(f"❌ manage() failed: {e}")
                tr.consecutive_api_failures += 1
            
            try:
                tr.heartbeat()
            except Exception as e:
                logging.error(f"❌ heartbeat() failed: {e}")
                # Heartbeat failures don't count as API failures
            
            # v1.9.9: Log if iteration took too long (potential hang)
            loop_duration = time.time() - loop_start

            # perf/fast-loop: iteration timing stats (every PERF_STATS_EVERY iterations or when slow)
            try:
                iter_durations.append(loop_duration)
                del iter_durations[:-100]
                if isinstance(ex.x, CachedExchangeProxy):
                    cur_stats = dict(ex.x._stats)
                    cur_stats["_cache_hits"] = [ex.x._hits, 0.0]
                else:
                    cur_stats = {}
                if (PERF_STATS_EVERY > 0 and tr.iteration_count % PERF_STATS_EVERY == 0) or loop_duration > 20:
                    med = statistics.median(iter_durations)
                    logging.info(f"⏱️ PERF iter #{tr.iteration_count}: {loop_duration:.1f}s (median last {len(iter_durations)}: {med:.1f}s) | {format_api_stats(cur_stats)}")
            except Exception as e:
                logging.debug(f"perf stats failed: {e}")
            if loop_duration > 30:
                logging.warning(f"⏱️ Slow iteration: {loop_duration:.1f}s (normal ~{POLL_SECONDS}s)")
            
            # v2.1: Force iteration timeout - if loop takes >120s, something is hanging
            if loop_duration > 120:
                logging.error(f"🚨 ITERATION TIMEOUT: {loop_duration:.0f}s - forcing next iteration")
                db_log("iteration_timeout", extra={"duration": loop_duration})
                
        except KeyboardInterrupt:
            logging.info("Interrupted by user.")
            # v1.1: Close all positions on shutdown if enabled
            if CLOSE_ALL_ON_SHUTDOWN and len(tr.open) > 0:
                logging.warning(f"CLOSE_ALL_ON_SHUTDOWN enabled - closing {len(tr.open)} positions...")
                for pid in list(tr.open.keys()):
                    try:
                        tr.close_all(pid)
                    except Exception as e:
                        logging.error(f"Shutdown close failed for {pid}: {e}")
            break
        except Exception as e:
            logging.error(f"loop error: {e}")
            db_log("loop_error", extra={"error": str(e)})
        
        # v2.1.3: Update heartbeat before sleep
        heartbeat["last_update"] = time.time()
        time.sleep(POLL_SECONDS)
    
    logging.info("Bot shutdown complete.")

def validate_config() -> bool:
    """v1.9.1: Validate critical configuration parameters before start"""
    errors = []
    warnings = []
    
    # Critical validation
    if SESSION_BUDGET_USD <= 0:
        errors.append(f"SESSION_BUDGET_USD must be > 0 (got {SESSION_BUDGET_USD})")
    
    if PER_TRADE_MAX_USD > SESSION_BUDGET_USD:
        errors.append(f"PER_TRADE_MAX_USD ({PER_TRADE_MAX_USD}) > SESSION_BUDGET_USD ({SESSION_BUDGET_USD})")
    
    if not (0 < RISK_PER_TRADE_PCT < 0.10):
        errors.append(f"RISK_PER_TRADE_PCT should be 0-10% (got {RISK_PER_TRADE_PCT*100:.1f}%)")
    
    if DEFAULT_LEVERAGE < 1 or DEFAULT_LEVERAGE > 50:
        errors.append(f"DEFAULT_LEVERAGE out of range 1-50 (got {DEFAULT_LEVERAGE})")
    
    if not (0 < MAX_DRAWDOWN_PCT < 1.0):
        errors.append(f"MAX_DRAWDOWN_PCT should be 0-100% (got {MAX_DRAWDOWN_PCT})")
    
    # Warnings (aggressive but not critical)
    if DEFAULT_LEVERAGE > 10:
        warnings.append(f"HIGH LEVERAGE: {DEFAULT_LEVERAGE}x (risky for altcoins)")
    
    if RISK_PER_TRADE_PCT > 0.02:
        warnings.append(f"HIGH RISK: {RISK_PER_TRADE_PCT*100:.1f}% per trade (>2% aggressive)")
    
    if MAX_DRAWDOWN_PCT > 0.15:
        warnings.append(f"HIGH DRAWDOWN LIMIT: {MAX_DRAWDOWN_PCT*100:.0f}% (>15% risky for live)")
    
    if ADAPTIVE_TRAIL_GAP < 0.005:
        warnings.append(f"TIGHT TRAIL GAP: {ADAPTIVE_TRAIL_GAP*100:.2f}% (<0.5% may overtrade)")
    
    if USE_FIXED_TARGETS and FIXED_SL_PCT > FIXED_TP_PCT:
        warnings.append(f"SL ({FIXED_SL_PCT*100:.1f}%) > TP ({FIXED_TP_PCT*100:.1f}%) - poor R:R")
    
    if len(SYMBOLS) == 0:
        errors.append("No SYMBOLS configured")
    
    # BTC/ETH fee warning
    high_fee_symbols = [s for s in SYMBOLS if 'BTC' in s or 'ETH' in s]
    if high_fee_symbols:
        warnings.append(f"BTC/ETH in symbols: {high_fee_symbols} - high fees may reduce profits")
    
    # Log results
    if errors:
        logging.error("❌ CONFIGURATION ERRORS:")
        for err in errors:
            logging.error(f"  • {err}")
        return False
    
    if warnings:
        logging.warning("⚠️ CONFIGURATION WARNINGS:")
        for warn in warnings:
            logging.warning(f"  • {warn}")
    
    # Log validation summary
    logging.info("✅ Configuration validation passed")
    logging.info(f"  Budget: ${SESSION_BUDGET_USD:.0f} | Max/trade: ${PER_TRADE_MAX_USD:.0f}")
    logging.info(f"  Risk: {RISK_PER_TRADE_PCT*100:.2f}% | Leverage: {DEFAULT_LEVERAGE}x")
    logging.info(f"  Drawdown limit: {MAX_DRAWDOWN_PCT*100:.0f}% | Trail gap: {ADAPTIVE_TRAIL_GAP*100:.1f}%")
    logging.info(f"  Symbols: {len(SYMBOLS)} | Blacklist: {len(BLACKLIST_SYMBOLS)}")
    
    return True

if __name__ == "__main__":
    setup_logger(LOG_LEVEL)
    
    # v1.9.1: Validate configuration before starting
    if not validate_config():
        logging.error("❌ Bot startup aborted due to configuration errors")
        sys.exit(1)
    
    main()
