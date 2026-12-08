#!/usr/bin/env python3
"""Verify npdl_season_points against the NPDL's own published team-season tab.

Reads `rank_<season>_510724239_1.csv` directly by HEADER NAME (Rank, School,
Region, Debater 1, Debater 2, Points, 1st..5th, Team Name, ...) rather than
through `rankings.teams()`: that function's MATRIX_TAB path assumes the
2020-22 workbook's fixed column POSITIONS (school@1, partner_1@2, partner_2@3,
points@4, region@6), and the 2023-26 team-season tab reuses the same gid with
a DIFFERENT column order (region@2, debater_1@3, debater_2@4, points@5) - so
`teams()` silently reads Region into partner_1, Debater 2 into "points", and
then this script's own `float(points)` guard drops every one of those rows as
unparseable. Reading by header name here sidesteps that rather than touching
rankings.py, which is outside this package's file ownership.

Matching, in order (each step's match rate is reported):

1. canonical school (rankings.canonicalise, publish.py's own school index,
   splitting a hybrid "A/B" into both components) + both surnames, in either
   order.
2. surnames-only (both, either order), but ONLY when that exact surname pair
   is unique within the season on BOTH sides - this is what rescues a hybrid
   team recorded under just one of its two schools, or a debater our
   `entries.school` field never resolved at all, without letting two
   different "Deutch & Agarwal"-shaped collisions merge into each other.

Run from the repo root: PYTHONPATH=. ./.venv/bin/python tools/verify_npdl_points.py [season ...]
"""
from __future__ import annotations

import json
import sys
from collections import Counter, defaultdict

sys.path.insert(0, ".")

from npdl_elo import db, rankings  # noqa: E402
from npdl_elo.rankings import _school_key  # noqa: E402

SEASONS = list(range(2019, 2026))
TEAM_SEASON_GID = "510724239"


# =============================================================================
# Canonical school matching (step 1).
# =============================================================================

_school_index_cache: dict | None = None


def _school_index() -> dict:
    global _school_index_cache
    if _school_index_cache is None:
        _school_index_cache = rankings.school_lookup()
    return _school_index_cache


def canonical_school_ids(school: str | None) -> frozenset[str]:
    """A hybrid team's school is "A/B" on both sides (XXI.7.C / entries.school,
    see ingest._school_from); each component canonicalises separately, via
    the same `rankings.canonicalise` publish.py uses to collapse school
    spelling variants. A component the directory does not recognise (e.g.
    "Independent") falls back to its own normalised token string, so it can
    still match an identical spelling on the other side."""
    index = _school_index()
    ids = set()
    for part in (school or "").split("/"):
        part = part.strip()
        if not part:
            continue
        rec = rankings.canonicalise(part, index)
        ids.add(rec["name"] if rec else _school_key(part))
    return frozenset(i for i in ids if i)


def _surnames(p1: str, p2: str) -> tuple[str, str]:
    def last(name: str) -> str:
        return (name or "").split()[-1].lower() if name else ""
    return tuple(sorted((last(p1), last(p2))))


# =============================================================================
# Level 3 ground truth: the team-season tab, read by header name.
# =============================================================================

def season_tab_teams(season: int) -> list[dict]:
    rows = rankings._tab(season, TEAM_SEASON_GID, verify=False)
    if not rows:
        return []
    header = [c.strip().lower() for c in rows[0]]
    idx = {name: i for i, name in enumerate(header)}
    need = ("school", "debater 1", "debater 2", "points")
    if not all(n in idx for n in need):
        return []
    region_i = idx.get("region")
    out = []
    for raw in rows[1:]:
        if len(raw) <= idx["points"]:
            continue

        def col(name):
            i = idx.get(name)
            return raw[i].strip() if i is not None and i < len(raw) else ""

        try:
            points = float(col("points"))
        except ValueError:
            continue
        out.append({
            "school": col("school"), "region": raw[region_i] if region_i is not None else "",
            "partner_1": col("debater 1"), "partner_2": col("debater 2"),
            "points": points, "team_name": col("team name"),
        })
    return out


# =============================================================================
# Our side.
# =============================================================================

def our_teams(conn, season: int) -> list[dict]:
    names = {r["person_id"]: (r["last_name"] or r["display_name"] or "")
             for r in conn.execute("SELECT person_id, last_name, display_name FROM debaters")}
    out = []
    for r in conn.execute(
        "SELECT person_a, person_b, school, total, rank, breakdown"
        " FROM npdl_season_points WHERE season=?", (season,)
    ):
        p1, p2 = names.get(r["person_a"], ""), names.get(r["person_b"], "")
        out.append({
            "school": r["school"] or "", "partner_1": p1, "partner_2": p2,
            "points": r["total"], "breakdown": json.loads(r["breakdown"] or "[]"),
        })
    return out


