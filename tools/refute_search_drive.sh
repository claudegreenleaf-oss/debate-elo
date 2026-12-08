#!/usr/bin/env bash
# Wait for the box to go quiet, then run the claimed harness and the adversarial
# ones back to back so every number comes from the same machine state. The
# claimed harness runs first AND last as a sandwich control.
set -u
cd /tmp/debate-elo-verify
mkdir -p /tmp/refute
PY=$HOME/pw-venv/bin/python
URL=http://localhost:8799/index.html

for i in $(seq 1 240); do
  n=$(ps aux | grep -c "[v]erify_site.py")
  if [ "$n" -le 1 ]; then break; fi
  sleep 20
done
sleep 45
uptime > /tmp/refute/quiet.txt

curl -s -o /dev/null http://localhost:8799/index.html || \
  (nohup python3 -m http.server 8799 --directory site/dist >/dev/null 2>&1 </dev/null & sleep 2)

$PY /tmp/bench_search.py "$URL"                       > /tmp/refute/claimed_A.txt 2>&1
uptime >> /tmp/refute/quiet.txt
$PY tools/refute_search_perf.py "$URL" decomp,novel,memo > /tmp/refute/perf1.json 2>&1
$PY tools/refute_search_perf.py "$URL" typed,wide,old    > /tmp/refute/perf2.json 2>&1
$PY tools/refute_search_cold.py "$URL"                   > /tmp/refute/cold.json 2>&1
$PY tools/refute_search_perf.py "$URL" novel,wide 4      > /tmp/refute/perf_4x.json 2>&1
$PY /tmp/bench_search.py "$URL"                       > /tmp/refute/claimed_B.txt 2>&1
uptime > /tmp/refute/done.txt
echo FINISHED > /tmp/refute/FINISHED
