"""Computer notifications. On a Mac uses the built-in Notification Center via osascript (no extra software)."""
import platform, subprocess

PRI = {"LOW": 1, "MEDIUM": 2, "HIGH": 3}


def mac_notify(title, body):
    if platform.system() != "Darwin":
        return False
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')[:220]
    try:
        subprocess.run(["osascript", "-e", f'display notification "{esc(body)}" with title "{esc(title)}" sound name "Glass"'],
                       timeout=5, capture_output=True)
        return True
    except Exception:
        return False


def flush(db, cfg, sender=mac_notify):
    """Send every un-notified alert at or above the configured priority. Returns how many were sent."""
    if not cfg["notifications"]["mac"]:
        return 0
    floor = PRI.get(cfg["notifications"]["min_priority"], 2)
    sent = 0
    for a in db.q("SELECT * FROM alerts WHERE notified=0 ORDER BY id"):
        if PRI.get(a["priority"], 1) >= floor:
            sender(f"[{a['priority']}] {a['title']}", (a["detail"] or "") + " · Paper trading only")
            sent += 1
        db.x("UPDATE alerts SET notified=1 WHERE id=?", (a["id"],))
    return sent
