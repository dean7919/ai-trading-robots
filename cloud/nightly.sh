#!/bin/bash
# Nightly analysis at 11:05 PM Eastern (or up to 2 AM if GitHub starts it late). Posts it as a GitHub issue (you get an email).
# Runs once per day: later starts that night see the report is already posted and stop.
cd "$(dirname "$0")/.." || exit 1
export TZ=America/New_York
H=$((10#$(date +%H)))
if [ "$1" != "--now" ] && [ "$H" -ne 23 ] && [ "$H" -gt 2 ]; then echo "Not report time ($(date)). Skipping."; exit 0; fi
DAY=$( [ "$H" -le 2 ] && date -d yesterday +%F || date +%F )
[ "$H" -eq 23 ] && [ "$((10#$(date +%M)))" -lt 5 ] && { echo "Too early; waiting for the 11:05 run."; exit 0; }
if python3 cloud/post_report.py --exists "$DAY"; then echo "Report for $DAY already posted."; exit 0; fi
bash cloud/load_state.sh
python3 schedule/nightly_analysis.py "$DAY" --no-send | tee /tmp/nightly.txt
python3 cloud/post_report.py "$DAY" /tmp/nightly.txt "reports/analysis/$DAY.md"
bash cloud/save_state.sh
