"""Keeps 30 days of reports (by the date in the file name) and trims the robots' activity log to 30 days."""
import os, re, sqlite3, sys
from datetime import date, timedelta
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cut = (date.today() - timedelta(days=30)).isoformat()
for d in ("reports", "reports/analysis"):
    p = os.path.join(ROOT, d)
    for f in os.listdir(p) if os.path.isdir(p) else []:
        m = re.match(r"(\d{4}-\d{2}-\d{2})\.md$", f)
        if m and m.group(1) < cut:
            os.remove(os.path.join(p, f))
db = os.path.join(ROOT, "data", "trading.db")
if os.path.exists(db):
    con = sqlite3.connect(db)
    try:
        con.execute("DELETE FROM robot_log WHERE ts < ?", (cut,)); con.commit()
    except sqlite3.Error:
        pass
    con.close()