# =============================================================================
# The matching ladder.
# =============================================================================

def build_index(teams: list[dict]) -> dict[tuple, list[dict]]:
    idx: dict[tuple, list[dict]] = defaultdict(list)
    for t in teams:
        schools = canonical_school_ids(t["school"])
        surnames = _surnames(t["partner_1"], t["partner_2"])
        idx[(schools, surnames)].append(t)
    return idx


def match_ladder(sheet: list[dict], ours: list[dict]) -> dict:
    sheet_idx = build_index(sheet)
    our_idx = build_index(ours)

    matched: dict[int, dict] = {}   # id(sheet team) -> our team
    step_counts = []

    # Step 1: canonical school (any overlap) + surnames.
    used_ours: set[int] = set()
    for (schools, surnames), sheet_rows in sheet_idx.items():
        for (o_schools, o_surnames), our_rows in our_idx.items():
            if surnames != o_surnames or not (schools & o_schools):
                continue
            if len(sheet_rows) == 1 and len(our_rows) == 1 and id(our_rows[0]) not in used_ours:
                matched[id(sheet_rows[0])] = our_rows[0]
                used_ours.add(id(our_rows[0]))
    step_counts.append(("canonical school + surnames", len(matched)))

    # Step 2: surname-pair alone, when unique on BOTH sides among what's left.
    sheet_by_surname: dict[tuple, list[dict]] = defaultdict(list)
    for t in sheet:
        if id(t) not in matched:
            sheet_by_surname[_surnames(t["partner_1"], t["partner_2"])].append(t)
    our_by_surname: dict[tuple, list[dict]] = defaultdict(list)
    for t in ours:
        if id(t) not in used_ours:
            our_by_surname[_surnames(t["partner_1"], t["partner_2"])].append(t)
    for surnames, srows in sheet_by_surname.items():
        orows = our_by_surname.get(surnames, [])
        if len(srows) == 1 and len(orows) == 1:
            matched[id(srows[0])] = orows[0]
            used_ours.add(id(orows[0]))
    step_counts.append(("+ unique surname fallback", len(matched)))

    return {"matched": matched, "steps": step_counts}


def diagnose(sheet_row: dict, our_row: dict) -> str:
    diff = our_row["points"] - sheet_row["points"]
    tournaments = ", ".join(f"{b['tournament']}({b['points']})" for b in our_row["breakdown"][:5])
    return (f"we={our_row['points']} sheet={sheet_row['points']} diff={diff:+.1f}; "
            f"our top tournaments: {tournaments or 'none'}")


def verify_season(conn, season: int) -> dict:
    sheet = season_tab_teams(season)
    ours = our_teams(conn, season)
    if not sheet:
        return {"season": season, "sheet_teams": 0}

    ladder = match_ladder(sheet, ours)
    matched = ladder["matched"]

    exact, diffs, disagreements = 0, [], []
    for t in sheet:
        our_row = matched.get(id(t))
        if our_row is not None:
            diff = our_row["points"] - t["points"]
            diffs.append(abs(diff))
            if abs(diff) < 0.05:
                exact += 1
            else:
                disagreements.append((abs(diff), t, our_row))
        else:
            disagreements.append((999, t, None))
    disagreements.sort(key=lambda x: -x[0])

    return {
        "season": season, "sheet_teams": len(sheet), "our_teams": len(ours),
        "matched": len(matched), "match_rate": len(matched) / len(sheet),
        "exact_rate": exact / len(matched) if matched else 0.0,
        "mean_abs_diff": sum(diffs) / len(diffs) if diffs else None,
        "steps": ladder["steps"],
        "top_disagreements": [
            {"school": t["school"], "partners": _surnames(t["partner_1"], t["partner_2"]),
             "diagnosis": "no team of ours matched" if o is None else diagnose(t, o)}
            for _, t, o in disagreements[:40]
        ],
    }


def main():
    seasons = [int(s) for s in sys.argv[1:]] or SEASONS
    conn = db.connect()
    for season in seasons:
        result = verify_season(conn, season)
        print(f"\n=== season {season} ===")
        if result.get("sheet_teams", 0) == 0:
            print("  no team-season tab for this season")
            continue
        print(f"  sheet teams: {result['sheet_teams']}   our teams: {result['our_teams']}")
        for label, n in result["steps"]:
            print(f"  match rate after {label}: {n}/{result['sheet_teams']} ({n/result['sheet_teams']:.1%})")
        print(f"  exact-point agreement among matches: {result['exact_rate']:.1%}"
              + (f"   mean abs diff: {result['mean_abs_diff']:.2f}"
                 if result['mean_abs_diff'] is not None else ""))
        print("  largest disagreements:")
        for d in result["top_disagreements"][:15]:
            print(f"    {d['school']:30} {d['partners']!s:26} {d['diagnosis']}")


if __name__ == "__main__":
    main()
