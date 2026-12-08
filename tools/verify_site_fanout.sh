#!/usr/bin/env bash
# Run the site verification across many parallel browsers on a6000-box.
#
# The entity pass is embarrassingly parallel - each drilldown is independent - so
# it shards. The box has 128 cores; a headless Chromium context costs far more
# memory than CPU, so the default worker count is deliberately below core count.
#
#   tools/verify_site_fanout.sh --setup            # once: install playwright there
#   tools/verify_site_fanout.sh 4000 64            # 4000 entities per kind, 64 workers
#   tools/verify_site_fanout.sh 200 8 --local      # same thing on this laptop
#
# Results land in reports/verify/ as one JSON per shard, then are merged.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BOX="${VERIFY_BOX:-nvcell@a6000-box}"
REMOTE="${VERIFY_REMOTE_DIR:-/tmp/debate-elo-verify}"
PORT="${VERIFY_PORT:-8731}"
# The box's system python is PEP 668 externally-managed, so playwright cannot be
# pip-installed into it; --setup builds this venv instead.
RPY="${VERIFY_REMOTE_PYTHON:-\$HOME/pw-venv/bin/python}"

if [[ "${1:-}" == "--setup" ]]; then
  echo "==> installing playwright on $BOX"
  ssh "$BOX" "python3 -m venv \$HOME/pw-venv && \
              \$HOME/pw-venv/bin/pip install --quiet playwright && \
              \$HOME/pw-venv/bin/python -m playwright install chromium"
  # The browser's shared libraries are a root install and separate from the venv.
  ssh "$BOX" "sudo -n \$HOME/pw-venv/bin/python -m playwright install-deps chromium" \
    || echo "!!  install-deps needs sudo on $BOX; run it there if chromium fails to launch"
  echo "==> done"
  exit 0
fi

N="${1:-500}"
WORKERS="${2:-32}"
LOCAL=""
[[ "${3:-}" == "--local" ]] && LOCAL=1

OUT="$ROOT/reports/verify"
rm -rf "$OUT"; mkdir -p "$OUT"

run_shards() {   # $1 = working dir, $2 = url
  local dir="$1" url="$2"
  local pids=()
  for ((i = 0; i < WORKERS; i++)); do
    python3 "$dir/tools/verify_site.py" \
      --url "$url" --db "$dir/data/npdl.sqlite" \
      --entities "$N" --shard "$i/$WORKERS" \
      --out "$dir/reports/verify/shard-$i.json" > "$dir/reports/verify/shard-$i.log" 2>&1 &
    pids+=($!)
  done
  local fail=0
  for p in "${pids[@]}"; do wait "$p" || fail=1; done
  return 0
}

if [[ -n "$LOCAL" ]]; then
  # A headless Chromium context is roughly half a gigabyte. Fanning these out on
  # the laptop once took it down hard enough to reboot mid-run, losing the
  # session; the box exists precisely so that does not happen. --local stays for
  # debugging one shard, not for the real pass.
  if (( WORKERS > 4 )) && [[ -z "${VERIFY_FORCE_LOCAL:-}" ]]; then
    echo "!!  $WORKERS local workers will swamp this machine. Drop the worker" >&2
    echo "!!  count to <= 4, run without --local to use $BOX, or set" >&2
    echo "!!  VERIFY_FORCE_LOCAL=1 if you really mean it." >&2
    exit 2
  fi
  echo "==> serving $ROOT/site/dist on :$PORT"
  python3 -m http.server "$PORT" --directory "$ROOT/site/dist" >/dev/null 2>&1 &
  SERVER=$!
  trap 'kill $SERVER 2>/dev/null || true' EXIT
  sleep 2
  echo "==> $WORKERS workers x $N entities per kind"
  run_shards "$ROOT" "http://localhost:$PORT/index.html"
else
  echo "==> syncing to $BOX:$REMOTE"
  ssh "$BOX" "mkdir -p $REMOTE/reports/verify"
  # Only what the harness reads. bundle.json and the caches stay here.
  rsync -az --delete "$ROOT/site/dist/" "$BOX:$REMOTE/site/dist/"
  rsync -az "$ROOT/tools/verify_site.py" "$ROOT/tools/site_probe.py" \
        "$BOX:$REMOTE/tools/"
  [[ -f "$ROOT/tools/site_oracle.py" ]] && \
    rsync -az "$ROOT/tools/site_oracle.py" "$BOX:$REMOTE/tools/"
  rsync -az "$ROOT/data/npdl.sqlite" "$BOX:$REMOTE/data/"

  echo "==> $WORKERS workers x $N entities per kind on $BOX"
  ssh "$BOX" "cd $REMOTE && rm -f reports/verify/* && \
    (python3 -m http.server $PORT --directory site/dist >/dev/null 2>&1 & echo \$! > .server.pid) && \
    sleep 2 && \
    for i in \$(seq 0 \$((${WORKERS}-1))); do \
      $RPY tools/verify_site.py --url http://localhost:$PORT/index.html \
        --db $REMOTE/data/npdl.sqlite --entities $N --shard \$i/$WORKERS \
        --out $REMOTE/reports/verify/shard-\$i.json \
        > $REMOTE/reports/verify/shard-\$i.log 2>&1 & \
    done; wait; kill \$(cat .server.pid) 2>/dev/null || true"

  rsync -az "$BOX:$REMOTE/reports/verify/" "$OUT/"
fi

echo "==> merging"
python3 - "$OUT" <<'PY'
import json, pathlib, sys, collections
out = pathlib.Path(sys.argv[1])
checks = fails = known = 0
by_check = collections.Counter()
seen = collections.Counter()
excluded = {}
worst = []
for f in sorted(out.glob("shard-*.json")):
    d = json.loads(f.read_text())
    checks += d["checks"]; fails += d["failures"]; known += d.get("known", 0)
    for k, v in (d.get("excluded") or {}).items():
        excluded[k] = v            # same census in every shard, not a sum
    for r in d["results"]:
        if r.get("observation"):
            seen[f"{r.get('kind','')}/{r['check']}"] += 1
        if not r["ok"]:
            by_check[f"{r.get('kind','')}/{r['check']}"] += 1
            if len(worst) < 60:
                worst.append(r)
merged = {"checks": checks, "failures": fails, "known_console": known,
          "ambiguous_labels_excluded": excluded,
          "observations": dict(seen.most_common()),
          "by_check": dict(by_check.most_common()), "sample_failures": worst}
(out / "summary.json").write_text(json.dumps(merged, indent=1))
print(f"{checks - fails}/{checks} passed across {len(list(out.glob('shard-*.json')))} shards")
for k, n in by_check.most_common(20):
    print(f"  {n:6d}  {k}")
if known:
    print(f"\n  {known} known console errors (docs/site-audit-findings.md D)")
for k, n in seen.most_common():
    # Passed its checks, but the reader would not have found it first.
    print(f"  {n} {k}")
if excluded:
    # Stated, never silent: these entities exist and were NOT checked.
    print("  not sampled, label identifies more than one entity: "
          + ", ".join(f"{k} {v}" for k, v in sorted(excluded.items())))
print(f"\nfull report: {out/'summary.json'}")
PY
