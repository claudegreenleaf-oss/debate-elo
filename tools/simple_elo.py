"""A deliberately plain Elo, re-tuned honestly, with its lists and its costs.

Why this exists
---------------
The elaborate version measures better and reads worse. The lists it produces were
rejected on inspection, which is the gate that outranks every metric in this
project, so this is the stripped-back alternative built properly rather than as a
straw man.

What "simplified" means here, exactly
-------------------------------------
Everything is off except a K schedule, a side term and a season regression. In
particular, all of the following are GONE, not merely set small:

    speaks fusion (speak_a, speak_gamma, speak_ke, speak_ks, speak_max_games)
    speaker-point margin (margin_weight, margin_ramp)
    partner machinery (partner_alpha, mismatch_damp, partner_split)
    panel weighting (panel_exp), field weighting (field_exp)
    elimination weighting (elim_weight stays 1.0 - an elim is just a round)
    home-league adjustment, rust/time_k, school prior (prior_kappa)
    judge experience weighting, per-motion side correction
    the monotone-result clamp
    the whole batch RANK model, its posterior, the conformal bound, drift bands

What is left is the thing a person can hold in their head: a team is the mean of
its two debaters, the expectation is a logistic on the rating gap plus a side
term, both partners move by the same delta on their own K, a 2-1 counts as
two-thirds of a win, and ratings regress toward the mean between seasons. Five
numbers.

Fairness
--------
Those five are re-tuned on the validation era rather than inherited. The shipped
values were fitted for an engine that had the speaks fusion and the margin term
switched on, and handing them to a model without those would be measuring a
crippled system - the same trap ``tune_elo``'s docstring already warns about in
the other direction.

Ranking. Two orderings are reported, because they are different claims:
``elo`` is current form over a trailing window, and ``peak_elo`` is the best the
debater ever was (on the corrected trailing-eight-round peak, so it is not the
running maximum of noise that the old peak was).

Run: WORKERS=100 python3 tools/simple_elo.py
"""
from __future__ import annotations

import dataclasses
import itertools
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect, params  # noqa: E402

from npdl_elo import elite, evaluate  # noqa: E402
from npdl_elo.ratings import EloParams, load_matches, run_elo  # noqa: E402

MIN_GAMES = 3
PEAK_WINDOW = 8      # keeps the corrected peak; the old one was ~80 points high

CONN = connect()
MATCHES = load_matches(CONN)
VAL_START, TEST_START = evaluate.split_eras(MATCHES)
EW = elite.load(DATA / "elite_weights.json")

# Deliberately NOT engine_context(): no speaks, no leagues, no school priors.
# Passing them would leave the fusion parameters live and this would not be the
# simple model it claims to be.
CTX_SIMPLE: dict = {}

GRID = {
    "k_init": [16.0, 24.0, 32.0, 40.0, 56.0, 72.0],
    "k_final": [8.0, 12.0, 16.0, 24.0, 32.0],
    "k_tau": [8.0, 15.0, 25.0, 40.0, 60.0, 90.0],
    "side_adv": [-20.0, -10.0, 0.0, 10.0],
    "season_carry": [0.6, 0.75, 0.85, 1.0, 1.15],
}


def simple(**kw) -> EloParams:
    """A bare EloParams: every default is already 'off' except these five."""
    return EloParams(peak_window=PEAK_WINDOW, **kw)


def score(combo: dict) -> dict:
    p = simple(**combo)
    _, preds = run_elo(MATCHES, p, predict_from=VAL_START, **CTX_SIMPLE)
    val = [q for q in preds if q.match.date[:10] < TEST_START]
    st = evaluate.metrics(val, min_games=MIN_GAMES)
    return {"combo": combo, "val_ll": st.get("log_loss"), "n": st.get("n")}


