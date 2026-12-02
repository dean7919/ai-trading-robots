"""Builds the online, view-only dashboard: the same control panel page, reading saved data files instead of the Mac."""
import json, os, sys
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import run  # noqa: E402
from core.db import ROBOTS  # noqa: E402
from dashboard.server import overview, robot_page  # noqa: E402

out = sys.argv[1]
os.makedirs(os.path.join(out, "api", "robot"), exist_ok=True)
ctx = run.build()
dump = lambda p, d: json.dump(d, open(os.path.join(out, p), "w"), default=str)
dump("api/overview.json", overview(ctx))
for k in ROBOTS:
    dump(f"api/robot/{k}.json", robot_page(ctx, k))
html = open(os.path.join(ROOT, "dashboard", "index.html")).read()
html = (html.replace('fetch("/api/overview")', 'fetch("api/overview.json?"+Date.now())')
            .replace('fetch("/api/robot/"+key)', 'fetch("api/robot/"+key+".json?"+Date.now())')
            .replace("async function post(url,body){",
                     'async function post(url,body){alert("This online view is read-only. Ask Claude to change settings.");return {ok:false};'))
html = html.replace("setInterval(()=>{load();", "setInterval(()=>{load();", 1).replace("},5000);", "},60000);")
banner = ('<div style="background:#1d2b3a;color:#cfe3ff;padding:8px 14px;font:14px system-ui">'
          'Online view of the paper-trading robots (simulated money, not investment advice). '
          'Updates about every 10 minutes during market hours. Read-only.</div>')
html = html.replace("<body>", "<body>" + banner, 1)
open(os.path.join(out, "index.html"), "w").write(html)
open(os.path.join(out, ".nojekyll"), "w").close()
