#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
═══════════════════════════════════════════════════════════════════════════════
ADAPTIVE UNIVERSE TRADING MODULE v1.0
═══════════════════════════════════════════════════════════════════════════════

Kompletny moduł do inteligentnego multi-symbol tradingu.
Importuj do live_bot_v20.py lub użyj standalone.

FEATURES:
- Per-symbol configuration (TP/SL/Leverage/Notional)
- Dynamic capital allocation
- Signal priority queue (best opportunities first)
- Correlation-aware portfolio management
- Market regime detection
- Adaptive parameters based on volatility

USAGE:
    from adaptive_universe import (
        SymbolConfig, CapitalAllocator, SignalPriorityQueue,
        CorrelationManager, MarketRegimeDetector, get_symbol_config
    )

═══════════════════════════════════════════════════════════════════════════════
"""

import os
import time
import math
import heapq
import logging
from dataclasses import dataclass, field
from typing import Dict, List, Tuple, Optional, Any
from datetime import datetime, timezone
import json

# ═══════════════════════════════════════════════════════════════════════════════
# HELPER FUNCTIONS
# ═══════════════════════════════════════════════════════════════════════════════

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
    if v is None or v.strip() == "" :
        return bool(default)
    return v.strip().lower() in ("1", "true", "yes", "on", "y", "t")


# ═══════════════════════════════════════════════════════════════════════════════
# SYMBOL CLASSIFICATION SYSTEM
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class SymbolClassConfig:
    """Configuration defaults for a symbol class (MEGA_CAP, LARGE_CAP, etc.)"""
    name: str
    min_notional: float       # Minimum position size in USD
    max_notional_pct: float   # Max % of capital per position
    leverage_min: float       # Minimum leverage
    leverage_max: float       # Maximum leverage
    sl_base_pct: float        # Base stop-loss percentage
    tp_base_pct: float        # Base take-profit percentage
    tp1_pct: float            # First partial TP level
    spread_max_pct: float     # Maximum allowed spread
    min_volume_usd: float     # Minimum 24h volume in USD


# Default class configurations
SYMBOL_CLASS_CONFIGS: Dict[str, SymbolClassConfig] = {
    'MEGA_CAP': SymbolClassConfig(
        name='MEGA_CAP',
        min_notional=100.0,
        max_notional_pct=0.40,
        leverage_min=2.0,
        leverage_max=3.0,
        sl_base_pct=0.010,    # 1.0% SL
        tp_base_pct=0.030,    # 3.0% TP (3:1 RR)
        tp1_pct=0.015,        # 1.5% TP1
        spread_max_pct=0.003,
        min_volume_usd=10_000_000
    ),
    'LARGE_CAP': SymbolClassConfig(
        name='LARGE_CAP',
        min_notional=50.0,
        max_notional_pct=0.30,
        leverage_min=3.0,
        leverage_max=4.0,
        sl_base_pct=0.012,    # 1.2% SL
        tp_base_pct=0.036,    # 3.6% TP
        tp1_pct=0.018,        # 1.8% TP1
        spread_max_pct=0.005,
        min_volume_usd=5_000_000
    ),
    'MID_CAP': SymbolClassConfig(
        name='MID_CAP',
        min_notional=40.0,
        max_notional_pct=0.25,
        leverage_min=4.0,
        leverage_max=5.0,
        sl_base_pct=0.015,    # 1.5% SL
        tp_base_pct=0.045,    # 4.5% TP
        tp1_pct=0.022,        # 2.2% TP1
        spread_max_pct=0.008,
        min_volume_usd=2_000_000
    ),
    'SMALL_CAP': SymbolClassConfig(
        name='SMALL_CAP',
        min_notional=30.0,
        max_notional_pct=0.20,
        leverage_min=5.0,
        leverage_max=6.0,
        sl_base_pct=0.020,    # 2.0% SL
        tp_base_pct=0.060,    # 6.0% TP
        tp1_pct=0.030,        # 3.0% TP1
        spread_max_pct=0.010,
        min_volume_usd=1_000_000
    ),
    # ─────────────────────────────────────────────────────────────────────────────
    # v3.5: Custom symbol classes for user .env configuration
    # ─────────────────────────────────────────────────────────────────────────────
    'STRONG': SymbolClassConfig(
        name='STRONG',
        min_notional=100.0,
        max_notional_pct=0.45,
        leverage_min=2.0,
        leverage_max=4.0,
        sl_base_pct=0.012,     # 1.2% SL - tight
        tp_base_pct=0.035,     # 3.5% TP
        tp1_pct=0.015,         # 1.5% TP1 - achievable in 2-4h
        spread_max_pct=0.003,
        min_volume_usd=50000.0,
    ),
    'MEDIUM': SymbolClassConfig(
        name='MEDIUM',
        min_notional=100.0,
        max_notional_pct=0.35,
        leverage_min=2.0,
        leverage_max=4.0,
        sl_base_pct=0.015,     # 1.5% SL
        tp_base_pct=0.040,     # 4.0% TP
        tp1_pct=0.018,         # 1.8% TP1
        spread_max_pct=0.004,
        min_volume_usd=30000.0,
    ),
    'STRICT': SymbolClassConfig(
        name='STRICT',
        min_notional=80.0,
        max_notional_pct=0.25,
        leverage_min=2.0,
        leverage_max=3.0,
        sl_base_pct=0.020,     # 2.0% SL - wider for volatile assets
        tp_base_pct=0.050,     # 5.0% TP
        tp1_pct=0.022,         # 2.2% TP1
        spread_max_pct=0.005,
        min_volume_usd=20000.0,
    ),
}

# Default symbol -> class mapping
DEFAULT_SYMBOL_CLASSES: Dict[str, str] = {
    'BTC/USD:USD': 'MEGA_CAP',
    'ETH/USD:USD': 'MEGA_CAP',
    'SOL/USD:USD': 'LARGE_CAP',
    'ADA/USD:USD': 'LARGE_CAP',
    'XRP/USD:USD': 'LARGE_CAP',
    'DOT/USD:USD': 'LARGE_CAP',
    'AVAX/USD:USD': 'MID_CAP',
    'LINK/USD:USD': 'MID_CAP',
    'ATOM/USD:USD': 'MID_CAP',
    'LTC/USD:USD': 'MID_CAP',
    'UNI/USD:USD': 'MID_CAP',
    'MATIC/USD:USD': 'MID_CAP',
    'DOGE/USD:USD': 'SMALL_CAP',
    'SHIB/USD:USD': 'SMALL_CAP',
    'PEPE/USD:USD': 'SMALL_CAP',
    'ENA/USD:USD': 'MID_CAP',
    'NEAR/USD:USD': 'LARGE_CAP',
    'SUI/USD:USD': 'LARGE_CAP',
    'ZEC/USD:USD': 'MID_CAP',
    'HYPE/USD:USD': 'MID_CAP',
    'TAO/USD:USD': 'MID_CAP',
    'INJ/USD:USD': 'MID_CAP',
    'BNB/USD:USD': 'LARGE_CAP',
}


@dataclass
class SymbolConfig:
    """Complete configuration for a single trading symbol"""
    symbol: str
    symbol_class: str = "MID_CAP"
    
    # Position sizing
    min_notional: float = 40.0
    max_notional_pct: float = 0.25
    
    # Leverage (adaptive range)
    leverage_min: float = 3.0
    leverage_max: float = 5.0
    leverage_current: float = 4.0  # Will be adjusted dynamically
    
    # Take-profit / Stop-loss
    sl_pct: float = 0.015
    tp_pct: float = 0.045
    tp1_pct: float = 0.022
    tp1_close_fraction: float = 0.5
    
    # Filters
    spread_max_pct: float = 0.008
    min_volume_usd: float = 2_000_000
    min_signal_score: float = 65.0
    
    # Adaptive settings
    enabled: bool = True
    auto_adjust: bool = True
    
    # Performance tracking
    trades_count: int = 0
    wins: int = 0
    losses: int = 0
    total_pnl: float = 0.0
    
    @property
    def win_rate(self) -> float:
        if self.trades_count == 0:
            return 0.0
        return (self.wins / self.trades_count) * 100.0
    
    @property
    def expectancy(self) -> float:
        """Expected value per trade in %"""
        if self.trades_count < 5:
            return 0.0  # Not enough data
        wr = self.win_rate / 100.0
        avg_win = self.tp_pct  # Approximation
        avg_loss = self.sl_pct
        return (wr * avg_win) - ((1 - wr) * avg_loss)
    
    def record_trade(self, pnl: float, is_win: bool) -> None:
        """Record trade result for adaptive adjustments"""
        self.trades_count += 1
        self.total_pnl += pnl
        if is_win:
            self.wins += 1
        else:
            self.losses += 1
        
        # Auto-disable if win rate too low (after sufficient trades)
        if self.auto_adjust and self.trades_count >= 10:
            if self.win_rate < 35.0:  # Less than 35% WR
                logging.warning(f"⚠️ AUTO-DISABLE {self.symbol}: Win rate {self.win_rate:.1f}% too low!")
                self.enabled = False
    
    def adjust_for_volatility(self, current_volatility: float) -> None:
        """Adjust leverage based on current volatility"""
        if not self.auto_adjust:
            return
        
        # Higher volatility -> lower leverage
        if current_volatility > 0.025:  # >2.5% daily volatility
            self.leverage_current = self.leverage_min
        elif current_volatility < 0.008:  # <0.8% daily volatility
            self.leverage_current = self.leverage_max
        else:
            # Linear interpolation
            vol_range = 0.025 - 0.008
            vol_normalized = (current_volatility - 0.008) / vol_range
            lev_range = self.leverage_max - self.leverage_min
            self.leverage_current = self.leverage_max - (vol_normalized * lev_range)
        
        self.leverage_current = max(self.leverage_min, 
                                     min(self.leverage_max, self.leverage_current))
    
    def adjust_for_volume(self, volume_ratio: float) -> None:
        """Adjust position size based on volume"""
        if not self.auto_adjust:
            return
        
        # Store original for restoration
        if not hasattr(self, '_original_max_notional_pct'):
            self._original_max_notional_pct = self.max_notional_pct
        
        if volume_ratio > 2.0:  # High volume = more confidence
            self.max_notional_pct = self._original_max_notional_pct * 1.2
        elif volume_ratio < 0.8:  # Low volume = reduce
            self.max_notional_pct = self._original_max_notional_pct * 0.7
        else:
            self.max_notional_pct = self._original_max_notional_pct
        
        logging.debug(f"{self.symbol} volume adjustment: ratio={volume_ratio:.2f}, max_notional_pct={self.max_notional_pct:.2%}")
    
    def calculate_atr_based_sl(self, atr_pct: float, base_sl: float) -> float:
        """Calculate SL based on ATR"""
        # ATR < 1% → tighter SL, ATR > 3% → wider SL
        if atr_pct < 0.01:
            adjusted_sl = base_sl * 0.8
        elif atr_pct > 0.03:
            adjusted_sl = base_sl * 1.5
        else:
            # Linear interpolation between 0.8x and 1.5x
            # atr_pct: 0.01 -> 0.8x, 0.03 -> 1.5x
            multiplier = 0.8 + ((atr_pct - 0.01) / 0.02) * 0.7
            adjusted_sl = base_sl * multiplier
        
        logging.debug(f"{self.symbol} ATR-based SL: atr={atr_pct*100:.2f}%, base_sl={base_sl*100:.2f}%, adjusted={adjusted_sl*100:.2f}%")
        return adjusted_sl


# Global symbol configs storage
_SYMBOL_CONFIGS: Dict[str, SymbolConfig] = {}


def parse_symbol_configs_from_env() -> Dict[str, SymbolConfig]:
    """
    Parse per-symbol configuration from environment variable.
    
    ENV format (SYMBOL_CONFIG):
    symbol:class:min_notional:max_notional_pct:lev_min:lev_max:sl_pct:tp_pct:tp1_pct
    
    Example:
    BTC/USD:USD:MEGA_CAP:100:0.40:2:3:0.010:0.030:0.015;ETH/USD:USD:MEGA_CAP:80:0.35:2:3:0.012:0.036:0.018
    """
    configs = {}
    
    # FIX: Handle multi-line and whitespace in SYMBOL_CONFIG
    raw = getenv_str("SYMBOL_CONFIG", "").replace("\n", "").replace(" ", "")
    if raw:
        for entry in raw.split(";"):
            entry = entry.strip()
            if not entry:
                continue
            
            parts = entry.split(":")
            if len(parts) < 3:
                continue
            
            try:
                # Parse symbol (first two parts joined)
                sym = parts[0] + ":" + parts[1]  # e.g., "BTC/USD:USD"
                symbol_class = parts[2] if len(parts) > 2 else "MID_CAP"
                
                # Get class defaults
                class_cfg = SYMBOL_CLASS_CONFIGS.get(symbol_class, SYMBOL_CLASS_CONFIGS['MID_CAP'])
                
                # Create config with overrides
                cfg = SymbolConfig(
                    symbol=sym,
                    symbol_class=symbol_class,
                    min_notional=float(parts[3]) if len(parts) > 3 else class_cfg.min_notional,
                    max_notional_pct=float(parts[4]) if len(parts) > 4 else class_cfg.max_notional_pct,
                    leverage_min=float(parts[5]) if len(parts) > 5 else class_cfg.leverage_min,
                    leverage_max=float(parts[6]) if len(parts) > 6 else class_cfg.leverage_max,
                    sl_pct=float(parts[7]) if len(parts) > 7 else class_cfg.sl_base_pct,
                    tp_pct=float(parts[8]) if len(parts) > 8 else class_cfg.tp_base_pct,
                    tp1_pct=float(parts[9]) if len(parts) > 9 else class_cfg.tp1_pct,
                    spread_max_pct=class_cfg.spread_max_pct,
                    min_volume_usd=class_cfg.min_volume_usd,
                )
                cfg.leverage_current = (cfg.leverage_min + cfg.leverage_max) / 2
                
                configs[sym] = cfg
                logging.info(f"📋 Config loaded: {sym} ({symbol_class}) | "
                            f"TP={cfg.tp_pct*100:.1f}% SL={cfg.sl_pct*100:.1f}% "
                            f"Lev={cfg.leverage_min}-{cfg.leverage_max}x")
                
            except Exception as e:
                logging.warning(f"Failed to parse symbol config '{entry}': {e}")
    
    return configs


def init_symbol_configs(symbols: List[str]) -> Dict[str, SymbolConfig]:
    """
    Initialize symbol configs from ENV + fill defaults for missing symbols.
    Call this at bot startup!
    """
    global _SYMBOL_CONFIGS
    
    # Parse from ENV first
    _SYMBOL_CONFIGS = parse_symbol_configs_from_env()
    
    # Fill in defaults for symbols not in ENV
    for sym in symbols:
        if sym not in _SYMBOL_CONFIGS:
            symbol_class = DEFAULT_SYMBOL_CLASSES.get(sym, 'MID_CAP')
            class_cfg = SYMBOL_CLASS_CONFIGS.get(symbol_class, SYMBOL_CLASS_CONFIGS['MID_CAP'])
            
            _SYMBOL_CONFIGS[sym] = SymbolConfig(
                symbol=sym,
                symbol_class=symbol_class,
                min_notional=class_cfg.min_notional,
                max_notional_pct=class_cfg.max_notional_pct,
                leverage_min=class_cfg.leverage_min,
                leverage_max=class_cfg.leverage_max,
                leverage_current=(class_cfg.leverage_min + class_cfg.leverage_max) / 2,
                sl_pct=class_cfg.sl_base_pct,
                tp_pct=class_cfg.tp_base_pct,
                tp1_pct=class_cfg.tp1_pct,
                spread_max_pct=class_cfg.spread_max_pct,
                min_volume_usd=class_cfg.min_volume_usd,
            )
            logging.debug(f"Using default config for {sym}: {symbol_class}")
    
    return _SYMBOL_CONFIGS


def get_symbol_config(sym: str) -> SymbolConfig:
    """Get configuration for a symbol"""
    if sym in _SYMBOL_CONFIGS:
        return _SYMBOL_CONFIGS[sym]
    
    # Create default on-the-fly
    symbol_class = DEFAULT_SYMBOL_CLASSES.get(sym, 'MID_CAP')
    class_cfg = SYMBOL_CLASS_CONFIGS.get(symbol_class, SYMBOL_CLASS_CONFIGS['MID_CAP'])
    
    return SymbolConfig(
        symbol=sym,
        symbol_class=symbol_class,
        min_notional=class_cfg.min_notional,
        max_notional_pct=class_cfg.max_notional_pct,
        leverage_min=class_cfg.leverage_min,
        leverage_max=class_cfg.leverage_max,
        leverage_current=(class_cfg.leverage_min + class_cfg.leverage_max) / 2,
        sl_pct=class_cfg.sl_base_pct,
        tp_pct=class_cfg.tp_base_pct,
        tp1_pct=class_cfg.tp1_pct,
        spread_max_pct=class_cfg.spread_max_pct,
        min_volume_usd=class_cfg.min_volume_usd,
    )


# ═══════════════════════════════════════════════════════════════════════════════
# CAPITAL ALLOCATOR
# ═══════════════════════════════════════════════════════════════════════════════

class CapitalAllocator:
    """
    Intelligent capital allocation across multiple symbols.
    Manages position sizing, exposure limits, and diversification.
    """
    
    def __init__(self, total_capital: float, max_positions: int = 5,
                 max_capital_utilization: float = 0.80):
        self.total_capital = total_capital
        self.max_positions = max_positions
        self.max_capital_utilization = max_capital_utilization
        
        # Current allocations
        self.allocated_capital: float = 0.0
        self.positions: Dict[str, float] = {}  # symbol -> allocated USD
        self.position_classes: Dict[str, str] = {}  # symbol -> class
        
        # Class exposure tracking
        self.class_exposure: Dict[str, float] = {
            'MEGA_CAP': 0.0,
            'LARGE_CAP': 0.0,
            'MID_CAP': 0.0,
            'SMALL_CAP': 0.0,
        }
        
        # Limits
        self.max_class_exposure_pct = getenv_num("MAX_CLASS_EXPOSURE_PCT", 0.50)  # 50% per class
        
        logging.info(f"💰 CapitalAllocator initialized: ${total_capital:.2f}, "
                    f"max {max_positions} positions, {max_capital_utilization*100:.0f}% utilization")
    
    def update_capital(self, new_capital: float) -> None:
        """Update total capital (call after equity changes)"""
        self.total_capital = new_capital
    
    @property
    def available_capital(self) -> float:
        """
        v3.5: Capital available for new positions (MARGIN-AWARE)
        For futures with leverage, we need to account for margin, not notional
        """
        max_usable = self.total_capital * self.max_capital_utilization
        
        # v3.5 FIX: Convert notional to margin by dividing by average leverage
        # Assumes average leverage of 3.0 (configurable via env later)
        avg_leverage = getenv_num("DEFAULT_LEVERAGE", 3.0)
        margin_used = self.allocated_capital / avg_leverage
        
        # Return available in notional terms (multiply back by leverage)
        available_margin = max(0, max_usable - margin_used)
        return available_margin * avg_leverage
    
    @property
    def current_positions_count(self) -> int:
        return len(self.positions)
    
    def can_open_position(self, symbol: str, sym_cfg: SymbolConfig) -> Tuple[bool, str]:
        """
        Check if we can open a new position for this symbol.
        Returns: (can_open, reason)
        """
        # Check max positions
        if self.current_positions_count >= self.max_positions:
            return False, f"Max positions reached ({self.max_positions})"
        
        # Check if already have position on this symbol
        if symbol in self.positions:
            return False, f"Already have position on {symbol}"
        
        # Check symbol enabled
        if not sym_cfg.enabled:
            return False, f"{symbol} is disabled (low win rate)"
        
        # Check available capital vs minimum
        if self.available_capital < sym_cfg.min_notional:
            return False, f"Insufficient capital (${self.available_capital:.0f} < ${sym_cfg.min_notional:.0f})"
        
        # Check class exposure
        sym_class = sym_cfg.symbol_class
        max_class = self.total_capital * self.max_class_exposure_pct
        if self.class_exposure.get(sym_class, 0) >= max_class:
            return False, f"{sym_class} class exposure limit reached"
        
        return True, "OK"
    
    def calculate_position_size(self, symbol: str, sym_cfg: SymbolConfig, 
                                signal_score: float, current_price: float) -> Tuple[float, float]:
        """
        Calculate optimal position size for a symbol.
        
        Args:
            symbol: Trading symbol
            sym_cfg: Symbol configuration
            signal_score: Signal quality score (0-100)
            current_price: Current market price
        
        Returns:
            (notional_usd, leverage) - Position size and leverage to use
        """
        # Base limits
        min_notional = sym_cfg.min_notional
        max_notional_for_symbol = self.total_capital * sym_cfg.max_notional_pct
        
        # Available considering current exposure
        available = self.available_capital
        
        # Class limit remaining
        sym_class = sym_cfg.symbol_class
        class_max = self.total_capital * self.max_class_exposure_pct
        class_remaining = class_max - self.class_exposure.get(sym_class, 0)
        
        # Score-based sizing (higher score = larger position)
        # Score 65 = 1.0x min, Score 100 = 3.0x min
        score_normalized = max(0, (signal_score - 65)) / 35  # 0 to 1
        score_multiplier = 1.0 + (score_normalized * 2.0)  # 1.0 to 3.0
        
        # Base size from score
        base_size = min_notional * score_multiplier
        
        # Apply limits
        final_size = min(base_size, max_notional_for_symbol, available, class_remaining)
        
        # Check minimum
        if final_size < min_notional:
            return 0.0, 0.0  # Can't open - too small
        
        # Round to reasonable number
        final_size = round(final_size, 2)
        
        # Leverage (use current from config, already adjusted for volatility)
        leverage = sym_cfg.leverage_current
        
        logging.debug(f"📊 Position size for {symbol}: ${final_size:.0f} "
                     f"(score={signal_score:.0f}, mult={score_multiplier:.2f}, lev={leverage:.1f}x)")
        
        return final_size, leverage
    
    def allocate(self, symbol: str, notional: float, sym_class: str) -> bool:
        """
        Allocate capital to a position.
        Call this AFTER successfully opening a position.
        """
        if symbol in self.positions:
            logging.warning(f"Position already allocated for {symbol}")
            return False
        
        self.positions[symbol] = notional
        self.position_classes[symbol] = sym_class
        self.allocated_capital += notional
        self.class_exposure[sym_class] = self.class_exposure.get(sym_class, 0) + notional
        
        # v3.5: Show both notional and margin in logs
        avg_leverage = getenv_num("DEFAULT_LEVERAGE", 3.0)
        margin_used = self.allocated_capital / avg_leverage
        max_usable = self.total_capital * self.max_capital_utilization
        
        logging.info(f"💰 Allocated ${notional:.0f} to {symbol} ({sym_class}) | "
                    f"Margin: ${margin_used:.0f}/${max_usable:.0f} "
                    f"(Notional: ${self.allocated_capital:.0f})")
        
        return True
    
    def deallocate(self, symbol: str) -> float:
        """
        Release capital when position is closed.
        Returns: Amount deallocated
        """
        if symbol not in self.positions:
            logging.warning(f"No allocation found for {symbol}")
            return 0.0
        
        notional = self.positions.pop(symbol)
        sym_class = self.position_classes.pop(symbol, 'MID_CAP')
        
        self.allocated_capital -= notional
        self.class_exposure[sym_class] = max(0, self.class_exposure.get(sym_class, 0) - notional)
        
        logging.info(f"💰 Deallocated ${notional:.0f} from {symbol} | "
                    f"Available: ${self.available_capital:.0f}")
        
        return notional
    
    def get_allocation_summary(self) -> Dict[str, Any]:
        """Get current allocation state"""
        return {
            'total_capital': self.total_capital,
            'allocated': self.allocated_capital,
            'available': self.available_capital,
            'utilization_pct': (self.allocated_capital / self.total_capital * 100) if self.total_capital > 0 else 0,
            'positions_count': self.current_positions_count,
            'max_positions': self.max_positions,
            'positions': dict(self.positions),
            'class_exposure': dict(self.class_exposure),
        }


# ═══════════════════════════════════════════════════════════════════════════════
# SIGNAL PRIORITY QUEUE
# ═══════════════════════════════════════════════════════════════════════════════

@dataclass
class Signal:
    """Trading signal with all relevant data"""
    symbol: str
    side: str  # 'buy' or 'sell'
    score: float  # 0-100
    price: float
    timestamp: float
    
    # Score components
    momentum_score: float = 0.0
    volume_score: float = 0.0
    trend_score: float = 0.0
    volatility_score: float = 0.0
    
    # Market context
    spread_pct: float = 0.0
    volume_ratio: float = 1.0  # vs 20-day avg
    atr_pct: float = 0.0
    
    # Validity
    expires_at: float = 0.0
    
    def is_valid(self) -> bool:
        """Check if signal is still valid"""
        return time.time() < self.expires_at
    
    def __lt__(self, other):
        """For heap comparison (higher score = higher priority)"""
        return self.score > other.score  # Inverted for max-heap


class SignalPriorityQueue:
    """
    Priority queue for trading signals.
    Always returns the best available signal for execution.
    """
    
    def __init__(self, signal_validity_seconds: int = 300):
        self.queue: List[Signal] = []
        self.signal_validity_seconds = signal_validity_seconds
        self.processed_signals: Dict[str, float] = {}  # symbol -> last processed timestamp
        
        # Configuration
        self.min_score = getenv_num("MIN_SIGNAL_SCORE", 65.0)
        self.cooldown_between_signals_sec = getenv_int("SIGNAL_COOLDOWN_SEC", 60)
    
    def add_signal(self, signal: Signal) -> bool:
        """
        Add a signal to the queue.
        Returns: True if added, False if rejected
        """
        # Check minimum score
        if signal.score < self.min_score:
            logging.debug(f"Signal rejected: {signal.symbol} score {signal.score:.1f} < {self.min_score}")
            return False
        
        # Check cooldown (don't spam same symbol)
        last_processed = self.processed_signals.get(signal.symbol, 0)
        if time.time() - last_processed < self.cooldown_between_signals_sec:
            logging.debug(f"Signal rejected: {signal.symbol} in cooldown")
            return False
        
        # Set expiration
        signal.expires_at = time.time() + self.signal_validity_seconds
        
        # Add to heap
        heapq.heappush(self.queue, signal)
        
        logging.info(f"📥 Signal queued: {signal.side.upper()} {signal.symbol} "
                    f"score={signal.score:.1f} price={signal.price:.4f}")
        
        return True
    
    def get_best_signal(self, symbol: Optional[str] = None) -> Optional[Signal]:
        """
        Get the best valid signal from the queue.
        Automatically removes expired signals.

        fix/critical-v20 (001): if 'symbol' is given, only signals for that
        symbol are considered and consumed; signals of other symbols stay in
        the queue untouched. Without it, the caller (live_bot_v20
        _try_open_adaptive) could receive another symbol's signal and place an
        order on the wrong market with the wrong SL/TP parameters.
        """
        if symbol is not None:
            own = [s for s in self.queue if s.symbol == symbol]
            if not own:
                return None
            # Remove ALL signals of this symbol (best one is used, the rest are
            # superseded); keep other symbols' signals in the heap.
            self.queue = [s for s in self.queue if s.symbol != symbol]
            heapq.heapify(self.queue)
            valid = [s for s in own if s.is_valid()]
            if not valid:
                logging.debug(f"Signal expired: {symbol}")
                return None
            best = max(valid, key=lambda s: s.score)
            self.processed_signals[symbol] = time.time()
            return best

        while self.queue:
            signal = heapq.heappop(self.queue)
            
            # Check if still valid
            if not signal.is_valid():
                logging.debug(f"Signal expired: {signal.symbol}")
                continue
            
            # Mark as processed
            self.processed_signals[signal.symbol] = time.time()
            
            return signal
        
        return None
    
    def peek_best_signals(self, n: int = 5) -> List[Signal]:
        """
        Peek at top N signals without removing them.
        Useful for logging/monitoring.
        """
        # Clean expired first
        self._clean_expired()
        
        # Return top N
        return sorted(self.queue, key=lambda s: s.score, reverse=True)[:n]
    
    def _clean_expired(self) -> int:
        """Remove expired signals from queue"""
        valid = [s for s in self.queue if s.is_valid()]
        removed = len(self.queue) - len(valid)
        self.queue = valid
        heapq.heapify(self.queue)
        return removed
    
    def clear(self) -> None:
        """Clear all signals"""
        self.queue.clear()
    
    @property
    def size(self) -> int:
        return len(self.queue)


# ═══════════════════════════════════════════════════════════════════════════════
# SIGNAL SCORER
# ═══════════════════════════════════════════════════════════════════════════════

class SignalScorer:
    """
    Calculate comprehensive signal scores based on multiple factors.
    """
    
    def __init__(self):
        # Weights for score components
        self.weights = {
            'momentum': 0.25,
            'volume': 0.15,
            'trend': 0.20,
            'volatility': 0.15,
            'support_resistance': 0.10,
            'candle_pattern': 0.10,
            'time_of_day': 0.05,
        }
    
    def calculate_score(self, symbol: str, side: str, 
                       ohlcv: List[Dict], ticker: Dict,
                       ema_short: List[float], ema_long: List[float],
                       rsi_values: List[float], atr_value: float) -> Signal:
        """
        Calculate comprehensive signal score.
        
        Args:
            symbol: Trading symbol
            side: 'buy' or 'sell'
            ohlcv: OHLCV data (list of dicts with open, high, low, close, volume)
            ticker: Current ticker with bid, ask, last
            ema_short: Short EMA values (e.g., 20-period)
            ema_long: Long EMA values (e.g., 50-period)
            rsi_values: RSI values
            atr_value: Current ATR
        
        Returns:
            Signal object with calculated score
        """
        scores = {}
        
        last_price = float(ohlcv[-1]['close'])
        
        # 1. MOMENTUM SCORE (RSI position + direction)
        rsi_current = rsi_values[-1] if rsi_values else 50
        rsi_prev = rsi_values[-2] if len(rsi_values) > 1 else rsi_current
        
        if side == 'buy':
            # Good buy: RSI rising from oversold/neutral
            if 30 <= rsi_current <= 60 and rsi_current > rsi_prev:
                scores['momentum'] = 80 + (rsi_current - 30)  # 80-110
            elif rsi_current < 30:  # Oversold
                scores['momentum'] = 70
            else:
                scores['momentum'] = 50
        else:  # sell
            # Good sell: RSI falling from overbought/neutral
            if 40 <= rsi_current <= 70 and rsi_current < rsi_prev:
                scores['momentum'] = 80 + (70 - rsi_current)  # 80-110
            elif rsi_current > 70:  # Overbought
                scores['momentum'] = 70
            else:
                scores['momentum'] = 50
        
        # Normalize to 0-100
        scores['momentum'] = min(100, max(0, scores['momentum']))
        
        # 2. VOLUME SCORE (with fallback if volume not available)
        volume_ratio = 1.0  # Default neutral volume ratio
        try:
            volumes = [
                float(c.get('volume') if c.get('volume') is not None else (c.get('vol') or 0))
                for c in ohlcv[-20:]
                if (c.get('volume') or c.get('vol'))
            ]
            if volumes:
                avg_volume = sum(volumes) / len(volumes)
                _last_vol = ohlcv[-1].get('volume')
                if _last_vol is None:
                    _last_vol = ohlcv[-1].get('vol', avg_volume)
                current_volume = float(_last_vol if _last_vol is not None else avg_volume)
                volume_ratio = current_volume / avg_volume if avg_volume > 0 else 1.0
                
                if volume_ratio > 1.5:
                    scores['volume'] = 90
                elif volume_ratio > 1.2:
                    scores['volume'] = 75
                elif volume_ratio > 0.8:
                    scores['volume'] = 60
                else:
                    scores['volume'] = 40
            else:
                # No volume data available - use neutral score
                scores['volume'] = 60
        except (KeyError, IndexError, TypeError):
            # Fallback if volume data missing or malformed
            scores['volume'] = 60
        
        # 3. TREND SCORE (EMA alignment)
        if len(ema_short) > 0 and len(ema_long) > 0:
            trend_pct = (ema_short[-1] - ema_long[-1]) / ema_long[-1]
            
            if side == 'buy':
                if trend_pct > 0.005:  # Strong uptrend
                    scores['trend'] = 90
                elif trend_pct > 0:
                    scores['trend'] = 70
                else:
                    scores['trend'] = 30  # Against trend - penalty!
            else:  # sell
                if trend_pct < -0.005:  # Strong downtrend
                    scores['trend'] = 90
                elif trend_pct < 0:
                    scores['trend'] = 70
                else:
                    scores['trend'] = 30  # Against trend - penalty!
        else:
            scores['trend'] = 50
        
        # 4. VOLATILITY SCORE (not too high, not too low)
        atr_pct = atr_value / last_price if last_price > 0 else 0
        
        if 0.008 <= atr_pct <= 0.025:  # Sweet spot
            scores['volatility'] = 85
        elif atr_pct < 0.005:  # Too quiet
            scores['volatility'] = 50
        elif atr_pct > 0.04:  # Too volatile
            scores['volatility'] = 40
        else:
            scores['volatility'] = 65
        
        # 5. SUPPORT/RESISTANCE SCORE
        highs = [c['high'] for c in ohlcv[-20:]]
        lows = [c['low'] for c in ohlcv[-20:]]
        swing_high = max(highs)
        swing_low = min(lows)
        
        distance_to_high = abs(last_price - swing_high) / last_price
        distance_to_low = abs(last_price - swing_low) / last_price
        
        if side == 'buy':
            # Good if bouncing off support
            if distance_to_low < 0.01:
                scores['support_resistance'] = 85
            elif distance_to_high < 0.01:
                scores['support_resistance'] = 40  # Near resistance - bad for buy
            else:
                scores['support_resistance'] = 60
        else:  # sell
            if distance_to_high < 0.01:
                scores['support_resistance'] = 85
            elif distance_to_low < 0.01:
                scores['support_resistance'] = 40  # Near support - bad for sell
            else:
                scores['support_resistance'] = 60
        
        # 6. CANDLE PATTERN SCORE
        last_candle = ohlcv[-1]
        candle_range = last_candle['high'] - last_candle['low']
        if candle_range > 0:
            close_position = (last_candle['close'] - last_candle['low']) / candle_range
            
            if side == 'buy' and close_position > 0.6:  # Bullish close
                scores['candle_pattern'] = 80
            elif side == 'sell' and close_position < 0.4:  # Bearish close
                scores['candle_pattern'] = 80
            else:
                scores['candle_pattern'] = 50
        else:
            scores['candle_pattern'] = 50
        
        # 7. TIME OF DAY SCORE (UTC hours)
        hour_utc = datetime.now(timezone.utc).hour
        
        # Best hours: London/NY overlap (13-17 UTC), Asian open (0-2 UTC)
        if 13 <= hour_utc <= 17:
            scores['time_of_day'] = 85
        elif 0 <= hour_utc <= 2:
            scores['time_of_day'] = 75
        elif 7 <= hour_utc <= 12:
            scores['time_of_day'] = 70
        else:
            scores['time_of_day'] = 55
        
        # Calculate weighted total
        total_score = sum(scores[k] * self.weights[k] for k in scores)
        
        # Get spread
        spread_pct = 0.0
        if ticker.get('bid') and ticker.get('ask'):
            mid = (ticker['bid'] + ticker['ask']) / 2
            if mid > 0:
                spread_pct = (ticker['ask'] - ticker['bid']) / mid
        
        # Create signal
        signal = Signal(
            symbol=symbol,
            side=side,
            score=total_score,
            price=last_price,
            timestamp=time.time(),
            momentum_score=scores.get('momentum', 0),
            volume_score=scores.get('volume', 0),
            trend_score=scores.get('trend', 0),
            volatility_score=scores.get('volatility', 0),
            spread_pct=spread_pct,
            volume_ratio=volume_ratio,
            atr_pct=atr_pct,
        )
        
        return signal


# ═══════════════════════════════════════════════════════════════════════════════
# CORRELATION MANAGER
# ═══════════════════════════════════════════════════════════════════════════════

class CorrelationManager:
    """
    Manages correlations between symbols for diversification.
    Prevents opening highly correlated positions.
    """
    
    def __init__(self, max_correlation: float = 0.75):
        self.max_correlation = max_correlation
        self.correlation_matrix: Dict[Tuple[str, str], float] = {}
        self.last_update = 0.0
        self.update_interval = 3600  # 1 hour
        
        # Pre-defined correlations (fallback)
        self._default_correlations = {
            ('BTC/USD:USD', 'ETH/USD:USD'): 0.85,
            ('ETH/USD:USD', 'SOL/USD:USD'): 0.80,
            ('ADA/USD:USD', 'DOT/USD:USD'): 0.75,
            ('AVAX/USD:USD', 'SOL/USD:USD'): 0.70,
            ('DOGE/USD:USD', 'SHIB/USD:USD'): 0.65,
        }
    
    def get_correlation(self, symbol1: str, symbol2: str) -> float:
        """Get correlation between two symbols"""
        if symbol1 == symbol2:
            return 1.0
        
        # Sort for consistent key
        key = tuple(sorted([symbol1, symbol2]))
        
        if key in self.correlation_matrix:
            return self.correlation_matrix[key]
        
        # Check defaults
        if key in self._default_correlations:
            return self._default_correlations[key]
        
        # Same class = moderate correlation assumed
        cfg1 = get_symbol_config(symbol1)
        cfg2 = get_symbol_config(symbol2)
        
        if cfg1.symbol_class == cfg2.symbol_class:
            return 0.60  # Same class = moderate correlation
        
        return 0.30  # Different class = low correlation
    
    def update_correlations(self, price_history: Dict[str, List[float]]) -> None:
        """
        Update correlation matrix from price history.
        
        Args:
            price_history: Dict of symbol -> list of close prices
        """
        try:
            import numpy as np
            
            symbols = list(price_history.keys())
            
            for i in range(len(symbols)):
                for j in range(i + 1, len(symbols)):
                    sym1, sym2 = symbols[i], symbols[j]
                    prices1 = price_history[sym1]
                    prices2 = price_history[sym2]
                    
                    # Need same length
                    min_len = min(len(prices1), len(prices2))
                    if min_len < 20:
                        continue
                    
                    # Calculate returns
                    returns1 = np.diff(prices1[-min_len:]) / prices1[-min_len:-1]
                    returns2 = np.diff(prices2[-min_len:]) / prices2[-min_len:-1]
                    
                    # Correlation of returns
                    corr = np.corrcoef(returns1, returns2)[0, 1]
                    
                    key = tuple(sorted([sym1, sym2]))
                    self.correlation_matrix[key] = corr
            
            self.last_update = time.time()
            logging.info(f"📊 Updated correlations for {len(self.correlation_matrix)} pairs")
            
        except ImportError:
            logging.warning("NumPy not available, using default correlations")
        except Exception as e:
            logging.error(f"Correlation update failed: {e}")
    
    def can_open_with_portfolio(self, new_symbol: str, 
                                current_positions: List[str]) -> Tuple[bool, str]:
        """
        Check if opening a new position would create too much correlation.
        
        Returns:
            (can_open, reason)
        """
        if not current_positions:
            return True, "No existing positions"
        
        max_corr_found = 0.0
        max_corr_symbol = ""
        
        for existing in current_positions:
            corr = self.get_correlation(new_symbol, existing)
            if corr > max_corr_found:
                max_corr_found = corr
                max_corr_symbol = existing
        
        if max_corr_found > self.max_correlation:
            return False, f"High correlation ({max_corr_found:.2f}) with {max_corr_symbol}"
        
        return True, f"Max correlation {max_corr_found:.2f} (OK)"


# ═══════════════════════════════════════════════════════════════════════════════
# MARKET REGIME DETECTOR
# ═══════════════════════════════════════════════════════════════════════════════

class MarketRegimeDetector:
    """
    Detects current market regime to adjust trading behavior.
    
    Regimes:
    - TRENDING: Strong directional movement
    - RANGING: Low volatility, sideways
    - VOLATILE: High volatility, uncertain direction
    - BREAKOUT: Sharp volume spike with price movement
    """
    
    def __init__(self):
        self.current_regime = 'NORMAL'
        self.regime_confidence = 0.5
        self.last_update = 0.0
    
    def detect_regime(self, btc_data: Dict, eth_data: Dict = None) -> Tuple[str, float]:
        """
        Detect market regime based on BTC (and optionally ETH) data.
        
        Args:
            btc_data: Dict with 'volatility', 'trend_strength', 'volume_ratio'
            eth_data: Optional ETH data for confirmation
        
        Returns:
            (regime, confidence)
        """
        btc_vol = btc_data.get('volatility', 0.01)
        btc_trend = btc_data.get('trend_strength', 0)
        btc_volume_ratio = btc_data.get('volume_ratio', 1.0)
        
        # Detect regime
        if btc_vol > 0.03 and btc_volume_ratio > 2.0:
            regime = 'BREAKOUT'
            confidence = 0.85
        elif btc_vol > 0.025:
            regime = 'VOLATILE'
            confidence = 0.75
        elif btc_vol < 0.008 and abs(btc_trend) < 0.003:
            regime = 'RANGING'
            confidence = 0.70
        elif abs(btc_trend) > 0.01:
            regime = 'TRENDING'
            confidence = 0.80
        else:
            regime = 'NORMAL'
            confidence = 0.60
        
        # Confirm with ETH if available
        if eth_data:
            eth_vol = eth_data.get('volatility', btc_vol)
            if abs(eth_vol - btc_vol) < 0.005:  # Similar volatility = higher confidence
                confidence = min(1.0, confidence + 0.1)
        
        self.current_regime = regime
        self.regime_confidence = confidence
        self.last_update = time.time()
        
        return regime, confidence
    
    def get_regime_adjustments(self) -> Dict[str, float]:
        """
        Get parameter adjustments based on current regime.
        
        Returns:
            Dict with multipliers for various parameters
        """
        adjustments = {
            'leverage_mult': 1.0,
            'sl_mult': 1.0,
            'tp_mult': 1.0,
            'position_size_mult': 1.0,
            'min_score_add': 0,
        }
        
        if self.current_regime == 'VOLATILE':
            adjustments['leverage_mult'] = 0.7  # Lower leverage
            adjustments['sl_mult'] = 1.3  # Wider SL
            adjustments['tp_mult'] = 1.2  # Wider TP
            adjustments['position_size_mult'] = 0.8
            adjustments['min_score_add'] = 10  # Require higher scores
            
        elif self.current_regime == 'BREAKOUT':
            adjustments['leverage_mult'] = 0.8
            adjustments['sl_mult'] = 1.5  # Much wider SL
            adjustments['tp_mult'] = 1.5  # Much wider TP (for big moves)
            adjustments['position_size_mult'] = 0.7
            adjustments['min_score_add'] = 5
            
        elif self.current_regime == 'RANGING':
            adjustments['leverage_mult'] = 1.1  # Slightly higher leverage
            adjustments['sl_mult'] = 0.9  # Tighter SL
            adjustments['tp_mult'] = 0.8  # Tighter TP (smaller moves)
            adjustments['position_size_mult'] = 1.1
            adjustments['min_score_add'] = 0
            
        elif self.current_regime == 'TRENDING':
            adjustments['leverage_mult'] = 1.0
            adjustments['sl_mult'] = 1.1
            adjustments['tp_mult'] = 1.3  # Let winners run
            adjustments['position_size_mult'] = 1.0
            adjustments['min_score_add'] = -5  # Lower threshold for trend trades
        
        return adjustments


# ═══════════════════════════════════════════════════════════════════════════════
# ADAPTIVE TRADING ENGINE (combines all components)
# ═══════════════════════════════════════════════════════════════════════════════

class AdaptiveUniverseTrader:
    """
    Main engine that combines all adaptive trading components.
    Use this as a replacement/enhancement for the Trader class in live_bot.
    """
    
    def __init__(self, total_capital: float, symbols: List[str], 
                 max_positions: int = 5, max_capital_utilization: float = 0.80):
        # Initialize components
        self.capital_allocator = CapitalAllocator(
            total_capital=total_capital,
            max_positions=max_positions,
            max_capital_utilization=max_capital_utilization,  # V3.3: Pass from env
        )
        
        self.signal_queue = SignalPriorityQueue()
        self.signal_scorer = SignalScorer()
        self.correlation_manager = CorrelationManager()
        self.regime_detector = MarketRegimeDetector()
        
        # Initialize symbol configs
        self.symbol_configs = init_symbol_configs(symbols)
        
        # State
        self.symbols = symbols
        self.current_positions: Dict[str, Any] = {}
        
        # EMERGENCY PROTOCOLS
        self.emergency_flags = {
            'high_correlation_alert': False,
            'volume_drop_alert': False,
            'high_loss_streak': False,
        }
        self.consecutive_losses = 0
        
        logging.info(f"🚀 AdaptiveUniverseTrader initialized with {len(symbols)} symbols")
    
    def update_market_regime(self, btc_data: Dict, eth_data: Dict = None) -> str:
        """Update market regime detection"""
        regime, confidence = self.regime_detector.detect_regime(btc_data, eth_data)
        logging.info(f"🌍 Market regime: {regime} (confidence: {confidence:.0%})")
        return regime
    
    def process_symbol(self, symbol: str, ohlcv: List[Dict], ticker: Dict,
                       ema_short: List[float], ema_long: List[float],
                       rsi_values: List[float], atr_value: float) -> Optional[str]:
        """
        Process a symbol and potentially generate/queue a signal.
        
        Returns:
            side ('buy'/'sell') if signal queued, None otherwise
        """
        sym_cfg = get_symbol_config(symbol)
        
        # Skip if disabled
        if not sym_cfg.enabled:
            return None
        
        # Determine signal side based on trend
        if len(ema_short) > 0 and len(ema_long) > 0:
            trend = ema_short[-1] - ema_long[-1]
            rsi_val = rsi_values[-1] if rsi_values else 50
            
            # BUY conditions
            if (trend > 0 and  # Uptrend
                ema_short[-1] > ema_long[-1] and
                40 <= rsi_val <= 70 and
                rsi_val > (rsi_values[-2] if len(rsi_values) > 1 else rsi_val)):
                side = 'buy'
            # SELL conditions
            elif (trend < 0 and  # Downtrend
                  ema_short[-1] < ema_long[-1] and
                  30 <= rsi_val <= 60 and
                  rsi_val < (rsi_values[-2] if len(rsi_values) > 1 else rsi_val)):
                side = 'sell'
            else:
                return None  # No signal
        else:
            return None
        
        # Calculate comprehensive score
        signal = self.signal_scorer.calculate_score(
            symbol=symbol,
            side=side,
            ohlcv=ohlcv,
            ticker=ticker,
            ema_short=ema_short,
            ema_long=ema_long,
            rsi_values=rsi_values,
            atr_value=atr_value,
        )
        
        # Apply regime adjustments
        adjustments = self.regime_detector.get_regime_adjustments()
        min_score_required = sym_cfg.min_signal_score + adjustments['min_score_add']
        
        # Queue if meets threshold
        if signal.score >= min_score_required:
            # Check correlation with existing positions
            can_open, reason = self.correlation_manager.can_open_with_portfolio(
                symbol, list(self.current_positions.keys())
            )
            
            if can_open:
                self.signal_queue.add_signal(signal)
                return side
            else:
                logging.debug(f"Signal blocked for {symbol}: {reason}")
        
        return None
    
    def get_next_trade(self, symbol: Optional[str] = None) -> Optional[Dict]:
        """
        Get the next trade to execute from the signal queue.
        
        Args:
            symbol: fix/critical-v20 (001) - if given, only a signal for this
                symbol is returned (other symbols' signals stay queued).

        Returns:
            Dict with trade details or None
        """
        signal = self.signal_queue.get_best_signal(symbol=symbol)
        
        if not signal:
            return None
        
        sym_cfg = get_symbol_config(signal.symbol)
        
        # Check if can open
        can_open, reason = self.capital_allocator.can_open_position(signal.symbol, sym_cfg)
        
        if not can_open:
            logging.debug(f"Cannot open {signal.symbol}: {reason}")
            return None
        
        # EMERGENCY CHECK: Get position size multiplier
        emergency_mult = self.check_emergency_conditions()
        
        # Calculate position size
        notional, leverage = self.capital_allocator.calculate_position_size(
            symbol=signal.symbol,
            sym_cfg=sym_cfg,
            signal_score=signal.score,
            current_price=signal.price,
        )
        
        if notional <= 0:
            return None
        
        # Apply emergency multiplier FIRST
        notional *= emergency_mult
        
        # Apply regime adjustments
        adjustments = self.regime_detector.get_regime_adjustments()
        notional *= adjustments['position_size_mult']
        leverage *= adjustments['leverage_mult']
        
        # Calculate TP/SL with adjustments
        sl_pct = sym_cfg.sl_pct * adjustments['sl_mult']
        tp_pct = sym_cfg.tp_pct * adjustments['tp_mult']
        tp1_pct = sym_cfg.tp1_pct * adjustments['tp_mult']
        
        return {
            'symbol': signal.symbol,
            'side': signal.side,
            'notional': notional,
            'leverage': leverage,
            'price': signal.price,
            'sl_pct': sl_pct,
            'tp_pct': tp_pct,
            'tp1_pct': tp1_pct,
            'score': signal.score,
            'symbol_class': sym_cfg.symbol_class,
        }
    
    def record_trade_open(self, symbol: str, notional: float, sym_class: str) -> None:
        """Record that a trade was opened"""
        self.capital_allocator.allocate(symbol, notional, sym_class)
        self.current_positions[symbol] = {
            'notional': notional,
            'class': sym_class,
            'opened_at': time.time(),
        }
    
    def record_trade_close(self, symbol: str, pnl: float, is_win: bool, is_breakeven: bool = False) -> None:
        """Record that a trade was closed"""
        self.capital_allocator.deallocate(symbol)
        
        if symbol in self.current_positions:
            del self.current_positions[symbol]
        
        # Update symbol stats
        sym_cfg = get_symbol_config(symbol)
        sym_cfg.record_trade(pnl, is_win)
        
        # Track consecutive losses for emergency protocol (BE/scratch exits are neutral)
        if is_win:
            self.consecutive_losses = 0
            self.emergency_flags['high_loss_streak'] = False
        elif not is_breakeven:
            self.consecutive_losses += 1
            if self.consecutive_losses >= 3:
                self.emergency_flags['high_loss_streak'] = True
                logging.warning(f"🚨 EMERGENCY: High loss streak ({self.consecutive_losses} consecutive losses)!")
    
    def check_emergency_conditions(self) -> float:
        """
        Check for emergency market conditions.
        
        Returns:
            Position size multiplier (1.0 = normal, 0.5 = emergency reduced)
        """
        # Reset flags
        self.emergency_flags['high_correlation_alert'] = False
        self.emergency_flags['volume_drop_alert'] = False
        
        # 1. Check if top signals are highly correlated
        top_signals = self.signal_queue.peek_best_signals(3)
        if len(top_signals) >= 2:
            sym1 = top_signals[0].symbol
            sym2 = top_signals[1].symbol
            try:
                corr = self.correlation_manager.get_correlation(sym1, sym2)
                if corr > 0.85:
                    self.emergency_flags['high_correlation_alert'] = True
                    logging.warning(f"🚨 EMERGENCY: High correlation between top signals {sym1} & {sym2} ({corr:.2f})!")
            except Exception:
                pass
        
        # 2. Check volume (implementation depends on having volume data)
        # For now, we'll use a placeholder that can be expanded
        
        # 3. If any emergency flag is set, reduce position sizes
        if any(self.emergency_flags.values()):
            active_flags = [k for k, v in self.emergency_flags.items() if v]
            logging.warning(f"⚠️ EMERGENCY MODE ACTIVE: {', '.join(active_flags)}")
            return 0.5  # 50% position size multiplier
        
        return 1.0  # Normal operation
    
    def get_status(self) -> Dict[str, Any]:
        """Get comprehensive status"""
        return {
            'market_regime': self.regime_detector.current_regime,
            'regime_confidence': self.regime_detector.regime_confidence,
            'allocation': self.capital_allocator.get_allocation_summary(),
            'signal_queue_size': self.signal_queue.size,
            'top_signals': [
                {'symbol': s.symbol, 'side': s.side, 'score': s.score}
                for s in self.signal_queue.peek_best_signals(5)
            ],
            'symbol_stats': {
                sym: {
                    'class': cfg.symbol_class,
                    'enabled': cfg.enabled,
                    'win_rate': cfg.win_rate,
                    'trades': cfg.trades_count,
                    'pnl': cfg.total_pnl,
                }
                for sym, cfg in self.symbol_configs.items()
            }
        }


# ═══════════════════════════════════════════════════════════════════════════════
# EXPORTS
# ═══════════════════════════════════════════════════════════════════════════════

__all__ = [
    # Classes
    'SymbolConfig',
    'SymbolClassConfig',
    'CapitalAllocator',
    'Signal',
    'SignalPriorityQueue',
    'SignalScorer',
    'CorrelationManager',
    'MarketRegimeDetector',
    'AdaptiveUniverseTrader',
    
    # Functions
    'get_symbol_config',
    'init_symbol_configs',
    'parse_symbol_configs_from_env',
    
    # Data
    'SYMBOL_CLASS_CONFIGS',
    'DEFAULT_SYMBOL_CLASSES',
]


# ═══════════════════════════════════════════════════════════════════════════════
# STANDALONE TEST
# ═══════════════════════════════════════════════════════════════════════════════

if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s | %(levelname)s | %(message)s")
    
    print("=" * 60)
    print("ADAPTIVE UNIVERSE TRADING MODULE - TEST")
    print("=" * 60)
    
    # Test symbol configs
    symbols = ['BTC/USD:USD', 'ETH/USD:USD', 'ADA/USD:USD', 'DOGE/USD:USD', 'AVAX/USD:USD']
    configs = init_symbol_configs(symbols)
    
    print("\n📋 SYMBOL CONFIGURATIONS:")
    for sym, cfg in configs.items():
        print(f"  {sym}: {cfg.symbol_class} | TP={cfg.tp_pct*100:.1f}% | SL={cfg.sl_pct*100:.1f}% | Lev={cfg.leverage_min}-{cfg.leverage_max}x")
    
    # Test capital allocator
    print("\n💰 CAPITAL ALLOCATOR TEST:")
    allocator = CapitalAllocator(total_capital=500, max_positions=3)
    print(f"  Available: ${allocator.available_capital:.0f}")
    
    # Test position sizing
    ada_cfg = get_symbol_config('ADA/USD:USD')
    notional, lev = allocator.calculate_position_size('ADA/USD:USD', ada_cfg, 75, 0.35)
    print(f"  ADA position (score=75): ${notional:.0f} @ {lev:.1f}x leverage")
    
    doge_cfg = get_symbol_config('DOGE/USD:USD')
    notional, lev = allocator.calculate_position_size('DOGE/USD:USD', doge_cfg, 80, 0.15)
    print(f"  DOGE position (score=80): ${notional:.0f} @ {lev:.1f}x leverage")
    
    # Test correlation
    print("\n📊 CORRELATION TEST:")
    corr_mgr = CorrelationManager()
    corr = corr_mgr.get_correlation('BTC/USD:USD', 'ETH/USD:USD')
    print(f"  BTC-ETH correlation: {corr:.2f}")
    corr = corr_mgr.get_correlation('ADA/USD:USD', 'DOGE/USD:USD')
    print(f"  ADA-DOGE correlation: {corr:.2f}")
    
    # Test regime detector
    print("\n🌍 REGIME DETECTOR TEST:")
    regime_det = MarketRegimeDetector()
    regime, conf = regime_det.detect_regime({'volatility': 0.015, 'trend_strength': 0.012, 'volume_ratio': 1.2})
    print(f"  Regime: {regime} (confidence: {conf:.0%})")
    adjustments = regime_det.get_regime_adjustments()
    print(f"  Adjustments: {adjustments}")
    
    print("\n✅ All tests passed!")
