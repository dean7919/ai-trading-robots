#!/bin/bash
# 11:05 PM Eastern: writes the nightly analysis and posts it as a GitHub notification (you get an email).
cd "$(dirname "$0")/.." || exit 1
export TZ=America/New_York
if [ "$(date +%H)" != "23" ] && [ "$1" != "--now" ]; then echo "Not 11 PM Eastern ($(date)). Skipping."; exit 0; fi
bash cloud/load_state.sh
python3 schedule/nightly_analysis.py --no-send | tee /tmp/nightly.txt
DAY=$(date +%F)
python3 cloud/post_report.py "$DAY" /tmp/nightly.txt "reports/analysis/$DAY.md"
bash cloud/save_state.sh
