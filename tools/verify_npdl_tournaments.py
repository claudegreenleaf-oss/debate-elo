#!/usr/bin/env python3
"""Level 1 of the reconciliation ladder: the NPDL's own tournament tab,
`rank_<season>_751701561_1.csv`, joined directly by tourn_id (the "Results"
column is a tabroom.com URL carrying `tourn_id=NNNNN` - no name matching
needed, unlike the team-level tabs `verify_npdl_points.py` reads).

Compares, per tournament: Open Field, N/JV Field, AFS, Open Elim Field,
Prelim #, the XXI.2.E prelim adjustment, and the XXI.2.D break-percentage
penalty (the sheet stores the penalty already subtracted, i.e. negated,
which this script accounts for). This is the foundation the team-level
numbers are built on: if a tournament's field size or elim classification is
wrong, every team's score at it is wrong too, so this should read close to
100% before team-level agreement is worth chasing.

Run from the repo root:
    PYTHONPATH=. ./.venv/bin/python tools/verify_npdl_tournaments.py [season]
"""
from __future__ import annotations

import re
import sys

sys.path.insert(0, ".")

from npdl_elo import db, npdl_points as pts, npdl_points_db as db2, rankings  # noqa: E402

TOURNAMENT_TAB_GID = "751701561"
TID_RE = re.compile(r"tourn_id=(\d+)")

COLUMNS = ("open_field", "njv_field", "afs", "open_elim_field", "prelim_n",
           "prelim_adj", "break_pct_penalty")


def sheet_tournament_rows(season: int) -> dict[int, dict]:
    rows = rankings._tab(season, TOURNAMENT_TAB_GID, verify=False)
    if not rows:
        return {}
    header = rows[0]
    out: dict[int, dict] = {}
    for r in rows[1:]:
        d = dict(zip(header, r))
        m = TID_RE.search(d.get("Results") or "")
        if not m:
            continue

        def num(key):
            v = (d.get(key) or "").strip()
            try:
                return float(v) if v else None
            except ValueError:
                return None

        out[int(m.group(1))] = {
            "name": d.get("Tournament"), "open_field": num("Open Field"),
            "njv_field": num("N/JV Field") or 0.0, "afs": num("AFS"),
            "open_elim_field": num("Open Elim Field"), "prelim_n": num("Prelim #"),
            "prelim_adj": num("Prelim Adjustment"), "break_pct_penalty": num("Break % Penalty"),
            "toc_qual": d.get("TOC Qual"), "note": d.get("Note"),
        }
    return out


def our_tournament_facts(conn, tourn_id: int):
    """Facts for the biggest open division at this tourn_id (multi-division
    tournaments, XXI.6.C, are flagged rather than silently picking one)."""
    events = [r["event_id"] for r in conn.execute(
        "SELECT event_id FROM events WHERE tourn_id=? AND division='open'", (tourn_id,))]
    if not events:
        return None
    name = conn.execute(
        "SELECT name FROM tournaments WHERE tourn_id=?", (tourn_id,)).fetchone()[0]
    facts = [db2.build_event_facts(conn, tourn_id, eid, name, None, None) for eid in events]
    facts.sort(key=lambda f: -f.open_field_raw)
    return facts[0], len(events)


def compare(season: int) -> list[tuple]:
    conn = db.connect()
    sheet = sheet_tournament_rows(season)
    agree = {c: 0 for c in COLUMNS}
    total = {c: 0 for c in COLUMNS}
    mismatches = []
    matched, multi_div, missing = 0, 0, 0
    for tid, s in sheet.items():
        result = our_tournament_facts(conn, tid)
        if result is None:
            missing += 1
            continue
        fact, n_open = result
        multi_div += n_open > 1
        matched += 1
        pct = (fact.first_elim_size / fact.open_field_size * 100) if fact.open_field_size else 0.0
        ours = {
            "open_field": fact.open_field_size, "njv_field": fact.novice_field_size,
            "afs": fact.open_field_size + fact.novice_field_size,
            "open_elim_field": fact.first_elim_size, "prelim_n": fact.num_prelims,
            "prelim_adj": pts.prelim_adjustment(fact.num_prelims),
            # The sheet stores the break-percentage penalty SIGNED (already
            # subtracted); the engine's own value is the positive table entry.
            "break_pct_penalty": -pts.break_percentage_penalty(pct),
        }
        row_mismatches = []
        for c in COLUMNS:
            want = s.get(c)
            if want is None:
                continue
            total[c] += 1
            got = ours.get(c)
            if got is not None and abs(got - want) < 0.5:
                agree[c] += 1
            else:
                row_mismatches.append((c, want, got))
        if row_mismatches:
            mismatches.append((tid, s["name"], row_mismatches, s.get("note")))
    print(f"season {season}: {len(sheet)} sheet tournaments, {matched} joined by tourn_id "
          f"({missing} not in our DB), {multi_div} with multiple open divisions")
    for c in COLUMNS:
        if total[c]:
            print(f"  {c:18} {agree[c]:4}/{total[c]:<4} ({agree[c]/total[c]:.1%})")
    print(f"  {len(mismatches)} tournaments with at least one mismatched column")
    return mismatches


if __name__ == "__main__":
    season_arg = int(sys.argv[1]) if len(sys.argv) > 1 else 2025
    for tid, name, row_mismatches, note in compare(season_arg):
        print(f"\n  tourn_id={tid} {name!r} note={note!r}")
        for c, want, got in row_mismatches:
            print(f"    {c:18} sheet={want} ours={got}")
