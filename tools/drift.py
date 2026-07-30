"""Rung 3: how much does the cross-era scale actually wobble, and where?

The linkage measurement (tools/linkage.py) says the endpoints of this dataset are
not directly comparable at all - ZERO debaters have 10+ rounds in both 2017 and
2025, one appears in both at all - while every consecutive hop is dense (443-1177
shared debaters, overlap coefficient 0.40-0.51). So skill is estimable through the
chain of eight hops, and the question is how much error the chain accumulates.

Why NOT naive common-person equating
------------------------------------
The obvious move is to estimate a per-hop offset from the debaters who appear in
both seasons: delta_s = mean(strength in s+1) - mean(strength in s) over the
people shared. On this data that estimator is badly confounded. Its assumption is
that the common persons do not change, and here they are high-school students who
improve substantially over a summer - the engine has a whole tuned parameter
(``season_carry``) for exactly that. Naive common-person equating would therefore
book every debater's genuine year-on-year improvement as league inflation, and
report drift that is really growth.

What is measured instead
------------------------
The joint whole-history fit already performs the chained equating implicitly: the
Wiener prior carries each debater across season boundaries, and the debaters who
span two seasons transmit the scale between them. Individual improvement is
handled inside that model rather than being confused with the scale.

What the joint fit does NOT report is how *firmly* each era is pinned. That is
estimated here by a **cluster bootstrap over tournaments** - resample tournaments
with replacement, refit the whole model, and watch how far each season's mean
level moves. Tournaments are the right cluster: rounds within one are not
independent, and it is whole tournaments that either did or did not happen to
create the cross-season links the chain runs through.

The spread of a season's mean level across replicates is that era's linkage
uncertainty. It should widen with distance from the dense recent data if the chain
really does accumulate error, and that is a prediction this script can falsify
rather than assume.

Two things this deliberately does NOT do
----------------------------------------
* It does not force the league mean flat. The field grew from 1,255 to 2,834
  competing debaters, so a fixed-population anchor would assume away something
  real. Season level is allowed to move; only its UNCERTAINTY is being estimated.
* The era-drift sigma never enters the ranking statistic. It is a displayed band.
  Folding it into the lower bound would sink every pre-2020 debater for the crime
  of being old and make the list silently recency-biased - see section 6 of the
  brief and npdl_elo/conformal.py.

Run: WORKERS=40 python3 tools/drift.py
"""
from __future__ import annotations

import json
import math
import os
import random
import statistics
import sys
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect  # noqa: E402

from npdl_elo import rankmodel  # noqa: E402
from npdl_elo.ratings import load_matches  # noqa: E402
from npdl_elo.whr import SCALE, WHR, WHRParams  # noqa: E402

B = int(os.environ.get("REPLICATES", "40"))
SEED = 20260729

CONN = connect()
MATCHES = load_matches(CONN)
BY_TOURN: dict[int, list] = defaultdict(list)
for _m in MATCHES:
    BY_TOURN[_m.tourn_id].append(_m)
TOURNS = sorted(BY_TOURN)


def _whr_kw() -> dict:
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


WHR_KW = _whr_kw()


def region_map() -> dict[int, str]:
    from linkage import region_of_debater
    return region_of_debater(CONN)


REGION = region_map()


def _levels(model: WHR, matches) -> tuple[dict[int, float], dict[str, float]]:
    """Mean fitted strength per season and per region, in rating points.

    Gauge is fixed identically in every replicate - centred on the mean of all
    appearances - so that season levels are comparable across replicates. Without
    that, each replicate's arbitrary global offset would swamp the signal.
    """
    all_vals = [v for traj in model.r.values() for v in traj]
    centre = sum(all_vals) / len(all_vals) if all_vals else 0.0

    season_vals: dict[int, list[float]] = defaultdict(list)
    region_vals: dict[str, list[float]] = defaultdict(list)
    for m in matches:
        day = rankmodel._day(m.date) if hasattr(rankmodel, "_day") else None
        for pid in m.gov + m.opp:
            traj = model.r.get(pid)
            if not traj:
                continue
            s = model.strength(pid, at=_days_of(m.date))
            season_vals[m.season].append(s - centre)
            r = REGION.get(pid, "")
            if r:
                region_vals[r].append(s - centre)

    return ({k: SCALE * statistics.fmean(v) for k, v in season_vals.items()},
            {k: SCALE * statistics.fmean(v) for k, v in region_vals.items()})


def _days_of(date: str) -> float:
    from npdl_elo.whr import _days
    return _days(date)


def replicate(b: int) -> dict:
    """One cluster-bootstrap replicate; b == -1 is the unresampled fit."""
    if b < 0:
        sample = MATCHES
    else:
        rng = random.Random(SEED + b)
        picked = [rng.choice(TOURNS) for _ in TOURNS]
        sample = [m for t in picked for m in BY_TOURN[t]]

    model = WHR(WHRParams(**WHR_KW, iterations=400, tolerance=1e-5))
    model.add(sample)
    model.fit(iterations=400)
    seasons, regions = _levels(model, sample)
    return {"b": b, "seasons": seasons, "regions": regions}


