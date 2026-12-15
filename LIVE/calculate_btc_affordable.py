#!/usr/bin/env python3
"""Calculate affordable BTC position size with $450 capital"""

import ccxt

try:
    exchange = ccxt.krakenfutures()
    ticker = exchange.fetch_ticker('BTC/USD:USD')
    btc_price = ticker['last']
    
    capital = 450
    leverage_min = 2
    leverage_max = 3
    min_notional = 120  # From config: MEGA_CAP min notional
    
    print("\n=== BTC Position Sizing @ $450 Capital ===\n")
    print(f"BTC Price: ${btc_price:,.2f}")
    print(f"Available Capital: ${capital}")
    print(f"Min Notional (config): ${min_notional}")
    print(f"Leverage Range: {leverage_min}-{leverage_max}x")
    print(f"Step (FIXED): 0.0001 BTC")
    
    print("\n--- Affordable Sizes ---\n")
    
    for lev in [leverage_min, leverage_max]:
        max_notional = capital * lev
        max_btc = max_notional / btc_price
        
        # Round down to step=0.0001
        max_btc_rounded = int(max_btc / 0.0001) * 0.0001
        actual_notional = max_btc_rounded * btc_price
        required_margin = actual_notional / lev
        
        print(f"@ {lev}x leverage:")
        print(f"  Max Notional: ${max_notional:,.2f}")
        print(f"  Max BTC: {max_btc:.4f} BTC")
        print(f"  Rounded: {max_btc_rounded:.4f} BTC")
        print(f"  Actual Notional: ${actual_notional:,.2f}")
        print(f"  Required Margin: ${required_margin:,.2f}")
        print(f"  Affordable: {'✅ YES' if required_margin <= capital else '❌ NO'}")
        print()
    
    # Check min notional compliance
    print("--- Min Notional Check ---\n")
    min_btc = min_notional / btc_price
    min_btc_rounded = max(0.0001, int(min_btc / 0.0001 + 1) * 0.0001)  # Round UP
    min_actual_notional = min_btc_rounded * btc_price
    min_margin_2x = min_actual_notional / 2
    min_margin_3x = min_actual_notional / 3
    
    print(f"Min Size: {min_btc_rounded:.4f} BTC (${min_actual_notional:.2f} notional)")
    print(f"Margin @ 2x: ${min_margin_2x:.2f} - {'✅' if min_margin_2x <= capital else '❌'}")
    print(f"Margin @ 3x: ${min_margin_3x:.2f} - {'✅' if min_margin_3x <= capital else '❌'}")
    
    # Recommended
    print("\n--- RECOMMENDATION ---\n")
    if min_margin_3x <= capital:
        print(f"✅ BTC is AFFORDABLE!")
        print(f"   Minimum: {min_btc_rounded:.4f} BTC (${min_actual_notional:.2f})")
        print(f"   Maximum @ 3x: {max_btc_rounded:.4f} BTC (${max_notional:,.2f})")
    else:
        print(f"❌ BTC requires minimum ${min_margin_2x:.2f} margin @ 2x leverage")
        print(f"   Your capital: ${capital}")
        print(f"   Shortfall: ${min_margin_2x - capital:.2f}")
    
except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()
