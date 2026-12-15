from dotenv import load_dotenv
import os

load_dotenv('.env')
print(f"DB_PATH: {os.getenv('DB_PATH')}")
print(f"JOURNAL_DB: {os.getenv('JOURNAL_DB')}")

# Check what dashboard runner will use
db_path = os.getenv("DB_PATH", "journal.sqlite")
journal_path = os.getenv("JOURNAL_DB") or db_path
print(f"\nDashboard runner will use:")
print(f"  db_path: {db_path}")
print(f"  journal_path: {journal_path}")

# Check if file exists
import os.path
if os.path.exists(db_path):
    print(f"\n✅ {db_path} exists")
    import sqlite3
    conn = sqlite3.connect(db_path)
    cur = conn.cursor()
    cur.execute("SELECT COUNT(*) FROM events WHERE kind='close'")
    count = cur.fetchone()[0]
    print(f"   Close events: {count}")
    conn.close()
else:
    print(f"\n❌ {db_path} NOT FOUND")
