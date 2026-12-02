#!/bin/bash
# Restores the robots' data saved by the last run.
cd "$(dirname "$0")/.." || exit 1
mkdir -p data reports
if git fetch -q --depth=1 origin state 2>/dev/null; then
  git archive FETCH_HEAD | tar -x && echo "Loaded saved data"
else
  echo "No saved data yet: starting fresh"
fi
