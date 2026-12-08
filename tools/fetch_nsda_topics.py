"""Fetch and cache the NSDA topics page, once.

    python tools/fetch_nsda_topics.py            # no-op if the cache exists
    python tools/fetch_nsda_topics.py --force     # re-fetch anyway

The cache (`data/cache/nsda_topics.json`) carries the source URL and the fetch
date inside it, and everything downstream - `npdl_elo/topics.py`, `tools/
topic_skew.py` - reads only the cache, never the network. This script is the
one place that may hit the network for this data, and it does so once.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import topics


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--force", action="store_true", help="re-fetch even if cached")
    args = ap.parse_args(argv)

    existed = topics.cache_path().exists()
    path = topics.fetch_nsda_cache(force=args.force)
    if existed and not args.force:
        print(f"cache already present, not re-fetched: {path}")
        return
    html, meta = topics.load_cached_html(path)
    cal = topics.parse_calendar(html, meta["source_url"])
    from collections import Counter
    counts = Counter(w.format for w in cal["windows"])
    print(f"wrote {path}")
    print(f"  source: {meta['source_url']}  fetched: {meta['fetched_at']}")
    for fmt in ("ld", "pf", "policy"):
        seasons = sorted({w.season for w in cal["windows"] if w.format == fmt})
        print(f"  {fmt}: {counts[fmt]} windows, seasons {seasons[0]}-{seasons[-1]}"
              if seasons else f"  {fmt}: none parsed")
    print(f"  excluded (NCFL): {len(cal['excluded'])}  unparsed: {len(cal['unparsed'])}")


if __name__ == "__main__":
    main()
