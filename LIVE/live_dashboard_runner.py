# -*- coding: utf-8 -*-
"""
bot_dashboard_runner.py — DRUGI terminal (nie uruchamia bota)
Publikuje: status.json, ledger.json, logs.json do katalogu z index.html.

URUCHOM:
(.venv) PS> .\.venv\Scripts\python.exe -u .\bot_dashboard_runner.py
"""

import os, io, json, time, logging, sqlite3
from datetime import datetime, timezone
from collections import deque
from typing import Dict, Any, List, Optional, Tuple
from ftplib import FTP, FTP_TLS, error_perm

# ============== .env ==============
try:
    from dotenv import load_dotenv
    import os
    # Load .env from LIVE directory (same directory as this script)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    env_path = os.path.join(script_dir, '.env')
    load_dotenv(dotenv_path=env_path, override=True)
except Exception:
    pass

# ============== ccxt (giełda) ==============
try:
    import ccxt
except Exception:
    ccxt = None

# -------------- helpers --------------
def env_bool(name: str, default: bool) -> bool:
    v = os.getenv(name, str(default)).strip().lower()
    return v in ("1","true","yes","y","on")

def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

def file_exists(path: str) -> bool:
    try:
        return bool(path) and os.path.exists(path)
    except Exception:
        return False

# -------------- lokalny bufor logów --------------
class LogBufferHandler(logging.Handler):
    def __init__(self, maxlen: int = 1000):
        super().__init__()
        self.buffer = deque(maxlen=maxlen)
    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
        except Exception:
            msg = record.getMessage()
        self.buffer.append({"ts": now_iso(), "level": record.levelname, "msg": msg})
    def dump(self, n: int = 250) -> List[Dict[str, Any]]:
        if n <= 0: return list(self.buffer)
        return list(self.buffer)[-n:]

def read_json_safely(path: str):
    try:
        if file_exists(path):
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        logging.error(f"read_json_safely({path}) error: {e}")
    return None

# -------------- events helpers --------------
def recent_brackets_from_events(db_path: str) -> Dict[str, Dict[str, float]]:
    """Return mapping symbol -> {"tp": float|0.0, "sl": float|0.0, "entry": float|0.0}
    based on the latest open/bracket_place events per symbol.
    """
    out: Dict[str, Dict[str, float]] = {}
    if not file_exists(db_path):
        return out
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        # For each symbol, take the latest event among kinds of interest
        # Use MAX(ts) grouped by symbol to get most recent
        cur.execute(
            """
            SELECT e.symbol, e.tp, e.sl, e.price, e.kind, e.ts
            FROM events e
            INNER JOIN (
                SELECT symbol, MAX(ts) as max_ts
                FROM events
                WHERE kind IN ('open','bracket_place','adopt')
                GROUP BY symbol
            ) latest ON e.symbol = latest.symbol AND e.ts = latest.max_ts
            WHERE e.kind IN ('open','bracket_place','adopt')
            """
        )
        rows = cur.fetchall()
        conn.close()
        # Keep one row per symbol (should be unique now)
        for sym, tp, sl, price, kind, ts in rows:
            if sym:
                out[str(sym)] = {"tp": float(tp or 0.0), "sl": float(sl or 0.0), "entry": float(price or 0.0)}
    except Exception as e:
        logging.error(f"recent_brackets_from_events error: {e}")
    return out

def read_bot_logs_from_file(bot_log_path: str, max_lines: int = 300) -> List[Dict[str, Any]]:
    """Read last max_lines from bot.log file and parse into log entries.
    Returns list of {ts, level, msg} dicts in REVERSE order (newest first).
    """
    logs = []
    if not file_exists(bot_log_path):
        return logs
    try:
        with open(bot_log_path, 'r', encoding='utf-8') as f:
            lines = f.readlines()
        # Take last max_lines
        lines = lines[-max_lines:] if len(lines) > max_lines else lines
        for line in lines:
            line = line.strip()
            if not line:
                continue
            # Parse format: "2025-11-13 20:09:18 | INFO | message"
            try:
                parts = line.split(" | ", 2)
                if len(parts) >= 3:
                    ts_str, level, msg = parts[0], parts[1], parts[2]
                    logs.append({"ts": ts_str.strip(), "level": level.strip(), "msg": msg.strip()})
                else:
                    # Fallback for lines that don't match pattern
                    logs.append({"ts": "", "level": "INFO", "msg": line})
            except Exception:
                logs.append({"ts": "", "level": "INFO", "msg": line})
    except Exception as e:
        logging.error(f"read_bot_logs_from_file error: {e}")
    # v1.3: Reverse logs so newest appears FIRST (top of dashboard)
    return list(reversed(logs))

