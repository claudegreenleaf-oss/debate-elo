"""Build tourn_id -> IANA timezone from the shared per-tournament dump cache, once.

    python tools/build_tourn_timezones.py
    python tools/build_tourn_timezones.py --force

Round `start_time` (and tournament `start`) are stored in the per-format
databases as if they were UTC - confirmed against a tournament whose own
`timezone` field is "America/New_York": round 1 reads "13:00:00" on a day that
was EDT (UTC-4), giving 09:00 local, a plausible first-round time; read as
local time directly it would be 1pm, an implausible time to START a one-day
tournament with five more rounds after it. There is no timezone column on
`rounds` or `tournaments` in the per-format databases, so converting a round's
own date to local time (see `npdl_elo/topics.match_dates`) needs each
tournament's timezone, which only the raw dump carries.

This scans the shared dump cache (`data/cache/tourn_*.json.gz`, ~33,500 files,
a few minutes) ONCE and never re-scans while the cache file exists, same
policy as `fetch_nsda_topics.py`. It reads only the top-level `timezone` key
of each dump, not the round data inside it.

Writes `data/cache/tourn_timezones.json`:
    {"built_at": "...", "n_files": N, "n_with_timezone": N, "n_missing_timezone": N,
     "n_unreadable": N, "timezones": {"<tourn_id>": "<IANA name>", ...}}
"""
from __future__ import annotations

import argparse
import datetime
import gzip
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import config, topics


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true", help="rebuild even if cached")
    args = ap.parse_args(argv)

    path = topics.tourn_tz_cache_path()
    if path.exists() and not args.force:
        print(f"already built: {path} (use --force to rebuild)")
        return

    files = sorted(config.CACHE.glob("tourn_*.json.gz"))
    if not files:
        sys.exit(f"build_tourn_timezones: no tourn_*.json.gz under {config.CACHE}")

    timezones: dict[str, str] = {}
    missing = 0
    unreadable = 0
    for i, f in enumerate(files):
        tourn_id = f.name[len("tourn_"):-len(".json.gz")]
        try:
            with gzip.open(f) as fh:
                dump = json.load(fh)
        except (OSError, json.JSONDecodeError):
            unreadable += 1
            continue
        tz = dump.get("timezone")
        if tz:
            timezones[tourn_id] = tz
        else:
            missing += 1
        if (i + 1) % 5000 == 0:
            print(f"  {i + 1}/{len(files)}")

    payload = {
        "built_at": datetime.date.today().isoformat(),
        "source": "data/cache/tourn_*.json.gz, top-level 'timezone' field",
        "n_files": len(files),
        "n_with_timezone": len(timezones),
        "n_missing_timezone": missing,
        "n_unreadable": unreadable,
        "timezones": timezones,
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    print(f"wrote {path}")
    print(f"  {len(timezones)}/{len(files)} tournaments with a timezone "
          f"({missing} missing, {unreadable} unreadable)")


if __name__ == "__main__":
    main()
