import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import settings

db_path = settings.database_url.replace("sqlite:///", "", 1)
con = sqlite3.connect(db_path)
existing = {row[1] for row in con.execute("PRAGMA table_info(outreach)")}

if not existing:
    print("outreach table not created yet; nothing to do")
else:
    for column in ("sender", "error"):
        if column not in existing:
            con.execute(f"ALTER TABLE outreach ADD COLUMN {column} VARCHAR(500)")
            print(f"Added outreach.{column}")
    con.commit()
    print("outreach columns OK")
con.close()