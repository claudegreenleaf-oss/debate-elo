"""Refresh the cache for the 2026-27 season.
The sweep cached every dump "forever", which is right for a finished tournament
and wrong for one that had not happened yet when it was fetched. Re-ask:
  1. cached dumps (id >= LO) whose tournament ends on or after CUTOFF,
  2. recorded misses (id >= LO), which may have been unpublished at the time,
  3. every id above the old ceiling, until GAP consecutive misses.
Every id it touches is then dropped from the classification manifest. The
manifest only parses ids it has not seen, so a tournament classified while it
was still empty keeps its "no ballots" verdict after the dump is refreshed -
which is how Harvard and Yale went missing from the first 2026-27 rebuild.

--new-only skips 2 and narrows 1: it fetches ids above the highest one cached,
plus cached dumps saved before their tournament finished (and it has finished
since), so a mid-season update asks only for results we lack. It also drops every
dump written after the manifest was last saved, which covers a full refresh that
was interrupted before it reached its own manifest step.
"""
import argparse, gzip, json, sys, time
from concurrent.futures import ThreadPoolExecutor
from npdl_elo import discover, fetch
from npdl_elo.config import CACHE
LO, CUTOFF, OLD_CEIL, GAP = 34000, "2026-07-15", 41000, 400
ap = argparse.ArgumentParser()
ap.add_argument("--new-only", action="store_true")
args = ap.parse_args()
def end_of(tid):
    try:
        with gzip.open(CACHE / f"tourn_{tid}.json.gz", "rb") as fh:
            d = fetch._loads(fh.read())
        return str(d.get("end") or d.get("start") or "")[:10]
    except Exception:
        return "9999"
cached = sorted(int(p.name[6:-8]) for p in CACHE.glob("tourn_*.json.gz") if int(p.name[6:-8]) >= LO)
with ThreadPoolExecutor(32) as ex:
    ends = dict(zip(cached, ex.map(end_of, cached)))
if args.new_only:
    # "New" also means results we have never seen: a dump saved on or before
    # its tournament's last day, for a tournament that has finished since.
    today = time.strftime("%Y-%m-%d")
    saved = {t: time.strftime("%Y-%m-%d", time.localtime(fetch._dump_path(t).stat().st_mtime)) for t in cached}
    stale = [t for t, e in ends.items() if saved[t] <= e < today]
    misses, ceil = [], max(cached[-1], OLD_CEIL)
else:
    stale = [t for t, e in ends.items() if e >= CUTOFF]
    misses = sorted(t for t in fetch._load_misses() if t >= LO)
    ceil = OLD_CEIL
print(f"stale cached {len(stale)}  misses to re-ask {len(misses)}  sweeping above {ceil}", flush=True)
def go(ids, label):
    done = [0]
    def cb(d, total):
        if d % 200 == 0 or d == total:
            print(f"  {label} {d}/{total}", flush=True)
    fetch.prefetch(ids, refresh=True, on_done=cb)
go(stale, "stale")
# A re-asked miss that is still a miss is already recorded; one that now has
# data writes its file, and is_cached wins over the miss list.
go(misses, "misses")
tid, gap, new = ceil + 1, 0, 0
while gap < GAP:
    block = list(range(tid, tid + 200))
    go(block, f"new@{tid}")
    for t in block:
        if fetch._dump_path(t).exists():
            gap, new = 0, new + 1
        else:
            gap += 1
    tid += 200
print(f"new ids cached {new}, swept to {tid - 1}", flush=True)
man_mtime = discover.manifest_path().stat().st_mtime if discover.manifest_path().exists() else 0
man = discover.load_manifest()
touched = {str(t) for t in stale} | {str(t) for t in misses} | {str(t) for t in range(ceil + 1, tid)}
touched |= {p.name[6:-8] for p in CACHE.glob("tourn_*.json.gz") if p.stat().st_mtime > man_mtime}
dropped = [k for k in touched if man["tournaments"].pop(k, "absent") != "absent"]
discover.save_manifest(man)
print(f"manifest: dropped {len(dropped)} refreshed ids for reclassification", flush=True)
print("REFRESH_DONE", flush=True)
