"""Does our ordering agree with the league's own?

Every other check in this repo asks whether the ratings are self-consistent or
whether they predict results. Neither notices a systematic error that the whole
pipeline shares - the season-carry inflation sat at the top of the all-time
table for months while accuracy looked fine, because nobody who had graduated
was being predicted any more.

The NPDL rankings workbook is external. It is not a rating system and it is not
trying to be one - it is points earned at counted tournaments, so it rewards
turning up and doing well, and it will disagree with a skill rating for honest
reasons. That makes it a sanity check rather than a target: a strong rank
correlation and the league's top teams appearing near our top is what we want,
and identical orderings would actually be suspicious.

    .venv/bin/python tools/cs_npdl.py 2023 2024
"""
from __future__ import annotations

import collections
import json
import re
import sys

import numpy as np

import coldstart as cs
from npdl_elo import rankings
from npdl_elo.ratings import EloParams, load_speaks, run_elo


def norm(s: str) -> str:
    """Surnames only, casefolded, punctuation and initials stripped."""
    s = re.sub(r"\([^)]*\)", " ", str(s or ""))
    s = re.sub(r"\b[A-Z]\.\s*", " ", s)
    return re.sub(r"[^a-z ]", "", s.lower()).strip()


def surname(full: str) -> str:
    parts = norm(full).split()
    return parts[-1] if parts else ""


def spearman(a, b):
    ra, rb = np.argsort(np.argsort(a)), np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def main(argv):
    seasons = [int(x) for x in argv] or [2023, 2024]
    ctx = cs.Ctx()
    z = load_speaks(ctx.conn)
    P = EloParams(**json.load(open(f"{cs.DATA}/elo_params.json")))
    st, _ = run_elo(ctx.matches, P, schools=ctx.schools, leagues=ctx.leagues, speaks=z)

    people = {}
    for r in ctx.conn.execute(
            "SELECT person_id, display_name, school FROM debaters"):
        people[r["person_id"]] = (r["display_name"] or "", r["school"] or "")

    for season in seasons:
        try:
            npdl = rankings.teams(season)
        except Exception as e:
            print(f"\n{season}: could not read the workbook ({e})")
            continue
        pts = [(t, float(str(t["points"]).replace(",", "")))
               for t in npdl if str(t.get("points") or "").strip()
               and re.match(r"^[\d.,]+$", str(t["points"]).strip())]
        if not pts:
            print(f"\n{season}: workbook has no points column to compare against")
            continue

        # Who competed that season, indexed by surname.
        by_surname = collections.defaultdict(list)
        for (s, pid), n in st.season_games.items():
            if s == season and n >= 4:
                by_surname[surname(people.get(pid, ("", ""))[0])].append(pid)

        end = st.end_of_season.get(season, {})
        rows = []
        for t, p in pts:
            ids = []
            for key in ("partner_1", "partner_2"):
                cand = by_surname.get(surname(t[key]), [])
                if len(cand) == 1:
                    ids.append(cand[0])
                elif len(cand) > 1:
                    # Disambiguate on school when the surname is not unique.
                    sc = norm(t["school"])
                    same = [q for q in cand if sc and norm(people[q][1]) == sc]
                    if len(same) == 1:
                        ids.append(same[0])
            vals = [end[q] for q in ids if q in end]
            if len(vals) == 2:
                rows.append((t, p, float(np.mean(vals)), ids))

        if len(rows) < 12:
            print(f"\n{season}: only {len(rows)} teams matched - too few to judge")
            continue
        ours = np.array([r[2] for r in rows])
        theirs = np.array([r[1] for r in rows])
        rho = spearman(theirs, ours)
        print(f"\n{season}: {len(rows)} of {len(pts)} ranked teams matched to both "
              f"debaters\n  Spearman(NPDL points, our rating) = {rho:+.3f}")

        order_ours = {id(r): i for i, r in enumerate(sorted(rows, key=lambda r: -r[2]))}
        top = sorted(rows, key=lambda r: -r[1])[:12]
        print(f"\n  {'NPDL #':>7} {'team':<34}{'points':>9}{'our rating':>12}{'our #':>7}")
        for i, r in enumerate(top, 1):
            t, p, v, ids = r
            nm = f"{surname(t['partner_1']).title()} / {surname(t['partner_2']).title()}"
            print(f"  {i:>7} {(nm + ' (' + t['school'][:10] + ')')[:33]:<34}"
                  f"{p:>9.0f}{v:>12.0f}{order_ours[id(r)] + 1:>7}")
        inter = len({id(r) for r in top} &
                    {id(r) for r in sorted(rows, key=lambda r: -r[2])[:12]})
        print(f"\n  overlap between the two top twelves: {inter}/12")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
