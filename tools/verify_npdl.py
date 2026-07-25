"""Cross-check our records against the NPDL rankings workbook's Profiles tab.

The Profiles tab is the league's own record of how every team did at every
tournament it counted - school, both surnames, the tournament, and a prelim
record like "3-2". That makes it external ground truth, which is the only kind
worth having: every other check in tools/verify.py asks whether our data is
self-consistent, and self-consistency is exactly what a systematic error keeps.

    PYTHONPATH=. python3 tools/verify_npdl.py [season ...]
"""
from __future__ import annotations

import collections
import re
import sqlite3
import sys

from npdl_elo import rankings

PROFILES_TAB = "887118024"
SEASONS = (2023, 2024, 2025)          # the tab only exists from 2023-24
RECORD_RE = re.compile(r"^\s*(\d+)\s*[-–]\s*(\d+)\s*$")


def norm(s: str) -> str:
    """Fold for comparison. Digits are KEPT: an early version dropped them, so
    "CFL 1", "CFL 2" and "CFL 3" all folded to "cfl", every one matched every
    other, and the resulting 64% agreement was my bug, not the data's."""
    s = (s or "").lower().strip()
    s = s.replace("\u2019", "'").replace("-", " ")
    return re.sub(r"[^a-z0-9' ]", "", s).strip()


def surname(full: str) -> str:
    """Last word of a display name, minus the trailing "(School)" if present."""
    base = norm(str(full).split(" (")[0])
    parts = base.split()
    return parts[-1] if parts else ""


def load_profiles(season: int) -> list[dict]:
    rows = rankings._tab(season, PROFILES_TAB, headers=0, verify=False)
    out = []
    for r in rows[1:]:
        v = list(r.values()) if isinstance(r, dict) else list(r)
        if len(v) < 6:
            continue
        team, school, d1, d2, tourn, record = (str(x or "").strip() for x in v[:6])
        m = RECORD_RE.match(record)
        if not m:
            continue                       # "qual", blank, or a note
        out.append({"school": school, "a": norm(d1), "b": norm(d2),
                    "tourn": tourn, "w": int(m.group(1)), "l": int(m.group(2))})
    return out


def db_index(conn, season: int):
    """Entries in `season`, keyed by (tourn_id, the two surnames) - so a team is
    only ever compared against the tournament the sheet actually names."""
    idx = {}
    q = """
      SELECT e.entry_id, e.tourn_id, e.school,
             group_concat(d.display_name, '|') AS people
      FROM entries e
      JOIN tournaments t ON t.tourn_id = e.tourn_id AND t.season = ?
      JOIN entry_debaters ed ON ed.entry_id = e.entry_id
      JOIN debaters d ON d.person_id = ed.person_id
      GROUP BY e.entry_id"""
    for r in conn.execute(q, (season,)):
        names = sorted(surname(p) for p in (r["people"] or "").split("|") if p)
        if len(names) != 2:
            continue
        idx.setdefault((r["tourn_id"], tuple(names)), []).append(dict(r))
    return idx


def records(conn, entry_id: int) -> dict[str, tuple[float, float]]:
    """Prelim-only and all-rounds records. Which one the sheet lists varies by
    tournament - a TOC row reading 6-8 is plainly counting elims - so both are
    computed and the closer one is credited, with the split reported."""
    out = {"prelim": [0.0, 0.0], "all": [0.0, 0.0]}
    q = """SELECT m.gov_entry, m.gov_score, COALESCE(r.is_elim, 0) elim FROM matches m
           LEFT JOIN rounds r ON r.round_id = m.round_id
           WHERE ? IN (m.gov_entry, m.opp_entry)"""
    for gov, score, elim in conn.execute(q, (entry_id,)):
        s = score if gov == entry_id else 1 - score
        out["all"][0] += s
        out["all"][1] += 1 - s
        if not elim:
            out["prelim"][0] += s
            out["prelim"][1] += 1 - s
    return {k: tuple(v) for k, v in out.items()}


def main(argv: list[str]) -> int:
    seasons = [int(a) for a in argv[1:]] or list(SEASONS)
    conn = sqlite3.connect("data/npdl.sqlite")
    conn.row_factory = sqlite3.Row

    grand = collections.Counter()
    for season in seasons:
        profiles = load_profiles(season)
        idx = db_index(conn, season)
        # The workbook links each tournament to its Tabroom id, so the sheet's
        # own short names resolve exactly rather than by guesswork.
        name_to_id = {}
        for row in rankings.tournament_rows(season):
            tid = str(row.get("tourn_id") or "").strip()
            nm = norm(str(row.get("name") or ""))
            if tid.isdigit() and nm:
                name_to_id[nm] = int(tid)
        in_db = {r[0] for r in conn.execute(
            "SELECT tourn_id FROM tournaments WHERE season = ?", (season,))}

        stat = collections.Counter()
        mismatches = []
        for p in profiles:
            stat["rows"] += 1
            tid = name_to_id.get(norm(p["tourn"]))
            if tid is None:
                stat["tournament not in the workbook list"] += 1
                continue
            if tid not in in_db:
                stat["tournament we never ingested"] += 1
                continue
            cands = idx.get((tid, tuple(sorted((p["a"].split()[-1] if p["a"] else "",
                                                p["b"].split()[-1] if p["b"] else "")))))
            if not cands:
                stat["team not found at that tournament"] += 1
                continue
            best = None
            for c in cands:
                rec = records(conn, c["entry_id"])
                for kind, (w, l) in rec.items():
                    if abs(w - p["w"]) < 0.5 and abs(l - p["l"]) < 0.5:
                        best = (kind, w, l)
                        break
                if best:
                    break
            stat["compared"] += 1
            if best:
                stat["record agrees"] += 1
                stat[f"  matched on {best[0]} rounds"] += 1
            else:
                stat["record differs"] += 1
                r0 = records(conn, cands[0]["entry_id"])
                mismatches.append((p, r0))

        print(f"\n{season}-{str(season + 1)[2:]}  {stat['rows']} profile rows with a record")
        for k in ("tournament not in the workbook list", "tournament we never ingested",
                  "team not found at that tournament", "compared"):
            if stat[k]:
                print(f"   {k:38} {stat[k]}")
        if stat["compared"]:
            pct = 100 * stat["record agrees"] / stat["compared"]
            print(f"   {'RECORD AGREES':38} {stat['record agrees']} ({pct:.1f}%)")
            print(f"   {'record differs':38} {stat['record differs']}")
            for k in list(stat):
                if k.startswith("  matched on"):
                    print(f"   {k:38} {stat[k]}")
        for p, r0 in mismatches[:8]:
            print(f"      {p['school'][:16]:17} {p['a']}/{p['b']:12} {p['tourn'][:22]:24}"
                  f" sheet {p['w']}-{p['l']}   ours {r0['prelim'][0]:g}-{r0['prelim'][1]:g}"
                  f" prelim, {r0['all'][0]:g}-{r0['all'][1]:g} all")
        for k, v in stat.items():
            grand[k] += v

    c, a = grand["compared"], grand["record agrees"]
    print(f"\nTOTAL  compared {c}, agree {a} ({100 * a / max(c, 1):.1f}%)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