def full_report(label: str, p: EloParams, ctx: dict) -> dict:
    _, preds = run_elo(MATCHES, p, predict_from=None, **ctx)
    test = [q for q in preds if q.match.date[:10] >= TEST_START]
    st = evaluate.metrics(test, min_games=MIN_GAMES)
    cal = elite.calibration_ratio(test, min_games=MIN_GAMES)
    mx = elite.elite_loss(preds, EW, min_games=MIN_GAMES, shape=elite.SHAPE_MAX)
    bo = elite.elite_loss(preds, EW, min_games=MIN_GAMES, shape=elite.SHAPE_BOTH)
    cc = elite.elite_concordance(preds, EW)
    return {"label": label, "test_ll": st["log_loss"], "acc": st["accuracy"],
            "worst_calib": cal["worst_ratio"], "ece": cal["ece"],
            "elite_max": mx["elite_log_loss"], "elite_both": bo["elite_log_loss"],
            "ee_auc": cc.get("auc"), "preds": preds}


def main() -> None:
    workers = int(os.environ.get("WORKERS", "8"))
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    print(f"{len(MATCHES):,} matches | val {VAL_START} | test {TEST_START}")
    print(f"re-tuning {len(combos)} simple configurations on {workers} workers",
          flush=True)

    with ProcessPoolExecutor(max_workers=workers) as ex:
        results = [r for r in ex.map(score, combos) if r["val_ll"]]
    results.sort(key=lambda r: r["val_ll"])
    best = results[0]
    print(f"\nbest simple configuration on the validation era "
          f"(log loss {best['val_ll']:.5f})")
    for k, v in best["combo"].items():
        print(f"    {k:<14}{v}")
    print(f"\n  next four:")
    for r in results[1:5]:
        print(f"    {r['val_ll']:.5f}  {r['combo']}")

    p_simple = simple(**best["combo"])
    json.dump({**dataclasses.asdict(p_simple)},
              open(DATA / "elo_params_simple.json", "w"), indent=1)

    # The complex system, as it stands after this work, for comparison.
    p_complex = params()
    ctx_complex = evaluate.engine_context(CONN)

    rows = [full_report("simplified Elo (5 knobs)", p_simple, CTX_SIMPLE),
            full_report("current elaborate Elo", p_complex, ctx_complex)]

    print(f"\nWHAT THE SIMPLIFICATION COSTS  "
          f"(test era, forward chaining, min_games={MIN_GAMES})")
    print(f"  {'system':<28}{'test ll':>9}{'acc':>8}{'calib':>7}{'ece':>8}"
          f"{'eliteMAX':>10}{'eliteBOTH':>11}{'AUC':>8}")
    print("  " + "-" * 89)
    for r in rows:
        print(f"  {r['label']:<28}{r['test_ll']:>9.5f}{r['acc']*100:>7.2f}%"
              f"{r['worst_calib']:>6.2f}x{r['ece']:>8.4f}{r['elite_max']:>10.5f}"
              f"{r['elite_both']:>11.5f}{r['ee_auc']:>8.4f}")

    cmp_max = elite.compare(rows[1]["preds"], rows[0]["preds"], EW,
                            min_games=MIN_GAMES, shape=elite.SHAPE_MAX)
    cmp_both = elite.compare(rows[1]["preds"], rows[0]["preds"], EW,
                             min_games=MIN_GAMES, shape=elite.SHAPE_BOTH)
    print(f"\n  paired cost of simplifying (positive = simple is worse)")
    print(f"    elite MAX  {cmp_max['delta']:+.5f} +/- {cmp_max['se']:.5f} "
          f"(z {cmp_max['z']:+.1f})")
    print(f"    elite BOTH {cmp_both['delta']:+.5f} +/- {cmp_both['se']:.5f} "
          f"(z {cmp_both['z']:+.1f})")
    d_ll = rows[0]["test_ll"] - rows[1]["test_ll"]
    print(f"    global test log loss {d_ll:+.5f}  "
          f"({100*d_ll/0.139:.1f}% of the 0.139 nats that exist at all)")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "simple_elo.json"
    json.dump({"best": best["combo"], "val_ll": best["val_ll"],
               "top_configs": results[:20],
               "comparison": [{k: v for k, v in r.items() if k != "preds"}
                              for r in rows],
               "paired": {"elite_max": cmp_max, "elite_both": cmp_both}},
              open(dest, "w"), indent=1)
    print(f"\nwrote {dest} and {DATA / 'elo_params_simple.json'}")


if __name__ == "__main__":
    main()
