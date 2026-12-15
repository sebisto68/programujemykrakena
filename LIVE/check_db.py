import sqlite3
import time
from datetime import datetime

conn = sqlite3.connect('adaptive_trades.sqlite')
cur = conn.cursor()

# List tables
cur.execute("SELECT name FROM sqlite_master WHERE type='table'")
tables = [row[0] for row in cur.fetchall()]
print(f"Tables in database: {tables}")

# Check events table
if 'events' in tables:
    cur.execute("SELECT COUNT(*) FROM events WHERE kind='close'")
    close_count = cur.fetchone()[0]
    print(f"\nTotal close events: {close_count}")
    
    # Check events from today (after 00:00 UTC)
    today_ts = int(datetime(2026, 1, 7, 0, 0, 0).timestamp())
    cur.execute(f"SELECT COUNT(*) FROM events WHERE kind='close' AND ts > {today_ts}")
    today_count = cur.fetchone()[0]
    print(f"Close events today (after 00:00 UTC): {today_count}")
    
    # Last 10 events
    cur.execute("SELECT ts, symbol, side, pnl FROM events WHERE kind='close' ORDER BY ts DESC LIMIT 10")
    print("\nLast 10 close events:")
    for row in cur.fetchall():
        dt = datetime.fromtimestamp(row[0])
        print(f"  {dt} - {row[1]} {row[2]} PnL: ${row[3]:.2f}" if row[3] else f"  {dt} - {row[1]} {row[2]}")

conn.close()
