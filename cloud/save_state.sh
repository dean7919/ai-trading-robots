#!/bin/bash
# Saves the robots' data to the "state" branch and the online dashboard to the "gh-pages" branch.
# Each is a single commit that replaces the last one, so the project never grows.
cd "$(dirname "$0")/.." || exit 1
REMOTE="https://x-access-token:${GITHUB_TOKEN}@github.com/${GITHUB_REPOSITORY}.git"
push_dir() {  # $1 folder  $2 branch
  ( cd "$1" && git init -q && git checkout -q -b "$2" && git add -A \
    && git -c user.name=robots -c user.email=robots@users.noreply.github.com commit -qm "$2 $(date -u +%FT%TZ)" \
    && git push -fq "$REMOTE" "$2" ) || echo "save of $2 failed"
}
python3 cloud/prune.py
S=$(mktemp -d); mkdir -p "$S/data"
python3 -c "import sqlite3,sys;s=sqlite3.connect('data/trading.db');d=sqlite3.connect(sys.argv[1]);s.backup(d);d.close()" "$S/data/trading.db"
[ -f data/user_settings.json ] && cp data/user_settings.json "$S/data/"
[ -d reports ] && cp -r reports "$S/"
push_dir "$S" state
if [ "$1" != "--data-only" ]; then
  W=$(mktemp -d); python3 cloud/build_site.py "$W" && push_dir "$W" gh-pages
  # pushes from GitHub's own token don't publish the site by themselves, so ask GitHub to publish it
  curl -s -o /dev/null -X POST -H "Authorization: Bearer $GITHUB_TOKEN" -H "Accept: application/vnd.github+json" \
    "https://api.github.com/repos/${GITHUB_REPOSITORY}/pages/builds" || true
fi
rm -rf "$S" "$W"
