"""Calibrate `peak_window`, and report what fixing peak_elo costs downstream.

The online peak is a running maximum over a few hundred noisy estimates, so it
keeps every high draw of noise permanently. Measured overshoot (peak minus final
rating):

    career rounds     1-4   5-9  10-19  20-39  40-79    80+
    online Elo         76    81     80     72     73     87
    batch model         0     0      0      1      1      1

Flat in experience, which is the signature of selection on noise rather than of
real peaking-and-declining - and the batch model's smoothed, near-monotone
trajectories show what the overshoot should look like when the noise is gone.

`peak_window` averages the last N rounds before letting a rating set a peak. This
picks N by matching the batch model's overshoot instead of subtracting a fudge
factor, and then reports the two downstream consequences, because they are more
user-visible than the peak number itself:

* **Titles.** enrich.assign_titles cuts on ABSOLUTE peak_elo thresholds, so
  deflating the peak strips titles wholesale unless the cutoffs move with it. The
  recalibrated cutoffs that hold each title population roughly constant are
  printed here.
* **Season peaks.** The same smoothing applies to season_peak, which the
  per-season tables show.

Run: python3 tools/peak_window.py
"""
from __future__ import annotations

import dataclasses
import json
import statistics

from _paths import DATA, REPORTS, connect, params

from npdl_elo import elite, enrich, evaluate, rankmodel
from npdl_elo.ratings import load_matches, run_elo
from npdl_elo.whr import WHRParams

WINDOWS = (1, 2, 3, 4, 5, 6, 8, 12)
BANDS = ((1, 4), (5, 9), (10, 19), (20, 39), (40, 79), (80, 10 ** 9))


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


def main() -> None:
    conn = connect()
    matches = load_matches(conn)
    ctx = evaluate.engine_context(conn)
    base = params()
    ew = elite.load(DATA / "elite_weights.json")

    rm = rankmodel.fit(matches, WHRParams(**chosen_whr(), iterations=400,
                                          tolerance=1e-5))
    batch_over = statistics.median(
        c.peak - c.current for c in rm.careers.values())
    batch_peak = {p: c.peak for p, c in rm.careers.items()}
    print(f"batch reference: median overshoot {batch_over:+.1f} rating points")

    print(f"\n  {'window':>7}{'median overshoot':>18}{'elite overshoot':>17}"
          f"{'corr w/ batch peak':>20}{'median peak':>13}")
    print("  " + "-" * 76)
    elite_ids = [p for p, e in ew.eliteness.items() if e >= 0.5]
    rows = []
    states = {}
    for w in WINDOWS:
        st, _ = run_elo(matches, dataclasses.replace(base, peak_window=w), **ctx)
        states[w] = st
        over = [st.peak[p] - st.display(p) for p in st.rating if p in st.peak]
        eover = [st.peak[p] - st.display(p) for p in elite_ids if p in st.peak]
        shared = [p for p in st.peak if p in batch_peak]
        rho = _pearson([st.peak[p] for p in shared], [batch_peak[p] for p in shared])
        med = statistics.median(st.peak[p] for p in st.peak)
        rows.append({"window": w, "median_overshoot": statistics.median(over),
                     "elite_overshoot": statistics.median(eover),
                     "corr_batch_peak": rho, "median_peak": med})
        print(f"  {w:>7}{statistics.median(over):>18.1f}"
              f"{statistics.median(eover):>17.1f}{rho:>20.4f}{med:>13.1f}")

    # Selected on the ELITE overshoot, not the population median.
    #
    # The population median barely moves with the window (78 -> 61) because most
    # debaters have too few rounds for a trailing average to average anything, and
    # for a 5-round record "the peak of a career" is not a quantity that exists.
    # Among the frozen elite, where careers are long enough for the concept to
    # mean something and where the complaint actually lives, the window bites hard:
    # 36 points at w=1 down to 1.6 at w=8.
    #
    # Overshooting the correction is a real risk and visible in the table: at w=12
    # the elite overshoot is -14.5, i.e. the "peak" now sits BELOW the final
    # rating, which cannot be right for a career that ended at its best. That is
    # the trailing window's lag - a rising trajectory's trailing mean under-states
    # its current level - and it is why the window is not simply made large.
    #
    # So w=8 is a calibration, not an unbiased estimator: at that width the
    # noise inflation that pushed the peak up and the trailing lag that pulls it
    # down roughly cancel for a long career. A centred window would remove the lag
    # honestly - peak is a retrospective summary and never enters a forecast, so
    # lookahead is legitimate - but it cannot be computed in the engine's single
    # streaming pass, and the residual at w=8 is under 2 points.
    ok = [r for r in rows if abs(r["elite_overshoot"] - batch_over) <= 2.0]
    chosen = ok[0]["window"] if ok else max(WINDOWS)
    print(f"\n  chosen peak_window = {chosen} "
          f"(smallest window matching the batch model's overshoot AMONG THE ELITE)")
    shared_e = [p for p in elite_ids if p in batch_peak and p in states[1].peak]
    for w in (1, chosen):
        rho_e = _pearson([states[w].peak[p] for p in shared_e],
                         [batch_peak[p] for p in shared_e])
        print(f"    elite-only correlation with the batch peak at w={w}: {rho_e:.4f}")

    # --- title fallout -----------------------------------------------------
    old_peak = {p: states[1].peak[p] for p in states[1].peak}
    new_peak = {p: states[chosen].peak[p] for p in states[chosen].peak}
    rounds = {p: states[1].games.get(p, 0) for p in states[1].rating}
    eligible = [p for p in old_peak if rounds.get(p, 0) >= enrich.TITLE_MIN_ROUNDS]
    print(f"\nTITLE FALLOUT over {len(eligible):,} title-eligible debaters")
    print(f"  {'title':>6}{'cut':>7}{'pop before':>12}{'pop after':>11}"
          f"{'recalibrated cut':>18}")
    print("  " + "-" * 54)
    recal = {}
    for code, label, cut in enrich.TITLES:
        before = sum(1 for p in eligible if old_peak[p] >= cut)
        after = sum(1 for p in eligible if new_peak[p] >= cut)
        # The cutoff that preserves the old population on the new scale: take the
        # same number of debaters from the top of the new distribution.
        vals = sorted((new_peak[p] for p in eligible), reverse=True)
        newcut = vals[before - 1] if 0 < before <= len(vals) else cut
        recal[code] = round(newcut, 1)
        print(f"  {code:>6}{cut:>7.0f}{before:>12,}{after:>11,}{newcut:>18.1f}")

    print(f"\n  without recalibration the title population collapses; with the "
          f"cutoffs above it is preserved")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "peak_window.json"
    json.dump({"batch_overshoot": batch_over, "rows": rows, "chosen": chosen,
               "recalibrated_title_cuts": recal,
               "old_title_cuts": {c: k for c, _l, k in enrich.TITLES}},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


def _pearson(xs, ys) -> float:
    n = len(xs)
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((a - mx) * (b - my) for a, b in zip(xs, ys))
    den = (sum((a - mx) ** 2 for a in xs) * sum((b - my) ** 2 for b in ys)) ** 0.5
    return num / den if den else float("nan")


if __name__ == "__main__":
    main()
