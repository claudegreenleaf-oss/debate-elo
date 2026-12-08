#!/usr/bin/env python3
"""Level 2 of the reconciliation ladder: the NPDL's per-team-per-tournament
tab, `rank_<season>_0_1.csv` - one row per team per tournament, carrying the
league's own `result`, `AFS`, `base_points`, `walkover_adjustment`,
`prelim/break percentage adj`, `manual_adj` and `calc_points`.

Level 1 (`verify_npdl_tournaments.py`) checks the facts a whole tournament
shares; this checks what each team scored at it. The join is:

  tourn_id  - from the TOURNAMENT tab, whose "Results" column is a tabroom.com
              URL carrying tourn_id, mapped to this tab's `tournament` name.
              Name matching only ever happens between the NPDL's own two tabs,
              never between the NPDL and Tabroom.
  team      - canonical school (`rankings.canonicalise`, a hybrid "A/B"
              splitting into both components) plus both surnames in either
              order, which is XXI.7's own notion of team identity; then, for
              what is left, the surname pair alone where it is unique at that
              tournament on both sides.

The second step is not a convenience. `entries.school` is empty or a coaching
service's name ("ivy", "alannahdebates", "liangyiyouthl") often enough that
requiring a school match drops 388 of 1571 rows on the 2025 tab whose surname
pair matches exactly one team of ours at exactly that tournament.

The sheet also disambiguates two debaters who share a surname by prefixing an
initial ("a. chung", "b. yusuf" and "o. yusuf" on the same team), which our
side has no equivalent of, so a leading initial is stripped before comparing.

Everything unmatched is reported with its cause rather than dropped, since
the match rate is the ceiling on every agreement number below it.

Run from the repo root:
    PYTHONPATH=. ./.venv/bin/python tools/verify_npdl_rows.py [season ...]
"""
from __future__ import annotations

import re
import sys
from collections import Counter, defaultdict

sys.path.insert(0, ".")

from npdl_elo import db, rankings  # noqa: E402
from npdl_elo import npdl_points as pts  # noqa: E402
from npdl_elo import npdl_points_db as db2  # noqa: E402

TEAM_TOURNAMENT_GID = "0"
TOURNAMENT_TAB_GID = "751701561"
TID_RE = re.compile(r"tourn_id=(\d+)")

SEASONS = list(range(2019, 2026))

# Sheet column -> the name this script reports it under. `AFS` is checked here
# as well as at level 1 because the team tab carries its own copy, and a team
# scored against the wrong AFS is wrong even when the tournament tab agrees.
NUMERIC_COLUMNS = (
    ("AFS", "afs"),
    ("base_points", "base_points"),
    ("walkover_adjustment", "walkover_adjustment"),
    ("prelim/break percentage adj", "adjustment"),
    ("calc_points", "calc_points"),
)


# "a. chung" is the sheet's way of telling two Chungs apart; we have no such
# marker, so it is dropped before the surname pair is compared.
LEADING_INITIAL = re.compile(r"^[a-z]\.\s*")


def _surname(text: str) -> str:
    return LEADING_INITIAL.sub("", (text or "").strip().lower())


def _num(text: str) -> float | None:
    text = (text or "").strip()
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


# =============================================================================
# The NPDL's side.
# =============================================================================

def tournament_ids_by_name(season: int) -> dict[str, int]:
    """Tournament name -> tourn_id, from the NPDL's own tournament tab.

    A name the tab uses twice (two open divisions at one Tabroom tournament,
    XXI.6.C) is dropped rather than resolved arbitrarily, and reported by the
    caller as an unjoinable name.
    """
    rows = rankings._tab(season, TOURNAMENT_TAB_GID, verify=False)
    if not rows:
        return {}
    header = rows[0]
    seen: Counter[str] = Counter()
    out: dict[str, int] = {}
    for raw in rows[1:]:
        d = dict(zip(header, raw))
        name = (d.get("Tournament") or "").strip()
        m = TID_RE.search(d.get("Results") or "")
        if not name or not m:
            continue
        seen[name] += 1
        out[name] = int(m.group(1))
    return {n: t for n, t in out.items() if seen[n] == 1}


