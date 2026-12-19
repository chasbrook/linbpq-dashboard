#!/usr/bin/env python3
"""Fills the demo database with 24 hours of green polls so the 24 h bar isn't empty.
Usage: python3 demo/seed_history.py /path/to/dashboard.db   (run once, before the first start)"""
import sqlite3, sys, time
db = sqlite3.connect(sys.argv[1] if len(sys.argv) > 1 else "demo-data/dashboard.db")
db.execute("CREATE TABLE IF NOT EXISTS polls(ts REAL PRIMARY KEY, node INTEGER, bbs INTEGER, fwd INTEGER)")
db.execute("CREATE TABLE IF NOT EXISTS kv(k TEXT PRIMARY KEY, v TEXT)")
db.execute("INSERT OR REPLACE INTO kv VALUES('polls_v2', ?)", (str(time.time()),))   # keep the app from clearing them
now = time.time()
for i in range(720):
    ts = now - 86400 + i * 120
    # a short forwarding stall in the night, for colour
    db.execute("INSERT OR REPLACE INTO polls VALUES(?,?,?,?)", (ts, 1, 1, 0 if 300 <= i < 312 else 1))
db.commit()
print("seeded", db.execute("SELECT count(*) FROM polls").fetchone()[0], "polls")
