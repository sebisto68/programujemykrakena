#!/usr/bin/env python3
"""Check available BTC markets on Kraken Futures with contract specifications"""

import ccxt

try:
    exchange = ccxt.krakenfutures()
    markets = exchange.load_markets()
    
    print("\n=== BTC Markets on Kraken Futures ===\n")
    
    btc_markets = {symbol: market for symbol, market in markets.items() 
                   if 'BTC' in symbol and 'USD' in symbol}
    
    if not btc_markets:
        print("No BTC/USD markets found!")
    else:
        for symbol, market in btc_markets.items():
            contract_size = market.get('contractSize', 'N/A')
            limits = market.get('limits', {})
            amount_limits = limits.get('amount', {})
            step = amount_limits.get('step', 'N/A')
            min_amt = amount_limits.get('min', 'N/A')
            
            print(f"Symbol: {symbol}")
            print(f"  Contract Size: {contract_size}")
            print(f"  Amount Step: {step}")
            print(f"  Amount Min: {min_amt}")
            print(f"  Active: {market.get('active', False)}")
            print()
            
    print(f"\nTotal BTC markets found: {len(btc_markets)}")
    
except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()
