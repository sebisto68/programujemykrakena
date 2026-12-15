#!/usr/bin/env python3
"""
Simple Flask API for Bot Control
Provides endpoints for START/STOP/EMERGENCY commands
"""

import os
import json
import time
import logging
from flask import Flask, jsonify, request
from flask_cors import CORS
from dotenv import load_dotenv

try:
    import ccxt
    CCXT_AVAILABLE = True
except ImportError:
    CCXT_AVAILABLE = False
    logging.warning("ccxt not installed - live positions from Kraken will not be available")

app = Flask(__name__)
CORS(app)  # Allow frontend to connect

# Control files
STOP_FILE = "STOP_BOT.txt"
EMERGENCY_FILE = "EMERGENCY_STOP.txt"
STATUS_FILE = "bot_status.json"

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s - %(levelname)s - %(message)s'
)

# Load .env for Kraken API credentials
load_dotenv(override=True)

def get_kraken_exchange():
    """Initialize Kraken Futures exchange with credentials from .env"""
    if not CCXT_AVAILABLE:
        logging.warning("ccxt not available - cannot connect to Kraken")
        return None
    
    try:
        api_key = os.getenv("KRAKENF_API_KEY", "")
        api_secret = os.getenv("KRAKENF_SECRET", "")
        
        if not api_key or not api_secret:
            logging.warning("Kraken API credentials not found in .env")
            return None
        
        exchange = ccxt.krakenfutures({
            'apiKey': api_key,
            'secret': api_secret,
            'enableRateLimit': True,
        })
        return exchange
    except Exception as e:
        logging.error(f"Failed to initialize Kraken exchange: {e}")
        return None

def fetch_kraken_positions():
    """Fetch open positions directly from Kraken Futures API"""
    if not CCXT_AVAILABLE:
        return []
    
    try:
        exchange = get_kraken_exchange()
        if not exchange:
            return []
        
        # Fetch positions from Kraken
        positions = exchange.fetch_positions()
        
        # Filter only open positions and format for dashboard
        open_positions = []
        for pos in positions:
            if pos.get('contracts', 0) != 0:  # Only non-zero positions
                side = 'long' if pos.get('side') == 'long' else 'short'
                symbol = pos.get('symbol', 'N/A')
                size = abs(pos.get('contracts', 0))
                entry_price = pos.get('entryPrice', 0)
                notional = pos.get('notional', 0)
                unrealized_pnl = pos.get('unrealizedPnl', 0)
                percentage = pos.get('percentage', 0)
                
                # Get current price from position info
                current_price = pos.get('markPrice', entry_price)
                
                open_positions.append({
                    'symbol': symbol,
                    'side': side,
                    'size': size,
                    'entry_price': entry_price,
                    'current_price': current_price,
                    'notional': notional,
                    'pnl': unrealized_pnl,
                    'pnl_pct': percentage * 100 if percentage else 0,
                    'liquidation_price': pos.get('liquidationPrice', 0),
                    'leverage': pos.get('leverage', 0)
                })
        
        return open_positions
    except Exception as e:
        logging.error(f"Failed to fetch Kraken positions: {e}")
        return []

def read_status():
    """Read current bot status from status file"""
    try:
        if os.path.exists(STATUS_FILE):
            with open(STATUS_FILE, 'r') as f:
                data = json.load(f)
                # Add control file checks
                data['stop_file_exists'] = os.path.exists(STOP_FILE)
                data['emergency_file_exists'] = os.path.exists(EMERGENCY_FILE)
                return data
    except Exception as e:
        logging.error(f"Failed to read status: {e}")
    
    # Return default status if file not found
    return {
        "status": "unknown",
        "error": "Status file not found - bot may not be running",
        "stop_file_exists": os.path.exists(STOP_FILE),
        "emergency_file_exists": os.path.exists(EMERGENCY_FILE)
    }

def create_control_file(filename, content=""):
    """Create a control file to signal bot"""
    try:
        with open(filename, 'w') as f:
            f.write(content + "\n")
        logging.info(f"Created control file: {filename}")
        return True
    except Exception as e:
        logging.error(f"Failed to create {filename}: {e}")
        return False

def remove_control_file(filename):
    """Remove a control file"""
    try:
        if os.path.exists(filename):
            os.remove(filename)
            logging.info(f"Removed control file: {filename}")
        return True
    except Exception as e:
        logging.error(f"Failed to remove {filename}: {e}")
        return False

@app.route('/api/status', methods=['GET'])
def get_status():
    """Get current bot status"""
    status = read_status()
    
    # Check control files
    status['stop_file_exists'] = os.path.exists(STOP_FILE)
    status['emergency_file_exists'] = os.path.exists(EMERGENCY_FILE)
    
    # Add live positions from Kraken
    status['open_positions'] = fetch_kraken_positions()
    
    return jsonify(status)

@app.route('/api/positions', methods=['GET'])
def get_positions():
    """Get open positions directly from Kraken Futures"""
    positions = fetch_kraken_positions()
    return jsonify({
        "success": True,
        "count": len(positions),
        "positions": positions
    })

@app.route('/api/start', methods=['POST'])
def start_bot():
    """
    Start bot by removing STOP_FILE
    Note: Bot must be running in loop - this just unblocks it
    """
    # Remove stop files
    remove_control_file(STOP_FILE)
    remove_control_file(EMERGENCY_FILE)
    
    logging.info("START command received")
    
    return jsonify({
        "success": True,
        "message": "START command issued - bot should resume trading",
        "note": "Make sure bot process is running!"
    })

@app.route('/api/stop', methods=['POST'])
def stop_bot():
    """
    Stop bot (without closing positions)
    Creates STOP_BOT.txt file - bot will read it and pause trading
    """
    if create_control_file(STOP_FILE, "User requested graceful stop"):
        return jsonify({
            "success": True,
            "message": "STOP command issued - bot will pause trading",
            "warning": "Open positions will remain with TP/SL on exchange"
        })
    else:
        return jsonify({
            "success": False,
            "error": "Failed to create stop file"
        }), 500

@app.route('/api/emergency', methods=['POST'])
def emergency_stop():
    """
    Emergency stop (closes all positions)
    Creates EMERGENCY_STOP.txt - bot will close everything and shutdown
    """
    if create_control_file(EMERGENCY_FILE, "User requested EMERGENCY STOP"):
        return jsonify({
            "success": True,
            "message": "EMERGENCY STOP activated!",
            "warning": "Bot will close ALL positions at market and shutdown"
        })
    else:
        return jsonify({
            "success": False,
            "error": "Failed to create emergency file"
        }), 500

@app.route('/api/health', methods=['GET'])
def health():
    """Health check endpoint"""
    return jsonify({
        "status": "ok",
        "timestamp": time.time(),
        "api_version": "1.0"
    })

if __name__ == '__main__':
    # Run on localhost:5002 (LIVE - different port than DEMO)
    print("🚀 LIVE Bot Control API starting on http://localhost:5002")
    print("Endpoints:")
    print("  GET  /api/status     - Get bot status + live positions from Kraken")
    print("  GET  /api/positions  - Get open positions from Kraken")
    print("  POST /api/start      - Start bot (remove stop files)")
    print("  POST /api/stop       - Stop bot (keep positions)")
    print("  POST /api/emergency  - Emergency stop (close all)")
    print("  GET  /api/health     - Health check")
    
    app.run(host='0.0.0.0', port=5002, debug=False)
