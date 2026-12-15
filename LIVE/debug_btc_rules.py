#!/usr/bin/env python3
"""Debug BTC market rule extraction"""

import ccxt

try:
    exchange = ccxt.krakenfutures()
    markets = exchange.load_markets()
    
    btc = markets.get('BTC/USD:USD', {})
    
    print("\n=== Raw BTC Market Data ===\n")
    print(f"contractSize: {btc.get('contractSize')}")
    print(f"lot: {btc.get('lot')}")
    print(f"\nlimits.amount:")
    amount_limits = btc.get('limits', {}).get('amount', {})
    print(f"  step: {amount_limits.get('step')}")
    print(f"  min: {amount_limits.get('min')}")
    print(f"  max: {amount_limits.get('max')}")
    
    print(f"\nprecision:")
    precision = btc.get('precision', {})
    print(f"  amount: {precision.get('amount')}")
    print(f"  price: {precision.get('price')}")
    
    # Simulate bot's logic
    print("\n=== Bot Logic Simulation ===\n")
    
    step = 0.0
    step = float(amount_limits.get("step") or 0.0)
    print(f"1. step from limits.amount.step: {step}")
    
    if step <= 0:
        prec_amt = precision.get("amount")
        print(f"2. precision.amount: {prec_amt}")
        if isinstance(prec_amt, (int, float)):
            # v2.0.1: CRITICAL - precision.amount can be either:
            # - Number of decimal places (int >= 1, e.g., 4 means 0.0001)
            # - Actual step value (float < 1, e.g., 0.0001)
            if prec_amt >= 1:
                # Decimal places format (e.g., 4 -> 10^-4 = 0.0001)
                step = 10 ** (-int(prec_amt))
                print(f"3. step from precision (decimal places): {step}")
            elif 0 < prec_amt < 1:
                # Direct step value format (e.g., 0.0001)
                step = prec_amt
                print(f"3. step from precision (direct value): {step}")
            else:
                # prec_amt == 0 or negative: use fallback
                step = 0.0001
                print(f"3. step from fallback: {step}")
    
    if step <= 0:
        step = float(btc.get("lot") or 0.0001)
        print(f"4. step from lot: {step}")
    
    print(f"\nFinal step: {step}")
    print(f"force_int would be: {step >= 1.0}")
    
except Exception as e:
    print(f"Error: {e}")
    import traceback
    traceback.print_exc()
