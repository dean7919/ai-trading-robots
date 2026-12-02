#!/bin/bash
# One market-day shift: runs the robots (checks every 15 seconds) from 8:15 AM to 4:40 PM Eastern, weekdays.
# GitHub limits a job to 6 hours, so the day is covered by two back-to-back shifts.
# Saves the data and refreshes the online dashboard every 10 minutes, and restarts the robots if they crash.
cd "$(dirname "$0")/.." || exit 1
export TZ=America/New_York
now_min() { echo $((10#$(date +%H) * 60 + 10#$(date +%M))); }
DOW=$(date +%u)
if [ "$DOW" -gt 5 ] || [ "$(now_min)" -lt $((8*60+15)) ] || [ "$(now_min)" -ge $((16*60+40)) ]; then
  echo "Outside market-day hours ($(date)). Nothing to do."; exit 0
fi
SHIFT_END=$(( $(date +%s) + 5*3600 + 40*60 ))
DAY_END=$(date -d "today 16:40" +%s)
END=$(( SHIFT_END < DAY_END ? SHIFT_END : DAY_END ))
bash cloud/load_state.sh
echo "Shift running until $(date -d @$END)"
while [ "$(date +%s)" -lt "$END" ]; do
  LEFT=$(( END - $(date +%s) )); CHUNK=$(( LEFT < 600 ? LEFT : 600 ))
  python3 cloud/session.py "$CHUNK" || { echo "Robots crashed, restarting in 30 s"; sleep 30; }
  bash cloud/save_state.sh
done
echo "Shift finished $(date)"