def sheet_rows(season: int) -> list[dict]:
    rows = rankings._tab(season, TEAM_TOURNAMENT_GID, verify=False)
    if not rows:
        return []
    header = [c.strip() for c in rows[0]]
    idx = {name: i for i, name in enumerate(header)}
    if "partner 1" not in idx or "tournament" not in idx:
        return []

    def col(raw, name):
        i = idx.get(name)
        return raw[i].strip() if i is not None and i < len(raw) else ""

    out = []
    for raw in rows[1:]:
        schools = [s for s in (col(raw, "school 1"), col(raw, "school 2 (if hybrid)")) if s]
        if not col(raw, "partner 1") or not col(raw, "partner 2"):
            continue
        out.append({
            "schools": schools,
            "surnames": tuple(sorted((_surname(col(raw, "partner 1")),
                                      _surname(col(raw, "partner 2"))))),
            "tournament": col(raw, "tournament"),
            "result": col(raw, "result_clean") or col(raw, "result"),
            "manual_adj": _num(col(raw, "manual_adj")) or 0.0,
            "hybrid": col(raw, "hybrid") == "TRUE",
            **{key: _num(col(raw, sheet_col)) for sheet_col, key in NUMERIC_COLUMNS},
        })
    return out


# =============================================================================
# Our side: score every open event of the season and keep the components.
# =============================================================================

def our_rows(conn, season: int) -> list[dict]:
    school_index = rankings.school_lookup()
    out = []
    for tourn_id, event_id, name, s, start in db2.open_event_ids(conn):
        if s != season:
            continue
        fact = db2.build_event_facts(conn, tourn_id, event_id, name, s, start)
        scored, _unscored = db2.score_event(fact)
        for row in scored:
            entry = fact.entries[row["entry_id"]]
            if entry["surnames"] is None:
                continue
            out.append({
                "tourn_id": tourn_id, "event_id": event_id, "tournament": name,
                "schools": db2._canonical_school_key(row["school"], school_index).split("/"),
                "surnames": entry["surnames"],
                "rule": row["rule"],
                "result": row.get("result", ""),
                "afs": float(fact.open_field_size + fact.novice_field_size),
                "base_points": row.get("base_points"),
                "walkover_adjustment": row.get("walkover_adjustment"),
                "adjustment": row.get("adjustment"),
                "manual_adj": row.get("manual_adj", 0.0),
                "calc_points": float(row["points"]),
            })
    return out


def canonical_schools(schools: list[str], school_index: dict) -> frozenset[str]:
    ids = set()
    for part in schools:
        part = (part or "").strip()
        if not part:
            continue
        rec = rankings.canonicalise(part, school_index)
        ids.add(rec["name"] if rec else rankings._school_key(part))
    return frozenset(i for i in ids if i)


# =============================================================================
# The join.
# =============================================================================

