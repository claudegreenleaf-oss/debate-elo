"""Scope check against Tabroom's own Tournament of Champions bid circuit.

tocbidlist.com is unreachable (307, and its APIs 404), but the national circuit
does not need a third-party list: Tabroom defines it as circuit 228,
"Tournament of Champions". This refreshes the membership and reports how much
of each format - and of each format's top 100 - is circuit competition.

The question this answers is NOT "should we rate only these", which would throw
away four fifths of the data. It is "are the leaderboards actually driven by
circuit debate, or by whoever entered the most local tournaments".

    python tools/toc_circuit.py            # report from the saved id list
    python tools/toc_circuit.py --refresh  # re-crawl the circuit calendar first
"""
from __future__ import annotations

import argparse
import pathlib
import re
import sqlite3
import sys
import time
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from npdl_elo import config  # noqa: E402

CIRCUIT_ID = 228
CALENDAR = ("https://www.tabroom.com/index/circuit/calendar.mhtml"
            "?circuit_id=%d&year=%d")
SEASONS = range(2013, 2027)
ID_FILE = pathlib.Path(__file__).resolve().parents[1] / "data" / "toc_circuit_ids.txt"


def refresh(path: pathlib.Path = ID_FILE) -> set[int]:
    """Re-crawl the circuit calendar, one polite request per season."""
    found: set[int] = set()
    for year in SEASONS:
        req = urllib.request.Request(CALENDAR % (CIRCUIT_ID, year),
                                     headers={"User-Agent": "Mozilla/5.0"})
        try:
            with urllib.request.urlopen(req, timeout=45) as fh:
                html = fh.read().decode("utf-8", "replace")
        except Exception as exc:                     # noqa: BLE001
            print(f"  {year}: {exc}", file=sys.stderr)
            continue
        ids = {int(m) for m in re.findall(r"tourn_id=(\d+)", html)}
        found |= ids
        print(f"  {year}: {len(ids)} tournaments")
        time.sleep(1)                                # be a good citizen
    if found:
        path.write_text("\n".join(str(i) for i in sorted(found)) + "\n")
    return found


def load(path: pathlib.Path = ID_FILE) -> set[int]:
    if not path.exists():
        return set()
    return {int(x) for x in path.read_text().split()}


def report(toc: set[int]) -> None:
    print(f"TOC circuit tournaments: {len(toc)}\n")
    print(f"{'format':8}{'in data':>9}{'circuit matches':>18}"
          f"{'top-100 entries on circuit':>30}")
    for fmt in config.RATED_FORMATS:
        config.set_format(fmt)
        try:
            conn = sqlite3.connect(config.db_path(fmt))
            ours = {r[0] for r in conn.execute("SELECT tourn_id FROM tournaments")}
        except sqlite3.Error as exc:
            print(f"{fmt:8} unavailable ({exc})")
            continue
        have = ours & toc
        total = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
        marks = ",".join("?" * len(have)) if have else "NULL"
        cm = conn.execute(
            f"SELECT COUNT(*) FROM matches WHERE tourn_id IN ({marks})",
            list(have)).fetchone()[0] if have else 0
        top = [r[0] for r in conn.execute(
            "SELECT person_id FROM debater_ratings WHERE rounds >= 20"
            " ORDER BY peak_elo DESC LIMIT 100")]
        on = off = 0
        if top and have:
            pm = ",".join("?" * len(top))
            on = conn.execute(
                f"SELECT COUNT(*) FROM entry_debaters ed JOIN entries e"
                f" USING (entry_id) WHERE ed.person_id IN ({pm})"
                f" AND e.tourn_id IN ({marks})", top + list(have)).fetchone()[0]
            off = conn.execute(
                f"SELECT COUNT(*) FROM entry_debaters ed JOIN entries e"
                f" USING (entry_id) WHERE ed.person_id IN ({pm})"
                f" AND e.tourn_id NOT IN ({marks})", top + list(have)).fetchone()[0]
        print(f"{fmt:8}{len(have):>9}{cm:>10,}/{total:<7,}"
              f"({100*cm/max(total,1):4.1f}%)"
              f"{on:>13,}/{on+off:<7,}({100*on/max(on+off,1):4.1f}%)")
        conn.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--refresh", action="store_true",
                    help="re-crawl the circuit calendar before reporting")
    args = ap.parse_args()
    ids = refresh() if args.refresh else load()
    if not ids:
        sys.exit("no circuit ids; run with --refresh")
    report(ids)
