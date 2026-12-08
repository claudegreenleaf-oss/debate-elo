#!/usr/bin/env bash
# Weekly refresh: pull results we lack from Tabroom, rebuild, check, deploy.
# Runs on a6000-box from the debate-elo-weekly systemd user timer (Monday
# 06:00 Pacific). The live site changes only when every step passes, the site
# verifier reports no failures, and the new build has at least as many
# tournaments and matches as the last one.
#
#     tools/weekly_refresh.sh            # full run
#     tools/weekly_refresh.sh --no-deploy
#
# Each run writes logs/weekly/<date>.log and one line to logs/weekly/status.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$(pwd)
DATE=$(date +%F)
LOGDIR=$ROOT/logs/weekly
mkdir -p "$LOGDIR"
LOG=$LOGDIR/$DATE.log
STATUS=$LOGDIR/status
COUNTS=$LOGDIR/last_counts
PY=$ROOT/.venv/bin/python
PWPY=${PWPY:-$HOME/pw-venv/bin/python}
export PYTHONPATH=$ROOT

exec 9>"$LOGDIR/.lock"
flock -n 9 || { echo "weekly: another run holds the lock" >&2; exit 1; }
exec >>"$LOG" 2>&1

fail() {
  echo "weekly: FAILED: $1"
  echo "$DATE FAILED $1 (see $LOG)" >>"$STATUS"
  exit 1
}
trap 'fail "step exited with an error near line $LINENO"' ERR

echo "== $(date) weekly refresh"

# One rolling backup, so a bad week can be undone by copying it back.
cp data/npdl.sqlite data/npdl.sqlite.weekly-prev
cp data/bundle.json data/bundle.json.weekly-prev

"$PY" tools/refresh_season.py --new-only
"$PY" -m npdl_elo build --from-cache --no-expand --shards 32
"$PY" -m npdl_elo publish --no-csv
"$PY" -m npdl_elo site | tee "$LOGDIR/.site.out"

"$PWPY" tools/verify_site.py --screens | tee "$LOGDIR/.verify.out"
line=$(grep -E '^[0-9]+/[0-9]+ passed' "$LOGDIR/.verify.out" | tail -1 || true)
[ -n "$line" ] || fail "verifier printed no result line"
passed=${line%%/*}; rest=${line#*/}; total=${rest%% *}
[ "$passed" = "$total" ] || fail "verifier: $line"

# "bundle: 17,278 debaters, 1,118 tournaments, 100,707 matches, 15 seasons"
b=$(grep -E '^ *bundle: ' "$LOGDIR/.site.out" | tail -1 | tr -d ,)
t=$(sed -E 's/.* ([0-9]+) tournaments.*/\1/' <<<"$b")
m=$(sed -E 's/.* ([0-9]+) matches.*/\1/' <<<"$b")
[[ "$t" =~ ^[0-9]+$ && "$m" =~ ^[0-9]+$ ]] || fail "could not read counts from: $b"
if [ -s "$COUNTS" ]; then
  read -r t0 m0 <"$COUNTS"
  [ "$t" -ge "$t0" ] || fail "tournaments fell from $t0 to $t"
  [ "$m" -ge "$m0" ] || fail "matches fell from $m0 to $m"
else
  t0=$t; m0=$m
fi

if [ "${1:-}" = "--no-deploy" ]; then
  echo "$DATE BUILT (not deployed) $t tournaments (+$((t - t0))), $m matches (+$((m - m0)))" >>"$STATUS"
  exit 0
fi

SKIP_BUILD=1 ./site/deploy.sh
echo "$t $m" >"$COUNTS"
echo "$DATE DEPLOYED $t tournaments (+$((t - t0))), $m matches (+$((m - m0))), verifier $line" >>"$STATUS"
echo "== $(date) done"
