#!/usr/bin/env python3
"""Test if Kraken Futures accepts fractional BTC orders"""

import ccxt
import os
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv('KRAKENF_API_KEY')
SECRET = os.getenv('KRAKENF_SECRET')

try:
    exchange = ccxt.krakenfutures({
        'apiKey': API_KEY,
        'secret': SECRET,
        'enableRateLimit': True,
        'options': {'defaultType': 'swap'}
    })
    
    markets = exchange.load_markets()
    symbol = 'BTC/USD:USD'
    
    # Get current price
    ticker = exchange.fetch_ticker(symbol)
    current_price = ticker['last']
    
    print(f"\n=== BTC Fractional Order Test ===")
    print(f"Current BTC price: ${current_price:,.2f}")
    print(f"\nMarket info for {symbol}:")
    
    market = markets[symbol]
    print(f"  Contract Size: {market.get('contractSize')}")
    print(f"  Precision Amount: {market.get('precision', {}).get('amount')}")
    print(f"  Limits Amount Min: {market.get('limits', {}).get('amount', {}).get('min')}")
    print(f"  Limits Amount Step: {market.get('limits', {}).get('amount', {}).get('step')}")
    
    # Check account balance
    balance = exchange.fetch_balance()
    available_usd = balance.get('USD', {}).get('free', 0)
    print(f"\nAvailable USD: ${available_usd:,.2f}")
    
    # Test fractional amounts
    test_sizes = [0.001, 0.01, 0.1, 1.0]
    
    print("\n=== Theoretical Position Sizes ===")
    for size in test_sizes:
        notional = size * current_price
        margin_2x = notional / 2
        margin_3x = notional / 3
        print(f"\n{size} BTC:")
        print(f"  Notional: ${notional:,.2f}")
        print(f"  Margin @ 2x: ${margin_2x:,.2f}")
        print(f"  Margin @ 3x: ${margin_3x:,.2f}")
        print(f"  Affordable with $450? {'✅ YES' if margin_3x <= 450 else '❌ NO'}")
    
    print("\n" + "="*50)
    print("NOTE: This is theoretical calculation only.")
    print("Kraken Futures requires minimum 1.0 BTC contract.")
    print("No test orders were placed.")
    
except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()