# -------------- giełda (lite) --------------
class ExchangeLite:
    def __init__(self):
        if ccxt is None:
            raise RuntimeError("Brak ccxt. Zainstaluj: pip install ccxt")
        self.testnet = env_bool("TESTNET", True)
        api_key = os.getenv("KRAKENF_API_KEY") or os.getenv("API_KEY") or ""
        api_secret = os.getenv("KRAKENF_SECRET") or os.getenv("API_SECRET") or ""
        self.keys_present = bool(api_key and api_secret)
        self.x = ccxt.krakenfutures({
            "apiKey": api_key,
            "secret": api_secret,
            "enableRateLimit": True,
        })
        if self.testnet and hasattr(self.x, "set_sandbox_mode"):
            self.x.set_sandbox_mode(True)
        self.symbols = [
            "BTC/USD:USD","ETH/USD:USD","SOL/USD:USD","XRP/USD:USD",
            "LTC/USD:USD","DOT/USD:USD","LINK/USD:USD","ADA/USD:USD",
            "AVAX/USD:USD","ATOM/USD:USD"
        ]

    def equity_usd(self) -> float:
        if not self.keys_present: return 0.0
        try:
            bal = self.x.fetch_balance()
            # total USD jeśli dostępne
            if "total" in bal and isinstance(bal["total"], dict):
                for k in ("USD","USDT","USDC"):
                    if k in bal["total"]:
                        return float(bal["total"][k] or 0.0)
            # fallback sumaryczny
            if "total" in bal and isinstance(bal["total"], dict):
                return float(sum((v or 0.0) for v in bal["total"].values()))
        except Exception as e:
            logging.error(f"fetch_balance error: {e}")
        return 0.0

    def free_usd(self) -> float:
        if not self.keys_present: return 0.0
        try:
            bal = self.x.fetch_balance()
            if "free" in bal and isinstance(bal["free"], dict):
                for k in ("USD","USDT","USDC"):
                    if k in bal["free"]:
                        return float(bal["free"][k] or 0.0)
            # fallback: total-used
            if "total" in bal and "used" in bal:
                t = 0.0; u = 0.0
                for k in ("USD","USDT","USDC"):
                    t += float(bal["total"].get(k) or 0.0)
                    u += float(bal["used"].get(k) or 0.0)
                if t or u: return max(0.0, t-u)
        except Exception as e:
            logging.error(f"fetch_free error: {e}")
        return 0.0

    def positions(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not self.keys_present: return out
        
        try:
            # Use privateGetOpenpositions for accurate data
            positions_response = self.x.privateGetOpenpositions()
            
            if positions_response.get('result') != 'success':
                logging.error(f"Kraken API error: {positions_response}")
                return out
            
            open_positions_raw = positions_response.get('openPositions', [])
            
            if not open_positions_raw:
                return out
            
            # Symbol mapping
            symbols_map = {
                'PF_XBTUSD': 'BTC/USD:USD',
                'PF_ETHUSD': 'ETH/USD:USD',
                'PF_SOLUSD': 'SOL/USD:USD',
                'PF_LINKUSD': 'LINK/USD:USD',
                'PF_XRPUSD': 'XRP/USD:USD',
                'PF_LTCUSD': 'LTC/USD:USD',
                'PF_DOTUSD': 'DOT/USD:USD',
                'PF_ADAUSD': 'ADA/USD:USD',
                'PF_AVAXUSD': 'AVAX/USD:USD',
                'PF_ATOMUSD': 'ATOM/USD:USD'
            }
            
            # Fetch current prices
            needed_symbols = [symbols_map.get(p['symbol']) for p in open_positions_raw if symbols_map.get(p['symbol'])]
            tickers = {}
            if needed_symbols:
                try:
                    tickers = self.x.fetch_tickers(needed_symbols)
                except Exception as e:
                    logging.warning(f"Failed to fetch tickers: {e}")
            
            # Format positions with calculated PnL
            for pos in open_positions_raw:
                try:
                    kraken_symbol = pos.get('symbol', '')
                    ccxt_symbol = symbols_map.get(kraken_symbol, kraken_symbol)
                    
                    side = pos.get('side', 'long')
                    size = float(pos.get('size', 0))
                    entry_price = float(pos.get('price', 0))
                    
                    # Get current price from ticker
                    current_price = entry_price
                    if ccxt_symbol in tickers:
                        current_price = tickers[ccxt_symbol].get('last', entry_price)
                    
                    # Calculate PnL manually (this is the key fix!)
                    if side == 'long':
                        pnl = (current_price - entry_price) * size
                    else:  # short
                        pnl = (entry_price - current_price) * size
                    
                    pnl_pct = (pnl / (entry_price * size)) * 100 if (entry_price * size) > 0 else 0
                    notional = current_price * size
                    
                    # Try to get TP/SL from exchange orders
                    tp_price = None
                    sl_price = None
                    try:
                        orders = self.x.fetch_open_orders(ccxt_symbol)
                        for order in orders:
                            if order.get('reduceOnly'):
                                if order.get('type') == 'take_profit' or order.get('side') != side:
                                    tp_price = order.get('triggerPrice') or order.get('price')
                                elif order.get('type') == 'stop_loss':
                                    sl_price = order.get('triggerPrice') or order.get('price')
                    except Exception:
                        pass
                    
                    out.append({
                        "symbol": ccxt_symbol, 
                        "side": side.lower(),
                        "size": size, 
                        "entry": entry_price,
                        "entry_price": entry_price,
                        "current_price": current_price,
                        "stop": sl_price or 0.0, 
                        "sl": sl_price or 0.0,
                        "take": tp_price or 0.0,
                        "tp": tp_price or 0.0,
                        "atr": None, 
                        "armed_be": False, 
                        "armed_trail": False,
                        "unrealized_pnl_usd": pnl,
                        "pnl": pnl,
                        "pnl_pct": pnl_pct,
                        "leverage": None,  # Kraken doesn't provide per-position leverage
                        "notional": notional,
                        "roe_pct": pnl_pct,  # Approximate ROE as PnL%
                        "age_hours": None,
                        "updated": datetime.now().strftime("%H:%M:%S"),
                    })
                except Exception as e:
                    logging.error(f"Error processing position {pos}: {e}")
                    continue
        except Exception as e:
            logging.error(f"fetch_positions error: {e}")
            import traceback
            traceback.print_exc()
        
        return out

    def open_orders(self) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        if not self.keys_present:
            return out
        try:
            # fetch_open_orders without symbol arg fetches all; some exchanges don't accept list
            orders = self.x.fetch_open_orders()
        except Exception as e:
            logging.error(f"fetch_open_orders error: {e}")
            orders = []
        for o in orders or []:
            try:
                sym = o.get("symbol") or o.get("info", {}).get("symbol")
                side = (o.get("side") or o.get("info", {}).get("side") or "").upper()
                price = float(o.get("price") or o.get("info", {}).get("price") or 0.0)
                amount = float(o.get("amount") or o.get("remaining") or o.get("info", {}).get("amount") or 0.0)
                status = o.get("status") or (o.get("info", {}).get("status") if isinstance(o.get("info", {}), dict) else None)
                out.append({"symbol": sym, "side": side, "price": price, "amount": amount, "status": status, "id": o.get("id")})
            except Exception:
                continue
        return out

    def total_open_notional_usd(self) -> float:
        try:
            return float(sum(abs(p.get("notional") or 0.0) for p in self.positions()))
        except Exception:
            return 0.0

# -------------- FTP --------------
class FtpsPublisher:
    def __init__(self):
        self.enabled = env_bool("DASHBOARD_ENABLE", True)
        self.host = os.getenv("FTP_HOST", "")
        self.port = int(os.getenv("FTP_PORT", "21") or "21")
        self.user = os.getenv("FTP_USER", "")
        self.password = os.getenv("FTP_PASSWORD", "")
        self.remote_dir = os.getenv("DASHBOARD_REMOTE_DIR", "/").rstrip("/") or "/"
        self.use_tls = env_bool("FTP_USE_TLS", False)
        self.min_secs = int(os.getenv("PUBLISH_MIN_SECS", "6"))
        self._last_pub = 0.0
        self._ftp: Optional[FTP] = None

    def _connect(self) -> Optional[FTP]:
        try:
            if self.use_tls:
                ftp = FTP_TLS()
                ftp.connect(self.host, self.port, timeout=25)
                ftp.login(self.user, self.password)
                try: ftp.prot_p()
                except Exception: pass
                ftp.set_pasv(True)
            else:
                ftp = FTP()
                ftp.connect(self.host, self.port, timeout=25)
                ftp.login(self.user, self.password)
                ftp.set_pasv(True)
            logging.info("FTP connected to %s:%s TLS=%s", self.host, self.port, self.use_tls)
            return ftp
        except Exception as e:
            logging.error(f"FTP connect error: {e}")
            return None

    def _ensure_connected(self) -> bool:
        if not self.enabled: return False
        if self._ftp is None:
            self._ftp = self._connect()
        else:
            try:
                self._ftp.voidcmd("NOOP")
            except Exception:
                try: self._ftp.close()
                except Exception: pass
                self._ftp = self._connect()
        return self._ftp is not None

    def _makedirs(self, path: str) -> None:
        if not self._ftp: return
        parts = [p for p in path.strip("/").split("/") if p]
        cur = ""
        for p in parts:
            cur += "/" + p
            try:
                self._ftp.mkd(cur)
            except error_perm as e:
                if not str(e).startswith("550"):
                    raise
            except Exception:
                pass

    def _upload_bytes(self, data: bytes, remote_filename: str) -> bool:
        if not self._ensure_connected(): return False
        try:
            self._makedirs(self.remote_dir)
            self._ftp.cwd(self.remote_dir)
            bio = io.BytesIO(data)
            self._ftp.storbinary(f"STOR {remote_filename}", bio)
            return True
        except Exception as e:
            logging.error(f"FTP upload error for {remote_filename}: {e}")
            return False

    def publish_jsons(self, status: Dict[str, Any], ledger_rows: List[Dict[str, Any]], logs: List[Dict[str, Any]], events: List[Dict[str, Any]] = None):
        now = time.time()
        if now - self._last_pub < max(1, self.min_secs): return
        self._last_pub = now
        
        # Add last_update_ts to all published JSONs (CRITICAL for dashboard freshness detection)
        pub_ts = now_iso()
        status["last_update_ts"] = pub_ts
        status["last_update_unix"] = now  # Add Unix timestamp too for easier comparison
        
        # v1.3.1: Consistent JSON encoding for ALL files (fix mixed formatting)
        # LIVE MODE: Upload files with _live suffix
        try:
            status_json = json.dumps(status, ensure_ascii=False, separators=(',',':'))
            ok1 = self._upload_bytes(status_json.encode("utf-8"), "status_live.json")
        except Exception as e:
            logging.error(f"status_live.json encoding error: {e}")
            ok1 = False
            
        try:
            ledger_json = json.dumps({"last_update_ts":pub_ts,"ledger":ledger_rows}, ensure_ascii=False, separators=(',',':'))
            ok2 = self._upload_bytes(ledger_json.encode("utf-8"), "ledger_live.json")
        except Exception as e:
            logging.error(f"ledger_live.json encoding error: {e}")
            ok2 = False
            
        try:
            logs_json = json.dumps({"last_update_ts":pub_ts,"logs":logs}, ensure_ascii=False, separators=(',',':'))
            ok3 = self._upload_bytes(logs_json.encode("utf-8"), "logs_live.json")
        except Exception as e:
            logging.error(f"logs_live.json encoding error: {e}")
            ok3 = False
        
        # Upload bot_status_live.json if it exists (created by bot heartbeat)
        ok_bot_status = False
        bot_status_file = "bot_status.json"
        if file_exists(bot_status_file):
            try:
                with open(bot_status_file, 'r') as f:
                    bot_status_data = json.load(f)
                    bot_status_data["last_update_ts"] = pub_ts
                    bot_json = json.dumps(bot_status_data, ensure_ascii=False, separators=(',',':'))
                    ok_bot_status = self._upload_bytes(bot_json.encode("utf-8"), "bot_status_live.json")
            except Exception as e:
                logging.warning(f"Failed to upload bot_status_live.json: {e}")
                ok_bot_status = False
        
        # try upload open_orders_live.json if present in status
        open_orders = status.get("open_orders_list") or status.get("open_orders") or []
        try:
            orders_json = json.dumps({"last_update_ts":pub_ts,"open_orders":open_orders}, ensure_ascii=False, separators=(',',':'))
            ok4 = self._upload_bytes(orders_json.encode("utf-8"), "open_orders_live.json")
        except Exception as e:
            logging.error(f"open_orders_live.json encoding error: {e}")
            ok4 = False
        # upload events_live.json for signals/strategy table
        ok_events = False
        if events is not None:
            try:
                # v1.3.1: Consistent JSON encoding with proper escape handling
                events_json = json.dumps({"last_update_ts":pub_ts,"events":events}, ensure_ascii=False, separators=(',',':'))
                ok_events = self._upload_bytes(events_json.encode("utf-8"), "events_live.json")
            except Exception as e:
                logging.error(f"events.json encoding error: {e}")
                ok_events = False

        # v1.3: NEVER upload index.html automatically (causes spam in logs)
        # Upload manually once via upload_html_once.py or DASHBOARD_UPLOAD_INDEX=true in .env
        ok5 = True  # Skip HTML upload by default
        
        if ok1 and ok2 and ok3:
            logging.info("Dashboard JSONs uploaded ✓")
        if ok_bot_status:
            logging.info("bot_status_live.json uploaded ✓")
        if ok4:
            logging.info("open_orders_live.json uploaded ✓")
        if ok_events:
            logging.info("events_live.json uploaded ✓")

# -------------- DB readers (z throttlingiem błędu) --------------
_last_no_ledger_log_ts = 0.0

def read_ledger_rows(db_path: str, limit: int = 200) -> Tuple[List[Dict[str, Any]], bool]:
    """Zwraca (rows, ok). ok=False gdy tabela ledger nie istnieje."""
    global _last_no_ledger_log_ts
    out: List[Dict[str, Any]] = []
    if not file_exists(db_path):
        return out, False
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        cur.execute("""
            SELECT id, ts, symbol, side, size, entry, stop, take, pnl, status
            FROM ledger
            ORDER BY id DESC LIMIT ?
        """, (int(limit),))
        rows = cur.fetchall()
        conn.close()
        for r in rows:
            out.append({
                "id": r[0],"ts": r[1],"symbol": r[2],"side": r[3],
                "size": r[4],"entry": r[5],"stop": r[6],"take": r[7],
                "pnl": r[8],"status": r[9],
            })
        return out, True
    except sqlite3.OperationalError as e:
        if "no such table: ledger" in str(e).lower():
            now = time.time()
            if now - _last_no_ledger_log_ts > 120:  # loguj najwyżej raz na 2 min
                logging.warning("Brak tabeli 'ledger' — uruchamiam fallback (journal/trades).")
                _last_no_ledger_log_ts = now
            return [], False
        logging.error(f"read_ledger_rows error: {e}")
        return [], False
    except Exception as e:
        logging.error(f"read_ledger_rows error: {e}")
        return [], False

def read_journal_trades_fallback(journal_path: str, trades_path: str, limit: int = 200) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []

    # journal.sqlite
    try:
        if file_exists(journal_path):
            conn = sqlite3.connect(journal_path); cur = conn.cursor()
            rows = []
            # wariant z exit/pnl/duration (jeśli istnieją)
            try:
                cur.execute("""SELECT ts, symbol, side, size, entry, exit, pnl, status, duration_s
                               FROM journal ORDER BY ts DESC LIMIT ?""", (int(limit),))
                rows = cur.fetchall()
            except Exception:
                try:
                    cur.execute("""SELECT ts, symbol, side, size, entry, exit, pnl, status
                                   FROM journal ORDER BY ts DESC LIMIT ?""", (int(limit),))
                    rows = cur.fetchall()
                except Exception:
                    rows = []
            conn.close()
            for r in rows:
                out.append({
                    "ts": r[0], "symbol": r[1], "side": r[2], "size": r[3],
                    "entry": r[4], "exit": r[5] if len(r) > 5 else None,
                    "pnl": r[6] if len(r) > 6 else None,
                    "status": r[7] if len(r) > 7 else None,
                    "duration_s": r[8] if len(r) > 8 else None,
                })
    except Exception as e:
        logging.error(f"journal fallback error: {e}")

    # v1.3.1: REMOVED trades.sqlite fallback to prevent mixing old data with current journal.db data

    # V1 BOT: events table fallback (journal.db → events table used by crypto_futures_bot v1/v20)
    # v1.3.1: ONLY read from journal_path to avoid mixing old data from trades.sqlite
    if not out:
        try:
            if file_exists(journal_path):
                conn = sqlite3.connect(journal_path); cur = conn.cursor()
                # v1.3: Include native_close (v20) and close (v1) and algo_close events
                try:
                    cur.execute("SELECT ts, kind, symbol, side, size, price, tp, sl, pnl, extra FROM events WHERE kind IN ('close', 'native_close', 'algo_close') ORDER BY ts DESC LIMIT ?", (int(limit),))
                    evs_close = cur.fetchall()
                except Exception:
                    evs_close = []
                # If none, also include opens for visibility
                try:
                    cur.execute("SELECT ts, kind, symbol, side, size, price, tp, sl, pnl, extra FROM events WHERE kind='open' ORDER BY ts DESC LIMIT ?", (int(limit),))
                    evs_open = cur.fetchall()
                except Exception:
                    evs_open = []
                conn.close()
                for e in evs_close:
                    ts, kind, sym, side, size, price, tp, sl, pnl, extra = e
                    out.append({
                        "ts": ts,
                        "symbol": sym,
                        "side": side,
                        "size": size,
                        "entry": None,
                        "exit": price,
                        "pnl": pnl,
                        "status": "closed",
                        "duration_s": None,
                    })
                # Only add opens if we still have room to fill up to limit and there were no closes
                if not evs_close:
                    for e in evs_open:
                        ts, kind, sym, side, size, price, tp, sl, pnl, extra = e
                        out.append({
                            "ts": ts,
                            "symbol": sym,
                            "side": side,
                            "size": size,
                            "entry": price,
                            "exit": None,
                            "pnl": None,
                            "status": "open",
                            "duration_s": None,
                        })
        except Exception as e:
            logging.error(f"events->ledger fallback error: {e}")

    out.sort(key=lambda r: (r.get("ts") or ""), reverse=True)
    return out[:limit]

def read_events_from_db(db_path: str, limit: int = 200) -> List[Dict[str, Any]]:
    """Read last N events from events table for dashboard signals/strategy view."""
    out: List[Dict[str, Any]] = []
    if not file_exists(db_path):
        return out
    try:
        conn = sqlite3.connect(db_path)
        cur = conn.cursor()
        # v1.3.2: Exclude spam events (heartbeat, loss_guard iterations) to show meaningful events
        # Increased limit to 500 to ensure close/bracket events are included despite volatility_skip spam
        cur.execute("""
            SELECT ts, kind, symbol, side, size, price, tp, sl, pnl, extra
            FROM events
            WHERE kind NOT IN ('heartbeat', 'loss_guard')
            ORDER BY ts DESC
            LIMIT ?
        """, (500,))
        rows = cur.fetchall()
        conn.close()
        for r in rows:
            out.append({
                "ts": r[0],
                "kind": r[1] or "",
                "symbol": r[2] or "",
                "side": r[3] or "",
                "size": float(r[4] or 0.0),
                "price": float(r[5] or 0.0),
                "tp": float(r[6] or 0.0),
                "sl": float(r[7] or 0.0),
                "pnl": float(r[8] or 0.0),
                "extra": r[9] or ""
            })
    except Exception as e:
        logging.error(f"read_events_from_db error: {e}")
    # Return in chronological order (oldest first)
    return list(reversed(out))

# -------------- status.json budowa --------------
def build_status(ex: ExchangeLite, local_status: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    usd_pln = float(os.getenv("USD_PLN_FALLBACK", "4.0"))
    session_cap = float(os.getenv("SESSION_BUDGET_USD", "1000") or 1000.0)
    per_trade_cap = float(os.getenv("PER_TRADE_MAX_USD", "200") or 200.0)

    equity = ex.equity_usd() if ex.keys_present else 0.0
    free   = ex.free_usd()   if ex.keys_present else 0.0
    open_notional = ex.total_open_notional_usd() if ex.keys_present else 0.0
    positions = ex.positions() if ex.keys_present else []

    merged: Dict[str, Any] = {}
    if isinstance(local_status, dict):
        merged.update(local_status)

    # Merge bot_status.json if exists (bot control data)
    bot_status_file = "bot_status.json"
    if file_exists(bot_status_file):
        try:
            bot_status = read_json_safely(bot_status_file)
            if bot_status:
                # Add bot-specific fields to merged status
                merged.update({
                    "status": bot_status.get("status", "unknown"),
                    "emergency_mode": bot_status.get("emergency_mode", False),
                    "initial_capital": bot_status.get("initial_capital", session_cap),
                    "current_equity": bot_status.get("current_equity", equity),
                    "peak_equity": bot_status.get("peak_equity", session_cap),
                    "open_positions_count": bot_status.get("open_positions_count", len(positions)),
                    "session_budget": bot_status.get("session_budget", session_cap),
                    "per_trade_max": bot_status.get("per_trade_max", per_trade_cap),
                    "risk_per_trade": bot_status.get("risk_per_trade", 0.015),
                    "leverage": bot_status.get("leverage", 7.0),
                    "max_positions": bot_status.get("max_positions", 5),
                    "atr_multiplier": bot_status.get("atr_multiplier", 1.5),
                })
        except Exception as e:
            logging.warning(f"Could not read bot_status.json: {e}")

    merged.update({
        "ts": now_iso(),
        "equity_usd": float(merged.get("equity_usd", equity) or 0.0),
        "free_usd": float(merged.get("free_usd", free) or 0.0),
        "open_notional_usd": float(merged.get("open_notional_usd", open_notional) or 0.0),
        "pnl_today": float(merged.get("pnl_today", 0.0) or 0.0),
        "roe_avg": merged.get("roe_avg", None),
        "loss_streak": merged.get("loss_streak", None),
        "loss_guard_active": bool(merged.get("loss_guard_active", False)),
        "usd_pln": float(merged.get("usd_pln", usd_pln) or usd_pln),
        "session_budget_usd": float(merged.get("session_budget_usd", session_cap) or session_cap),
        "per_trade_max_usd": float(merged.get("per_trade_max_usd", per_trade_cap) or per_trade_cap),
        "config_preview": merged.get("config_preview", {
            "session_budget_usd": str(session_cap),
            "per_trade_max_usd": str(per_trade_cap),
            "testnet": env_bool("TESTNET", True),
        }),
        "open_positions": merged.get("open_positions", positions),
    })
    if not merged.get("open_positions"):
        merged["open_positions"] = positions
    return merged

# -------------- logowanie + main --------------
def setup_logging() -> LogBufferHandler:
    level = os.getenv("RUNNER_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=getattr(logging, level, logging.INFO),
                        format="%(asctime)s | %(levelname)s | %(message)s",
                        force=True)
    buf = LogBufferHandler(maxlen=2000)
    buf.setFormatter(logging.Formatter("%(asctime)s | %(levelname)s | %(message)s"))
    logging.getLogger().addHandler(buf)
    return buf

def main():
    buf = setup_logging()

    # Use script directory as base_dir (same as bot fix)
    script_dir = os.path.dirname(os.path.abspath(__file__))
    base_dir = script_dir
    # lokalne pliki z bota (opcjonalnie)
    # honor legacy env names from .env
    status_file_env = os.getenv("STATUS_FILE") or os.getenv("LOCAL_STATUS_JSON")
    logs_file_env   = os.getenv("LOG_FILE") or os.getenv("LOCAL_LOGS_JSON")
    bot_log_file    = os.getenv("BOT_LOG_FILE") or os.getenv("BOT_LOG_PATH") or "bot.log"
    local_status_path = status_file_env or os.path.join(base_dir, "status.json")
    local_logs_path   = logs_file_env   or os.path.join(base_dir, "logs.json")
    db_path           = os.getenv("DB_PATH",           os.path.join(base_dir, "journal.sqlite"))
    # Default journal_path to DB_PATH when JOURNAL_DB is not explicitly provided
    journal_path      = os.getenv("JOURNAL_DB") or db_path
    trades_path       = os.getenv("TRADES_DB",         os.path.join(base_dir, "trades.sqlite"))

    testnet  = env_bool("TESTNET", True)
    remote   = os.getenv("DASHBOARD_REMOTE_DIR", "/")
    use_tls  = env_bool("FTP_USE_TLS", False)

    logging.info("Runner start | TESTNET=%s | FTP TLS=%s | remote=%s | bot_log=%s", testnet, use_tls, remote, bot_log_file)

    ex = ExchangeLite()
    pub = FtpsPublisher()
    poll = int(os.getenv("POLL_SECONDS", "6"))

    while True:
        try:
            local_status = read_json_safely(local_status_path)

            # Read bot's logs from file (NOT runner's own logs)
            bot_logs = read_bot_logs_from_file(bot_log_file, max_lines=300)
            
            # Use bot's logs for publishing
            local_logs = bot_logs

            status = build_status(ex, local_status)
            # Enrich open positions with recent SL/TP/entry from events if missing
            try:
                brackets = recent_brackets_from_events(journal_path)
                if isinstance(status.get("open_positions"), list):
                    for pos in status["open_positions"]:
                        try:
                            sym = pos.get("symbol")
                            b = brackets.get(sym or "") if brackets else None
                            if b:
                                tp_val = float(b.get("tp") or 0.0)
                                sl_val = float(b.get("sl") or 0.0)
                                entry_val = float(b.get("entry") or 0.0)
                                
                                # Update both naming conventions
                                if not pos.get("take") and not pos.get("tp"):
                                    pos["take"] = tp_val
                                    pos["tp"] = tp_val
                                if not pos.get("stop") and not pos.get("sl"):
                                    pos["stop"] = sl_val
                                    pos["sl"] = sl_val
                                if not pos.get("entry") and not pos.get("entry_price"):
                                    pos["entry"] = entry_val
                                    pos["entry_price"] = entry_val
                        except Exception:
                            continue
            except Exception:
                pass
            
            # include open orders into status so UI can fetch everything in one request
            try:
                status["open_orders_list"] = ex.open_orders()
            except Exception:
                status["open_orders_list"] = []
            
            ledger_rows, ok_ledger = read_ledger_rows(db_path, limit=200)
            if not ok_ledger:
                ledger_rows = read_journal_trades_fallback(journal_path, trades_path, limit=200)
            
            # Convert ledger format for dashboard: pnl → pnl_usd, add pnl_pln
            usd_pln = float(os.getenv("USD_PLN_FALLBACK", "4.0"))
            for row in ledger_rows:
                pnl = float(row.get("pnl") or 0.0)
                row["pnl_usd"] = pnl
                row["pnl_pln"] = pnl * usd_pln
            
            # Read events for signals/strategy table
            events_rows = read_events_from_db(journal_path, limit=200)

            logging.info("publishing | poss=%d | ledger=%d | events=%d", len(status.get("open_positions") or []), len(ledger_rows), len(events_rows))
            pub.publish_jsons(status, ledger_rows, local_logs, events_rows)
            logging.info("heartbeat ✓")
        except KeyboardInterrupt:
            raise
        except Exception as e:
            logging.error(f"main loop error: {e}")
        time.sleep(poll)

if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped by user.")