def join(sheet: list[dict], ours: list[dict], name_to_tid: dict[str, int]) -> dict:
    school_index = rankings.school_lookup()
    by_school: dict[tuple, list[dict]] = defaultdict(list)
    by_surnames: dict[tuple, list[dict]] = defaultdict(list)
    tids_we_have: set[int] = set()
    for r in ours:
        tids_we_have.add(r["tourn_id"])
        by_surnames[(r["tourn_id"], r["surnames"])].append(r)
        for school in canonical_schools(r["schools"], school_index):
            by_school[(r["tourn_id"], school, r["surnames"])].append(r)

    matched: list[tuple[dict, dict]] = []
    used: set[int] = set()
    left: list[tuple[dict, int]] = []
    unmatched: list[tuple[dict, str]] = []
    steps: list[tuple[str, int]] = []

    # Step 1: school and surnames both agree.
    for s in sheet:
        tid = name_to_tid.get(s["tournament"])
        if tid is None:
            unmatched.append((s, "tournament name not on the NPDL's own tournament tab"))
            continue
        pick = None
        for school in sorted(canonical_schools(s["schools"], school_index)):
            for cand in by_school.get((tid, school, s["surnames"]), []):
                if id(cand) not in used:
                    pick = cand
                    break
            if pick is not None:
                break
        if pick is None:
            left.append((s, tid))
        else:
            used.add(id(pick))
            matched.append((s, pick))
    steps.append(("canonical school + surnames", len(matched)))

    # Step 2: the surname pair alone, where it picks out exactly one team of
    # ours at that tournament and exactly one row of the sheet's.
    sheet_pair_counts = Counter((tid, s["surnames"]) for s, tid in left)
    for s, tid in left:
        candidates = [c for c in by_surnames.get((tid, s["surnames"]), [])
                      if id(c) not in used]
        if len(candidates) == 1 and sheet_pair_counts[(tid, s["surnames"])] == 1:
            used.add(id(candidates[0]))
            matched.append((s, candidates[0]))
        elif candidates:
            unmatched.append((s, "surname pair is ambiguous at this tournament"))
        elif tid not in tids_we_have:
            unmatched.append((s, "we scored no team at all at this tournament"))
        else:
            unmatched.append((s, "no team of ours has these surnames at this tournament"))
    steps.append(("+ unique surname pair", len(matched)))
    return {"matched": matched, "unmatched": unmatched, "steps": steps}


def compare(season: int, conn, show: int = 12) -> dict:
    sheet = sheet_rows(season)
    if not sheet:
        print(f"season {season}: no per-team tournament tab")
        return {}
    name_to_tid = tournament_ids_by_name(season)
    ours = our_rows(conn, season)
    result = join(sheet, ours, name_to_tid)
    matched, unmatched = result["matched"], result["unmatched"]

    print(f"season {season}: {len(sheet)} sheet rows, {len(ours)} of ours, "
          f"{len(matched)} joined ({len(matched)/len(sheet):.1%})")
    for label, n in result["steps"]:
        print(f"  joined after {label}: {n}/{len(sheet)} ({n/len(sheet):.1%})")
    for reason, n in Counter(r for _s, r in unmatched).most_common():
        print(f"  unjoined: {n:4}  {reason}")

    agree: Counter[str] = Counter()
    total: Counter[str] = Counter()
    examples: dict[str, list] = defaultdict(list)
    for s, o in matched:
        if s["result"] and o["result"]:
            total["result"] += 1
            if s["result"] == o["result"]:
                agree["result"] += 1
            elif len(examples["result"]) < show:
                examples["result"].append((s, o))
        for _sheet_col, key in NUMERIC_COLUMNS:
            want, got = s[key], o.get(key)
            if want is None or got is None:
                continue
            total[key] += 1
            if abs(want - got) < 0.05:
                agree[key] += 1
            elif len(examples[key]) < show:
                examples[key].append((s, o))
    print("  per-column agreement among joined rows:")
    for key in ("result",) + tuple(k for _c, k in NUMERIC_COLUMNS):
        if total[key]:
            print(f"    {key:20} {agree[key]:5}/{total[key]:<5} ({agree[key]/total[key]:.1%})")
    manual = [s for s, _o in matched if s["manual_adj"]]
    if manual:
        print(f"  {len(manual)} joined rows carry a manual_adj on the sheet")
    return {"matched": matched, "unmatched": unmatched,
            "agree": agree, "total": total, "examples": examples}


def main():
    seasons = [int(s) for s in sys.argv[1:]] or SEASONS
    conn = db.connect()
    for season in seasons:
        print()
        out = compare(season, conn)
        for key, rows in sorted(out.get("examples", {}).items()):
            if not rows:
                continue
            print(f"\n  {key} mismatches:")
            for s, o in rows:
                print(f"    {o['tournament'][:26]:26} {'/'.join(s['schools'])[:20]:20} "
                      f"{'+'.join(s['surnames'])[:24]:24} sheet={s[key]} ours={o.get(key)}"
                      f"  (result sheet={s['result']!r} ours={o['result']!r},"
                      f" rule={o['rule']})")


if __name__ == "__main__":
    main()
