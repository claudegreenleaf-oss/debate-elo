"""Leaderboards from the simplified Elo, with nothing else in the pipeline.

No batch model, no posterior, no conformal bound, no discount, no drift band. A
debater's place on the all-time list is their peak rating and nothing else, and
their place on a season list is their peak within that season.

That is the point: the elaborate version's lists were rejected on inspection, and
most of the strangeness in them came from the batch RANK model re-weighting old
rounds once opponents' later strength was known - which is defensible statistically
and reads as arbitrary. This ranks on the number people already understand.

The peak used is the CORRECTED one (``peak_window = 8``). The old peak was the
running maximum of the instantaneous rating, which never comes back down and
therefore kept every high draw of noise permanently - about 80 points too high for
everybody, flat across experience levels. Ranking an all-time list on that would
have been ranking partly on who got luckiest.

Run: python3 tools/simple_lists.py --top 50
     python3 tools/simple_lists.py --top 50 --season 2025
     python3 tools/simple_lists.py --top 50 --by elo
"""
from __future__ import annotations

import argparse
import json

from _paths import DATA, REPORTS, connect

from npdl_elo.ratings import EloParams, load_matches, run_elo


def load_simple() -> EloParams:
    path = DATA / "elo_params_simple.json"
    if not path.exists():
        raise SystemExit("run tools/simple_elo.py first to fit the simple engine")
    return EloParams(**json.load(open(path)))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=50)
    ap.add_argument("--season", type=int, default=None)
    ap.add_argument("--by", choices=("peak", "elo"), default="peak",
                    help="peak = best ever; elo = current form")
    ap.add_argument("--min-rounds", type=int, default=0)
    args = ap.parse_args()

    conn = connect()
    matches = load_matches(conn)
    p = load_simple()

    meta = {r["person_id"]: (r["name"], r["school"]) for r in
            conn.execute("SELECT person_id, name, school FROM debater_ratings")}

    # No context: no speaks, no leagues, no school priors. Same as the fit.
    state, _ = run_elo(matches, p, **{})

    if args.season is None:
        rows = []
        for pid in state.rating:
            n = state.games.get(pid, 0)
            if n < args.min_rounds:
                continue
            rows.append({
                "person_id": pid, "rounds": n,
                "peak": state.peak.get(pid, 1500.0),
                "elo": state.display(pid),
                "wins": state.wins.get(pid, 0.0),
            })
        title = f"ALL-TIME TOP {args.top} - simplified Elo, by {args.by}"
    else:
        srounds: dict[int, int] = {}
        for m in matches:
            if m.season == args.season:
                for pid in m.gov + m.opp:
                    srounds[pid] = srounds.get(pid, 0) + 1
        rows = []
        for pid, n in srounds.items():
            if n < args.min_rounds:
                continue
            rows.append({
                "person_id": pid, "rounds": n,
                "peak": state.season_peak.get((args.season, pid), 1500.0),
                "elo": state.end_of_season.get(args.season, {}).get(
                    pid, state.display(pid)),
                "wins": state.season_wins.get((args.season, pid), 0.0),
            })
        title = (f"SEASON {args.season}-{str(args.season+1)[-2:]} TOP {args.top} - "
                 f"simplified Elo, by {args.by}  ({len(rows):,} competed)")

    rows.sort(key=lambda r: -r[args.by])
    print(title)
    print(f"  {p.k_init:g}/{p.k_final:g} K over tau {p.k_tau:g}, side "
          f"{p.side_adv:+g}, season carry {p.season_carry:g} - "
          f"no speaks, no partner terms, no batch model\n")
    print(f"  {'#':>3}  {'name':<32}{'school':<24}{'peak':>7}{'elo':>7}"
          f"{'rnds':>6}{'win%':>7}")
    print("  " + "-" * 88)
    for i, r in enumerate(rows[:args.top], 1):
        nm, sch = meta.get(r["person_id"], (f"#{r['person_id']}", ""))
        nm = nm.split(" (")[0]
        wp = 100 * r["wins"] / r["rounds"] if r["rounds"] else 0.0
        print(f"  {i:>3}  {nm[:31]:<32}{(sch or '')[:23]:<24}{r['peak']:>7.0f}"
              f"{r['elo']:>7.0f}{r['rounds']:>6}{wp:>6.1f}%")

    thin = [r for r in rows[:args.top] if r["rounds"] < 12]
    print(f"\n  sub-12-round records in the top {args.top}: {len(thin)}"
          + (f"  ({', '.join(meta.get(r['person_id'], ('?',''))[0].split(' (')[0] for r in thin)})"
             if thin else ""))

    REPORTS.mkdir(exist_ok=True)
    tag = (f"season{args.season}" if args.season else "alltime") + f"_simple_{args.by}"
    dest = REPORTS / f"leaderboard_{tag}.json"
    json.dump({"title": title, "params": {k: getattr(p, k) for k in
               ("k_init", "k_final", "k_tau", "side_adv", "season_carry")},
               "rows": [{**r, "name": meta.get(r["person_id"], ("", ""))[0],
                         "school": meta.get(r["person_id"], ("", ""))[1]}
                        for r in rows[:args.top]]}, open(dest, "w"), indent=1)
    print(f"wrote {dest}")


if __name__ == "__main__":
    main()
