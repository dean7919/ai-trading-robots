#!/bin/bash
# Runs the robots from 12:00 AM until 11:00 PM (Mac clock), restarting them if they crash.
# Started daily at midnight (and at login) by ~/Library/LaunchAgents/com.aitradingrobots.schedule.plist,
# which wraps this script in `caffeinate -i` so the Mac does not idle-sleep while it runs.
# To pause the schedule: create a file named PAUSED in this folder. Delete it to resume.
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR" || exit 1
mkdir -p logs
LOG="logs/robots.log"
HERE="$DIR/schedule"
hour() { echo $((10#$(date +%H))); }

# Keep the log small: if it is over 5 MB, keep only the last 1 MB.
if [ -f "$LOG" ] && [ "$(stat -f%z "$LOG")" -gt 5000000 ]; then
  tail -c 1000000 "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
fi

echo "$(date '+%F %T') schedule: starting (runs until 23:00)" >> "$LOG"
while [ "$(hour)" -lt 23 ] && [ ! -f "$HERE/PAUSED" ]; do
  /usr/bin/python3 run.py start >> "$LOG" 2>&1 &
  PID=$!
  while kill -0 "$PID" 2>/dev/null && [ "$(hour)" -lt 23 ] && [ ! -f "$HERE/PAUSED" ]; do sleep 20; done
  if kill -0 "$PID" 2>/dev/null; then kill "$PID"; wait "$PID" 2>/dev/null; fi
  [ "$(hour)" -lt 23 ] && [ ! -f "$HERE/PAUSED" ] && sleep 30   # crashed or stopped: restart after 30 s
done
echo "$(date '+%F %T') schedule: robots stopped for the night" >> "$LOG"
