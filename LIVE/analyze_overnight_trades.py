import ccxt
import os
from dotenv import load_dotenv
from datetime import datetime, timedelta

load_dotenv()

ex = ccxt.krakenfutures({
    'apiKey': os.getenv('KRAKENF_API_KEY'),
    'secret': os.getenv('KRAKENF_SECRET'),
})

since = int((datetime.now() - timedelta(hours=24)).timestamp() * 1000)
fills = ex.fetch_my_trades(since=since)

# Analyze by symbol
symbols_pnl = {}
for f in fills:
    sym = f['symbol']
    if sym not in symbols_pnl:
        symbols_pnl[sym] = {'fills': [], 'pnl': 0}
    
    symbols_pnl[sym]['fills'].append(f)
    if f['side'] == 'buy':
        symbols_pnl[sym]['pnl'] -= f['cost']
    else:
        symbols_pnl[sym]['pnl'] += f['cost']

# Sort by PnL
sorted_symbols = sorted(symbols_pnl.items(), key=lambda x: x[1]['pnl'])

print("=" * 80)
print("OVERNIGHT TRADING ANALYSIS (Last 24h)")
print("=" * 80)
print()

for sym, data in sorted_symbols:
    pnl = data['pnl']
    fills_count = len(data['fills'])
    
    if abs(pnl) < 0.01:
        continue
    
    status = "✅ WIN" if pnl > 0 else "❌ LOSS"
    print(f"{status} {sym:15s} | PnL: {pnl:8.2f} USD | Fills: {fills_count:2d}")
    
    # Show individual fills
    for i, f in enumerate(data['fills'], 1):
        dt = datetime.fromisoformat(f['datetime'].replace('Z', '+00:00'))
        time_str = dt.strftime('%H:%M:%S')
        side_arrow = "BUY ↑" if f['side'] == 'buy' else "SELL↓"
        fee_cost = f.get('fee', {}).get('cost', 0) or 0
        print(f"  {i:2d}. {time_str} | {side_arrow} {f['amount']:8.2f} @ {f['price']:10.4f} = ${f['cost']:8.2f} | Fee: ${fee_cost:.2f}")
    print()

total_pnl = sum(d['pnl'] for d in symbols_pnl.values())
wins = sum(1 for d in symbols_pnl.values() if d['pnl'] > 0)
losses = sum(1 for d in symbols_pnl.values() if d['pnl'] < 0)

print("=" * 80)
print(f"TOTAL PnL: {total_pnl:.2f} USD")
print(f"Win Rate: {wins}/{wins+losses} = {wins/(wins+losses)*100:.1f}%")
print(f"Total Fills: {len(fills)}")
print("=" * 80)
