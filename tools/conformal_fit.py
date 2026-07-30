"""Calibrate the peak-skill lower bound, and measure whether it covers.

Three disjoint splits of the record, so calibration and testing never share data:

  split A + split B  ->  calibrate the studentised quantiles
  split C            ->  test coverage of the resulting bound

The comparison that matters is conformal against Laplace. The Laplace bound
asserts the residuals are standard normal and uses -1.645; this measures what
quantile they actually have, per record-length bucket, and then checks the
coverage of both bounds on data neither was fitted on.

Run: python3 tools/conformal_fit.py
"""
from __future__ import annotations

import json
import random

from _paths import DATA, REPORTS, connect, params

from npdl_elo import conformal, elite, evaluate, rankmodel
from npdl_elo.ratings import load_matches, run_elo
from npdl_elo.whr import WHRParams

SEED = 20260729
GAUSS = 1.6448536269514722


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


def fit_part(matches, idx, whr_kw):
    sub = [m for i, m in enumerate(matches) if i in idx]
    rm = rankmodel.fit(sub, WHRParams(**whr_kw, iterations=400, tolerance=1e-5))
    return (rm,
            {p: c.peak for p, c in rm.careers.items()},
            {p: c.peak_sd for p, c in rm.careers.items()},
            {p: c.rounds for p, c in rm.careers.items()})


def main() -> None:
    conn = connect()
    matches = load_matches(conn)
    whr_kw = chosen_whr()
    print(f"{len(matches):,} matches | WHR {whr_kw}")

    rng = random.Random(SEED)
    idx = list(range(len(matches)))
    rng.shuffle(idx)
    third = len(idx) // 3
    A = set(idx[:third])
    B = set(idx[third:2 * third])
    C = set(idx[2 * third:])

    _, pa, sa, na = fit_part(matches, A, whr_kw)
    _, pb, _, _ = fit_part(matches, B, whr_kw)
    _, pc, sc, nc = fit_part(matches, C, whr_kw)

    cal = conformal.calibrate(pa, sa, na, pb)
    m = cal.meta
    print(f"\nCALIBRATION on splits A vs B ({m['n_calibration']:,} debaters)")
    print(f"  residual sd {m['residual_sd']:.3f}  (Laplace assumes 1.000)")
    print(f"  median shift {m['median_shift']:+.3f}  "
          f"(a half-record peak is a max over fewer nodes, so this is not 0)")
    print(f"  marginal q  {m['marginal_q']:+.3f}  "
          f"(gaussian reference {-GAUSS:+.3f})")
    print(f"\n  {'bucket':>10}{'n':>7}{'q':>9}{'median':>9}{'resid sd':>10}{'own':>6}")
    for k, d in m["buckets"].items():
        print(f"  {k:>10}{d['n']:>7,}{d['q']:>9.3f}{d['median']:>9.3f}"
              f"{d['sd_of_residual']:>10.3f}{'y' if d['own_quantile'] else '-':>6}")

    # --- coverage on the untouched split C ----------------------------------
    # The bound is built from split C's own fit and tested against split A's
    # independent estimate of the same debaters, using quantiles calibrated on
    # A-vs-B. No debater's C bound has seen their A estimate.
    conf_bound = {p: cal.lcb(pc[p], sc[p], nc[p]) for p in pc if sc.get(p)}
    lap_bound = {p: pc[p] - GAUSS * sc[p] for p in pc if sc.get(p)}

    cov_conf = conformal.coverage(conf_bound, pa, nc)
    cov_lap = conformal.coverage(lap_bound, pa, nc)

    print(f"\nCOVERAGE on the untouched split C, target = independent estimate")
    print(f"  nominal {1-conformal.ALPHA:.0%}")
    print(f"  {'bucket':>12}{'n':>8}{'conformal':>12}{'Laplace':>10}")
    for k, c in cov_conf["by_bucket"].items():
        lc = cov_lap["by_bucket"].get(k, {}).get("coverage")
        cc = c["coverage"]
        print(f"  {k:>12}{c['n']:>8,}"
              f"{(f'{cc*100:.1f}%' if cc is not None else '-'):>12}"
              f"{(f'{lc*100:.1f}%' if lc is not None else '-'):>10}")
    print(f"  {'ALL':>12}{cov_conf['n']:>8,}"
          f"{cov_conf['coverage']*100:>11.1f}%{cov_lap['coverage']*100:>9.1f}%")

    # --- does it help the RANKING? ------------------------------------------
    # Coverage is necessary but not sufficient. The bound exists to stop thin
    # records reaching the top, so the decisive test is the one rung 1 failed:
    # do two disjoint halves of the record agree about the elite. A bound with
    # honest coverage that ranked no better than the Laplace one would not be
    # worth shipping.
    ew = elite.load(DATA / "elite_weights.json")
    p_elo = params()
    ctx = evaluate.engine_context(conn)
    rng2 = random.Random(SEED + 1)
    idx2 = list(range(len(matches)))
    rng2.shuffle(idx2)
    half = len(idx2) // 2
    maps = {"elo": [], "peak": [], "laplace": [], "conformal": []}
    for part in (set(idx2[:half]), set(idx2[half:])):
        sub = [m for i, m in enumerate(matches) if i in part]
        st, _ = run_elo(sub, p_elo, **ctx)
        maps["elo"].append({p: st.display(p) for p in st.rating})
        rm = rankmodel.fit(sub, WHRParams(**whr_kw, iterations=400, tolerance=1e-5))
        maps["peak"].append({p: c.peak for p, c in rm.careers.items()})
        maps["laplace"].append({p: c.peak - GAUSS * c.peak_sd
                                for p, c in rm.careers.items()})
        maps["conformal"].append({p: cal.lcb(c.peak, c.peak_sd, c.rounds)
                                  for p, c in rm.careers.items()})

    print(f"\nRANK RELIABILITY - two disjoint halves, agreement about the frozen elite")
    print(f"  {'ranking':<26}{'spearman':>10}{'top25':>8}{'top100':>9}")
    rel = {}
    for key, label in (("elo", "Elo, as published"),
                       ("peak", "batch peak, raw"),
                       ("laplace", "batch peak - 1.645 sd"),
                       ("conformal", "batch peak, conformal LCB")):
        r = elite.rank_reliability(maps[key][0], maps[key][1], ew)
        rel[key] = r
        print(f"  {label:<26}{r['spearman']:>10.4f}{r['top25_overlap']*100:>7.0f}%"
              f"{r['top100_overlap']*100:>8.0f}%")

    conformal.save(cal, DATA / "conformal_peak.json")
    print(f"\nwrote {DATA / 'conformal_peak.json'}")

    REPORTS.mkdir(exist_ok=True)
    json.dump({"whr_params": whr_kw, "calibration": cal.to_json(),
               "coverage_conformal": cov_conf, "coverage_laplace": cov_lap,
               "rank_reliability": rel},
              open(REPORTS / "conformal_peak.json", "w"), indent=1)
    print(f"wrote {REPORTS / 'conformal_peak.json'}")


if __name__ == "__main__":
    main()
