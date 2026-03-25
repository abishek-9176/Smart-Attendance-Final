import sqlite3
import json
db = sqlite3.connect('attendance.db')
db.row_factory = sqlite3.Row
rows = db.execute("SELECT * FROM attendance ORDER BY timestamp DESC LIMIT 5").fetchall()
print(json.dumps([dict(r) for r in rows], indent=2))
