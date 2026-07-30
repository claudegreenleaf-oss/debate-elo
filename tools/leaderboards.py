"""The headline lists: all-time, and per season.

Ordered by the RANK model's peak posterior, discounted for record length at
lambda=1.645 on the flat shape (see the correction below).

That statistic is a **discount, not a confidence bound**, and the distinction is
load-bearing. The conformal calibration in npdl_elo/conformal.py produces a
genuine 5th-percentile bound and it is shipped as the displayed band. This ordering
uses a scaled multiple of the posterior width, and the multiplier was chosen by
hand because neither available metric can select it alone:

* held-out elite-vs-elite AUC falls monotonically as the discount grows (0.5796 at
  lambda=0 to 0.5239 at lambda=10) - the undiscounted peak is the better point
  estimate of skill, as an unbiased estimate should be;
* split-half reproducibility RISES monotonically over the same range (0.026 to
  0.852) - but so does the correlation with round count (+0.225 to +0.897), so at
  the top of that range the "most reproducible" ranking is really a ranking by
  attendance.

**The shape is FLAT, not Mondrian, and that is a correction.** Mondrian was chosen
first, on the grounds that it kept the correlation with round count near zero. It
does - and it does so for the wrong reason. The conformal quantile grows in
magnitude with record length (-0.821 at 1-4 rounds, -2.705 at 40+), because a long
record's Laplace posterior is the one that is over-confident. So a Mondrian
discount penalises LONG records harder than thin ones: correct for coverage,
exactly backwards for keeping a 4-round record out of a top 50. Measured, the
contamination gets worse as lambda rises - 14 sub-12-round records in the 2025-26
top 50 at lambda=1.0, 23 at lambda=4.0 - while the flat shape removes them (0
all-time and 3 in-season at lambda=1.645).

Treating any correlation with round count as contamination was also an
over-correction. The gaming signature is corr -> +0.9 *with AUC collapsing*; at
flat lambda=1.645 the AUC cost is 0.015 against the ceiling, and a longer record
genuinely being better established is the legitimate part of that correlation.

PAGE-API.md already insists on this labelling for the older column: "never 'lower
bound' and never with a % confidence".

Per-season lists rank the peak WITHIN that season, and bucket by rounds within the
season rather than career rounds, because that is the record the season's posterior
width is built from.

Run: python3 tools/leaderboards.py --top 50
     python3 tools/leaderboards.py --top 50 --season 2025
"""
from __future__ import annotations

import argparse
import json

from _paths import DATA, REPORTS, connect, params

from npdl_elo import conformal, elite, evaluate, rankmodel
from npdl_elo.ratings import BASE_RATING, load_matches, run_elo
from npdl_elo.whr import SCALE, WHRParams

LAMBDA = 1.645
SHAPE = "flat"


def chosen_whr() -> dict:
    for name in ("whr_rank_search2.json", "whr_rank_search.json"):
        path = REPORTS / name
        if not path.exists():
            continue
        res = json.load(open(path))["results"]
        ok = [r for r in res if r.get("converged") and not r.get("diverged_players")]
        if ok:
            ok.sort(key=lambda r: r["holdout_ballot_ll"])
            return ok[0]["params"]
    return dict(w2=3e-4, side_adv=0.0, virtual_games=0.5, prior_var=2.0)


