import json, traceback
from core.db import now, ts


class Ctx:
    """Everything a robot may use. cfg is read-only (robots cannot change limits or capital)."""
    def __init__(self, db, cfg, md, sec, broker, clock=None):
        self.db, self.cfg, self.md, self.sec, self.broker = db, cfg, md, sec, broker
        self.clock = clock or (lambda: now())

    @property
    def limits(self):
        return self.cfg["limits"]

    def today(self):
        return self.clock().date().isoformat()


class Robot:
    key = "base"

    def __init__(self, ctx):
        self.ctx, self.db = ctx, ctx.db

    @property
    def cfg(self):  # always the current read-only settings (the control panel can change them; robots cannot)
        return self.ctx.cfg

    def log(self, msg, level="info", **data):
        self.db.log(self.key, msg, level, **data)

    def analysis(self, signal_id, verdict, score, summary, **data):
        self.db.x("INSERT INTO analyses(ts, signal_id, robot, verdict, score, summary, data) VALUES (?,?,?,?,?,?,?) "
                  "ON CONFLICT(signal_id, robot) DO UPDATE SET ts=excluded.ts, verdict=excluded.verdict, score=excluded.score, "
                  "summary=excluded.summary, data=excluded.data",
                  (ts(), signal_id, self.key, verdict, score, summary, json.dumps(data, default=str)))

    def run(self, method="work", *a, **k):
        """Run one task with status tracking; errors are logged, never crash the operation."""
        self.db.status(self.key, "running")
        try:
            msg = getattr(self, method)(*a, **k)
            self.db.status(self.key, "ok", msg if isinstance(msg, str) else None)
            return msg
        except Exception as e:
            self.db.status(self.key, "error", error=f"{type(e).__name__}: {e}")
            self.log(f"{method} failed: {e}", "error", trace=traceback.format_exc()[-1500:])
            return None
