"""Posts the nightly report as a GitHub issue (GitHub emails the owner) and closes older report issues, so only one stays open."""
import json, os, sys, urllib.request
api = f"https://api.github.com/repos/{os.environ['GITHUB_REPOSITORY']}"
owner = os.environ["GITHUB_REPOSITORY"].split("/")[0]
H = {"Authorization": f"Bearer {os.environ['GITHUB_TOKEN']}", "Accept": "application/vnd.github+json"}

def call(method, url, body=None):
    r = urllib.request.Request(url, method=method, headers=H, data=json.dumps(body).encode() if body else None)
    with urllib.request.urlopen(r, timeout=30) as resp:
        return json.loads(resp.read() or b"null")

if sys.argv[1] == "--exists":  # exit 0 if that day's report is already posted
    t = f"Nightly report {sys.argv[2]}"
    found = any(i["title"] == t for i in call("GET", f"{api}/issues?state=all&labels=nightly-report&per_page=20"))
    sys.exit(0 if found else 1)
day, summary_file, report_file = sys.argv[1:4]
text = open(summary_file).read()
summary = text[text.find("AI Trading Robots,"):] if "AI Trading Robots," in text else text
report = open(report_file).read() if os.path.exists(report_file) else ""
site = f"https://{owner}.github.io/{os.environ['GITHUB_REPOSITORY'].split('/')[1]}/"
body = f"@{owner}\n\n```\n{summary.strip()}\n```\n\nDashboard: {site}\n\n---\n\n{report}"[:60000]
for i in call("GET", f"{api}/issues?state=open&labels=nightly-report&per_page=100"):
    call("PATCH", f"{api}/issues/{i['number']}", {"state": "closed"})
new = call("POST", f"{api}/issues", {"title": f"Nightly report {day}", "body": body, "labels": ["nightly-report"]})
print("Posted", new["html_url"])
