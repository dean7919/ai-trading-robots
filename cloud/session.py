#!/usr/bin/env python3
"""Cloud runner: runs the robots' normal cycle (every loop_seconds, 15 s by default) for up to N seconds, then exits
so the caller can save the data. Same robots and rules as `run.py start`, minus the local control panel."""
import os, sys, time, traceback
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import run  # noqa: E402

def main(seconds):
    end = time.time() + seconds
    ctx = run.build()
    op = run.Operation(ctx)
    # remember when the slow jobs last ran, so restarts don't redo them every time
    op.last.update(ctx.db.get("cloud_last", {}))
    ctx.db.log("strategy", "Cloud session started (paper trading only)")
    while time.time() < end:
        try:
            op.cycle()
        except Exception as e:
            ctx.db.log("strategy", f"Cycle error: {e}", "error", trace=traceback.format_exc()[-1500:])
        ctx.db.put("cloud_last", {k: v for k, v in op.last.items() if k in ("insider", "premarket", "report", "scan")})
        time.sleep(ctx.cfg["schedule"]["loop_seconds"])
    t = getattr(op, "_ins", None)
    if t is not None and t.is_alive():
        t.join(120)  # let a filing download finish before saving

if __name__ == "__main__":
    main(float(sys.argv[1]))