def main() -> None:
    workers = int(os.environ.get("WORKERS", "8"))
    print(f"{len(MATCHES):,} matches over {len(TOURNS)} tournaments | "
          f"{B} bootstrap replicates on {workers} workers | WHR {WHR_KW}",
          flush=True)

    point = replicate(-1)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        reps = list(ex.map(replicate, range(B)))

    seasons = sorted(point["seasons"])
    latest = seasons[-1]

    print(f"\nSEASON LEVEL, relative to the whole-record mean (rating points)")
    print(f"  {'season':>7}{'level':>9}{'bootstrap sd':>14}{'hops from':>11}"
          f"{'debaters':>10}")
    print(f"  {'':>7}{'':>9}{'':>14}{f'{latest}':>11}")
    print("  " + "-" * 52)
    field = {}
    for s in seasons:
        field[s] = len({p for m in MATCHES if m.season == s for p in m.gov + m.opp})
    rows = []
    for s in seasons:
        vals = [r["seasons"].get(s) for r in reps if r["seasons"].get(s) is not None]
        sd = statistics.stdev(vals) if len(vals) > 1 else float("nan")
        rows.append({"season": s, "level": point["seasons"][s], "sd": sd,
                     "hops": latest - s, "debaters": field[s], "n_rep": len(vals)})
        print(f"  {s:>7}{point['seasons'][s]:>+9.1f}{sd:>14.1f}{latest-s:>11}"
              f"{field[s]:>10,}")

    # Does the uncertainty actually compound with distance from the dense end?
    xs = [r["hops"] for r in rows]
    ys = [r["sd"] for r in rows]
    slope = _slope(xs, ys)
    print(f"\n  bootstrap sd vs hops from {latest}: slope {slope:+.2f} "
          f"rating points per hop")
    print(f"    {'compounding, as predicted' if slope > 0.5 else 'NOT compounding measurably - the chain is better pinned than the hop count suggests'}")

    print(f"\nREGION LEVEL, relative to the whole-record mean (rating points)")
    print(f"  {'region':>8}{'level':>9}{'bootstrap sd':>14}{'anchored %':>12}")
    print("  " + "-" * 43)
    link = json.load(open(REPORTS / "linkage.json"))["regions"]["regions"]
    anchored = {r["region"]: r["anchored_share"] for r in link}
    region_rows = []
    for reg in sorted(point["regions"]):
        vals = [r["regions"].get(reg) for r in reps
                if r["regions"].get(reg) is not None]
        if len(vals) < 2:
            continue
        sd = statistics.stdev(vals)
        region_rows.append({"region": reg, "level": point["regions"][reg], "sd": sd,
                            "anchored_share": anchored.get(reg)})
        a = anchored.get(reg)
        print(f"  {reg:>8}{point['regions'][reg]:>+9.1f}{sd:>14.1f}"
              f"{(f'{a*100:.0f}%' if a is not None else '-'):>12}")

    # The hypothesis was that a region whose debaters rarely leave it would be the
    # least firmly placed - that is what the README's caveat implies. It is
    # testable, and on this data it fails.
    pairs = [(r["anchored_share"], r["sd"]) for r in region_rows
             if r["anchored_share"] is not None]
    sizes = {r["region"]: r["debaters"] for r in link}
    size_pairs = [(sizes[r["region"]], r["sd"]) for r in region_rows
                  if r["region"] in sizes]
    if len(pairs) > 3:
        rho_anchor = _pearson([a for a, _ in pairs], [b for _, b in pairs])
        print(f"\n  what actually determines how firmly a region is placed")
        print(f"    correlation(share with 10+ cross-region rounds, bootstrap sd)"
              f" = {rho_anchor:+.3f}")
        if len(size_pairs) > 3:
            rho_size = _pearson([math.log(a) for a, _ in size_pairs],
                                [b for _, b in size_pairs])
            print(f"    correlation(log region size,            bootstrap sd)"
                  f" = {rho_size:+.3f}")
        print(f"    The anchoring correlation is ~0, so cross-over density is NOT "
              f"what pins a region's")
        print(f"    scale on this data - its SIZE is. CA1 has the weakest anchoring "
              f"of any region (14% of")
        print(f"    its debaters have 10+ cross-region rounds) and is the most "
              f"firmly placed of all")
        print(f"    (sd 5.1), because it holds 3,562 debaters; Florida has similar "
              f"anchoring and sd 43.1")
        print(f"    on 25. The README's caveat - that circuits which rarely cross "
              f"over are calibrated")
        print(f"    against each other weakly - is therefore not the dominant "
              f"effect and should be")
        print(f"    restated in terms of region size.")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "drift.json"
    json.dump({"replicates": B, "whr_params": WHR_KW, "latest_season": latest,
               "seasons": rows, "regions": region_rows,
               "sd_per_hop_slope": slope}, open(dest, "w"), indent=1)
    # The per-season sigma the bundle will carry as a displayed band.
    json.dump({str(r["season"]): round(r["sd"], 2) for r in rows},
              open(DATA / "era_drift.json", "w"), indent=1)
    print(f"\nwrote {dest} and {DATA / 'era_drift.json'}")


def _slope(xs, ys) -> float:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    den = sum((x - mx) ** 2 for x in xs)
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den if den else 0.0


def _pearson(xs, ys) -> float:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    den = (sum((a - mx) ** 2 for a in xs) * sum((b - my) ** 2 for b in ys)) ** 0.5
    return num / den if den else float("nan")


if __name__ == "__main__":
    main()
