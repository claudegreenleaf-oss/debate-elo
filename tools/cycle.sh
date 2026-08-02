#!/usr/bin/env bash
# Fast iteration: snapshot after build, re-publish from the snapshot.
#
# `build` reads the cache and does identity resolution; it does NOT depend on
# elo_params or on anything in publish. `publish` mutates its database in place
# (cleaning deletes rows), so it cannot simply be re-run - which is why every
# parameter tweak was costing a full four-format rebuild. Snapshot the built
# database once, restore it before each publish, and a parameter experiment
# costs a publish instead of a build+publish.
set -u
cd ~/debate-elo
export PYTHONPATH=~/debate-elo
PY=./.venv/bin/python
declare -A DB=( [parli]=data/npdl.sqlite [ld]=data/ld/ld.sqlite
                [pf]=data/pf/pf.sqlite [policy]=data/policy/policy.sqlite )

cmd=${1:?snapshot|publish}; shift
fmts=${*:-parli ld pf policy}

case $cmd in
  snapshot)   # build once, then keep a pristine copy
    for f in $fmts; do
      $PY -u -m npdl_elo -v --format "$f" build --from-cache --shards 32 \
          > /tmp/build_$f.log 2>&1 && cp "${DB[$f]}" "${DB[$f]}.built"
      echo "$f snapshot $( [ -f "${DB[$f]}.built" ] && echo ok || echo FAILED )"
    done ;;
  publish)    # restore, then publish - all formats concurrently
    for f in $fmts; do
      [ -f "${DB[$f]}.built" ] || { echo "$f: no snapshot"; continue; }
      cp "${DB[$f]}.built" "${DB[$f]}"
      $PY -u -m npdl_elo -v --format "$f" publish --no-csv \
          > /tmp/pub_$f.log 2>&1 &
    done
    wait
    for f in $fmts; do
      printf '%-8s %s\n' "$f" \
        "$(grep -ciE 'traceback|OperationalError' /tmp/pub_$f.log) errors"
    done ;;
esac