def season_window(matches, season: int) -> tuple[float, float]:
    from npdl_elo.whr import _days
    days = [_days(m.date) for m in matches if m.season == season]
    return (min(days), max(days)) if days else (0.0, 0.0)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=50)
    ap.add_argument("--season", type=int, default=None)
    ap.add_argument("--lam", type=float, default=LAMBDA)
    ap.add_argument("--shape", choices=("flat", "mondrian"), default=SHAPE)
    args = ap.parse_args()

    conn = connect()
    matches = load_matches(conn)
    ctx = evaluate.engine_context(conn)
    p_elo = params()
    cal = conformal.load(DATA / "conformal_peak.json")
    drift = json.load(open(DATA / "era_drift.json")) if (
        DATA / "era_drift.json").exists() else {}
    whr_kw = chosen_whr()

    meta = {r["person_id"]: (r["name"], r["school"], r["rounds"]) for r in
            conn.execute("SELECT person_id, name, school, rounds FROM debater_ratings")}

    rm = rankmodel.fit(matches, WHRParams(**whr_kw, iterations=400, tolerance=1e-5))
    state, _ = run_elo(matches, p_elo, **ctx)
    old = {pid: state.display(pid) for pid in state.rating}
    old_rank = {p: i for i, p in enumerate(sorted(old, key=lambda x: -old[x]), 1)}

    if args.season is None:
        rows = []
        for pid, c in rm.careers.items():
            q = -1.0 if args.shape == "flat" else cal.q_for(c.rounds)
            stat = c.peak + args.lam * q * c.peak_sd
            rows.append({
                "person_id": pid, "stat": stat, "peak": c.peak, "sd": c.peak_sd,
                "when": c.peak_date, "rounds": c.rounds,
                "drift": drift.get(c.peak_date[:4]),
            })
        title = f"ALL-TIME TOP {args.top}"
    else:
        lo, hi = season_window(matches, args.season)
        srounds: dict[int, int] = {}
        for m in matches:
            if m.season == args.season:
                for pid in m.gov + m.opp:
                    srounds[pid] = srounds.get(pid, 0) + 1
        rows = []
        for pid, c in rm.careers.items():
            n = srounds.get(pid, 0)
            if not n:
                continue
            traj = rm.model.r[pid]
            days = rm.model.days[pid]
            sd = rm.model.posterior_sd(pid)
            idx = [i for i, d in enumerate(days) if lo <= d <= hi]
            if not idx:
                continue
            i = max(idx, key=lambda k: traj[k])
            peak = BASE_RATING + SCALE * traj[i]
            q = -1.0 if args.shape == "flat" else cal.q_for(n)
            stat = peak + args.lam * q * sd[i]
            rows.append({"person_id": pid, "stat": stat, "peak": peak,
                         "sd": sd[i], "when": _iso(days[i]), "rounds": n,
                         "drift": drift.get(str(args.season))})
        title = (f"SEASON {args.season}-{str(args.season+1)[-2:]} TOP {args.top}"
                 f"  ({len(rows):,} debaters competed)")

    rows.sort(key=lambda r: -r["stat"])
    print(f"{title}")
    print(f"  ranked by peak posterior discounted for record length "
          f"(lambda={args.lam}, {args.shape}) - a discount, not a confidence bound")
    print(f"  WHR {whr_kw}\n")
    print(f"  {'#':>3}  {'name':<32}{'school':<22}{'rank':>6}{'peak':>7}{'+/-':>5}"
          f"{'era':>5}{'rnds':>6}  peaked")
    print("  " + "-" * 108)
    for i, r in enumerate(rows[:args.top], 1):
        nm, sch, _ = meta.get(r["person_id"], (f"#{r['person_id']}", "", 0))
        nm = nm.split(" (")[0]
        oldr = old_rank.get(r["person_id"])
        d = r["drift"]
        print(f"  {i:>3}  {nm[:31]:<32}{(sch or '')[:21]:<22}"
              f"{(str(oldr) if oldr else '-'):>6}{r['peak']:>7.0f}{r['sd']:>5.0f}"
              f"{(f'{d:.0f}' if d else '-'):>5}{r['rounds']:>6}  {r['when']}")

    REPORTS.mkdir(exist_ok=True)
    tag = (f"season{args.season}" if args.season else "alltime") + f"_{args.shape}{args.lam:g}"
    dest = REPORTS / f"leaderboard_{tag}.json"
    json.dump({"title": title, "lam": args.lam, "whr_params": whr_kw,
               "rows": [{**r, "name": meta.get(r["person_id"], ("", "", 0))[0],
                         "school": meta.get(r["person_id"], ("", "", 0))[1],
                         "elo_rank": old_rank.get(r["person_id"])}
                        for r in rows[:args.top]]},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


def _iso(day: float) -> str:
    import datetime
    return (datetime.date(2000, 1, 1) + datetime.timedelta(days=int(day))).isoformat()


if __name__ == "__main__":
    main()
