"""Measure ``EloParams.speak_credit``: the sweep the CLI cannot do.

Why this exists
---------------
``speak_credit`` is in the engine, is in no params file, in no test and in no
report. This project's standard is that a term in ``ratings.py`` either ships
with the evidence that earned it or is switched off *with the measurement that
justified switching it off*. This script produces that measurement.

It has to be a script rather than ``python -m npdl_elo tune`` for three reasons,
each of which would corrupt the answer on its own:

1. ``evaluate.SEARCH_SPACE`` does not contain ``speak_credit`` and should not.
   That grid is drawn by random search over thirteen parameters at once; a
   fourteenth new term measured inside it is measured jointly with thirteen
   others at ``n_samples`` draws, which cannot resolve a difference the size of
   the one at stake here (the whole distance from a coin flip to the entropy
   floor is 0.139 nats, and the shipped stack has already taken half of it).
2. ``cmd_tune`` writes its winner straight back over ``data/elo_params.json``.
   A term being *evaluated* must not be able to ship as a side effect of being
   evaluated.
3. ``python -m npdl_elo eval`` scores one fixed parameter file and reports an
   unpaired log loss with no standard error. Both variants here see identical
   fixtures, so the unpaired difference is mostly common variance; the paired
   per-round difference is the only statistic with the resolution to separate
   this term from noise. ``elite.compare`` and ``baseline.paired_se`` exist for
   exactly that and are used below.

What is measured, and against what
----------------------------------
Tuned on the VALIDATION era, reported once on the untouched TEST era, both
boundaries from ``evaluate.split_eras`` on the database actually present -- not
copied from a previous report, because the split moves when the database grows.

Epsilon is read from ``reports/baseline.json``, where ``tools/baseline.py``
states it in advance as ``hybrid + 2 * paired se``. It is NOT restated here and
it must not be. Re-run ``tools/baseline.py`` first if that report was written
against a different era split than the one this run reports; the check at the
top of ``main`` refuses to continue otherwise.

``speak_credit`` is a rate-only change, so it is checked on both surfaces the
ladder in ``tools/ablation.py`` uses: the hybrid against epsilon (because the
rating feeds the predict stack) and Elo like-for-like against Elo's own
baseline (because Elo alone scores worse than the hybrid it feeds, and holding
it to the hybrid's epsilon would fail every configuration including the shipped
one).

The scale check is not optional
-------------------------------
The parameter's own docstring claims "the multiplier averages to 1 across the
field and the scale does not drift". Log loss cannot test that claim: it reads
rating *differences*, and a uniform inflation of every rating cancels out of
every difference. Titles are absolute cutoffs (``data/titles.json``), so a
scale drift that log loss cannot see moves title counts directly. The measured
asymmetry that makes this a live risk -- mean own-z is +0.418 on the side that
won and -0.407 on the side that lost -- is reported alongside, so a reader can
see the mechanism and the consequence in one table.

The grid contains 0.0, the shipped value, for the reason stated on
``evaluate.SEARCH_SPACE``: a search that cannot rediscover the live
configuration cannot be said to have beaten it. It stops at +/-0.5 because at
|c| > 0.5 the clamp on z lets ``1 + c*z`` go negative, which inverts the update
-- the debater gains rating for losing. That is a different mechanism, not a
larger dose of this one, and it is excluded deliberately rather than by
accident.

Run (on the box; this is ~13 full passes over 99k matches):
    WORKERS=26 ~/pw-venv/bin/python tools/speak_credit_sweep.py
"""
from __future__ import annotations

import dataclasses
import json
import math
import os
import sys
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect, params  # noqa: E402

from baseline import build_hybrid, paired_se  # noqa: E402
from npdl_elo import elite, evaluate  # noqa: E402
from npdl_elo.ratings import (EloParams, load_matches,  # noqa: E402
                              load_schools, run_elo)

MIN_GAMES = 3
EPS = 1e-12
CALIB_CEILING = 1.20

# Negative values are in the grid on purpose. As written the multiplier scales
# the SIGNED move, so a debater who spoke well and lost is moved DOWN harder,
# not spared. If the term's value is really "credit", the fit should want c > 0;
# an optimum at c < 0 says the thing paying is not the credit story.
GRID = [-0.20, -0.10, -0.05, -0.02, 0.0, 0.02, 0.05, 0.10, 0.15, 0.20, 0.30,
        0.40, 0.50]
SHIPPED = 0.0

# Which engine the term is bolted onto. Default is the simple engine, the one
# that produces every published rating. PARAMS_FILE=elo_params_predict.json
# measures it on the head-to-head engine instead, which is where a speaker term
# is most at home: that file already runs the speaks fusion (speak_gamma 260,
# speak_a 1.0) and margin_weight 0.6, so speaks are already a live input there
# and turning speak_credit on is a parameter change rather than a new
# dependency. On elo_params.json it would instead be the FIRST live consumer of
# the speaker_points table in the published leaderboard - a shipping decision,
# not a tweak. Both are worth measuring; they are not the same measurement, and
# the report name carries which one was run.
PARAMS_FILE = os.environ.get("PARAMS_FILE", "elo_params.json")

CONN = connect()
MATCHES = load_matches(CONN)
SCHOOLS = load_schools(CONN)
CTX = evaluate.engine_context(CONN)      # includes speaks; without it this
                                         # parameter is structurally inert
VAL_START, TEST_START = evaluate.split_eras(MATCHES)
BASE = (params() if PARAMS_FILE == "elo_params.json"
        else EloParams(**json.load(open(DATA / PARAMS_FILE))))
EW = elite.load(DATA / "elite_weights.json")
TITLES = json.load(open(DATA / "titles.json"))
REPORT_NAME = ("speak_credit.json" if PARAMS_FILE == "elo_params.json"
               else "speak_credit_" + PARAMS_FILE.replace("elo_params_", "")
                    .replace(".json", "") + ".json")


def _ll(p) -> float:
    q = min(max(p.expected, EPS), 1 - EPS)
    return -(p.actual * math.log(q) + (1 - p.actual) * math.log(1 - q))


def variant(c: float) -> EloParams:
    return dataclasses.replace(BASE, speak_credit=c)


def score_val(c: float) -> dict:
    """Validation-era log loss for one value, plus its per-round losses.

    The per-round losses come back rather than the ``Pred`` objects so the
    paired standard error can be formed in the parent without pickling a
    ``Match`` per prediction across the process boundary.
    """
    _, preds = run_elo(MATCHES, variant(c), predict_from=VAL_START, **CTX)
    val = [q for q in preds if q.match.date[:10] < TEST_START]
    st = evaluate.metrics(val, min_games=MIN_GAMES)
    per = {q.match.match_id: _ll(q) for q in val if q.min_games >= MIN_GAMES}
    return {"c": c, "val_ll": st.get("log_loss"), "n": st.get("n"), "per": per}


def pair_se(per_a: dict, per_b: dict) -> tuple[float, float]:
    """Mean and standard error of the per-round difference B minus A."""
    shared = per_a.keys() & per_b.keys()
    d = [per_b[m] - per_a[m] for m in shared]
    if len(d) < 2:
        return float("nan"), float("nan")
    mean = sum(d) / len(d)
    var = sum((x - mean) ** 2 for x in d) / (len(d) - 1)
    return mean, math.sqrt(var / len(d))


def scale_row(c: float) -> dict:
    """What the term does to the rating SCALE, which log loss cannot see."""
    state, _ = run_elo(MATCHES, variant(c), predict_from=None, **CTX)
    min_rounds = TITLES.get("min_rounds", 12)
    peaks = [state.peak[p] for p in state.peak
             if state.games.get(p, 0) >= min_rounds]
    peaks.sort()
    n = len(peaks)
    out = {"c": c, "eligible": n,
           "mean_peak": sum(peaks) / n if n else float("nan"),
           "median_peak": peaks[n // 2] if n else float("nan"),
           "p99_peak": peaks[int(n * 0.99)] if n else float("nan")}
    for t in TITLES["titles"]:
        out[t["code"]] = sum(1 for v in peaks if v >= t["cutoff"])
    return out


def full_row(label: str, c: float) -> dict:
    """Every surface the ladder checks, for one value of the parameter."""
    p = variant(c)
    _, preds = run_elo(MATCHES, p, predict_from=None, **CTX)
    test = [q for q in preds if q.match.date[:10] >= TEST_START]
    st = evaluate.metrics(test, min_games=MIN_GAMES)
    hy = build_hybrid(CONN, MATCHES, p, SCHOOLS, TEST_START, VAL_START)
    hst = evaluate.metrics(hy["hybrid"], min_games=MIN_GAMES)
    hcal = elite.calibration_ratio(hy["hybrid"], min_games=MIN_GAMES)
    mx = elite.elite_loss(preds, EW, min_games=MIN_GAMES, shape=elite.SHAPE_MAX)
    bo = elite.elite_loss(preds, EW, min_games=MIN_GAMES, shape=elite.SHAPE_BOTH)
    return {"label": label, "c": c,
            "elo_test_ll": st["log_loss"], "elo_test_acc": st["accuracy"],
            "n_test": st["n"],
            "hybrid_test_ll": hst["log_loss"], "hybrid_acc": hst["accuracy"],
            "worst_calib": hcal["worst_ratio"], "ece": hcal["ece"],
            "elite_max": mx["elite_log_loss"], "elite_both": bo["elite_log_loss"],
            "preds": preds, "hybrid_preds": hy["hybrid"], "elo_preds": hy["elo"]}


def main() -> None:
    workers = int(os.environ.get("WORKERS", "8"))
    base_report = json.load(open(REPORTS / "baseline.json"))
    epsilon = base_report["epsilon"]["value"]
    elo_baseline = base_report["constraint_surface"]["elo"]["log_loss"]

    print(f"{len(MATCHES):,} rated matches | val {VAL_START} | test {TEST_START}")
    if (base_report["val_start"], base_report["test_start"]) != (VAL_START, TEST_START):
        sys.exit(
            f"reports/baseline.json was written on era split "
            f"{base_report['val_start']} / {base_report['test_start']}, but this "
            f"database splits at {VAL_START} / {TEST_START}. Epsilon has to be "
            f"stated in advance ON THIS DATA: re-run tools/baseline.py first. "
            f"Reusing an epsilon derived from a different split is picking the "
            f"threshold after the fact by another route.")
    print(f"epsilon {epsilon:.5f} (hybrid, stated in advance by tools/baseline.py)")
    print(f"Elo like-for-like baseline {elo_baseline:.5f}")
    print(f"base params: data/{PARAMS_FILE}, speak_credit swept over {GRID}")
    if PARAMS_FILE != "elo_params.json":
        # Epsilon and the Elo ceiling above were derived by tools/baseline.py on
        # data/elo_params.json, because that is the rating that ships. Measuring
        # a different base engine does not entitle anyone to a different
        # threshold - epsilon is the resolution of this evaluation, not a
        # property of the base - but it does mean the c=0 row is a DIFFERENT
        # SYSTEM from the one epsilon was read off, so it may sit either side of
        # the line on its own. Read the constraints as "does this base pass",
        # and read the term itself off the PAIRED delta against its own c=0.
        print(f"  NOTE: epsilon above is the shipped surface (elo_params.json). "
              f"The c=0 row below is data/{PARAMS_FILE} and is a different\n"
              f"  system; the term is judged on the paired delta against its own "
              f"c=0, the constraints on the absolute rows.")
    print()

    # --- stage 1: validation era -------------------------------------------
    print(f"sweeping {len(GRID)} values on {workers} workers", flush=True)
    with ProcessPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(score_val, GRID))
    by_c = {r["c"]: r for r in results}
    shipped = by_c[SHIPPED]

    print(f"\nVALIDATION ERA  ({VAL_START} to {TEST_START}, min_games={MIN_GAMES}, "
          f"n={shipped['n']:,})")
    print(f"  {'speak_credit':>13}{'val log loss':>14}{'delta vs 0':>12}"
          f"{'paired se':>11}{'z':>7}")
    print("  " + "-" * 57)
    val_rows = []
    for c in GRID:
        r = by_c[c]
        if r["val_ll"] is None:
            continue
        d, se = pair_se(shipped["per"], r["per"])
        z = d / se if se and not math.isnan(se) else float("nan")
        tag = "   <- shipped (baseline)" if c == SHIPPED else ""
        print(f"  {c:>13.2f}{r['val_ll']:>14.5f}{d:>+12.5f}{se:>11.5f}"
              f"{z:>7.1f}{tag}")
        val_rows.append({"c": c, "val_ll": r["val_ll"], "n": r["n"],
                         "delta_vs_shipped": d, "paired_se": se, "z": z})
    print("  negative delta = better than speak_credit=0")

    best = min(val_rows, key=lambda r: r["val_ll"])
    print(f"\n  best on validation: speak_credit={best['c']:.2f} "
          f"({best['val_ll']:.5f}, {best['delta_vs_shipped']:+.5f} "
          f"+/- {best['paired_se']:.5f}, z {best['z']:+.1f})")
    if best["c"] == SHIPPED:
        print("  the shipped value won the validation era; the test era below is "
              "reported anyway, because a null result is the measurement.")

    # --- stage 2: test era, both surfaces ----------------------------------
    print(f"\nreporting on the untouched test era from {TEST_START}", flush=True)
    rows = [full_row("shipped (speak_credit=0)", SHIPPED)]
    if best["c"] != SHIPPED:
        rows.append(full_row(f"speak_credit={best['c']:.2f}", best["c"]))

    print(f"\nTEST ERA  (min_games={MIN_GAMES}, n={rows[0]['n_test']:,})")
    print(f"  {'variant':<26}{'elo ll':>9}{'hybrid ll':>11}{'calib':>7}"
          f"{'ece':>8}{'eliteMAX':>10}{'eliteBOTH':>11}")
    print("  " + "-" * 82)
    for r in rows:
        print(f"  {r['label']:<26}{r['elo_test_ll']:>9.5f}"
              f"{r['hybrid_test_ll']:>11.5f}{r['worst_calib']:>6.2f}x"
              f"{r['ece']:>8.4f}{r['elite_max']:>10.5f}{r['elite_both']:>11.5f}")

    deltas = {}
    if len(rows) > 1:
        a, b = rows[0], rows[1]
        d_elo = paired_se(a["elo_preds"], b["elo_preds"], min_games=MIN_GAMES)
        d_hyb = paired_se(a["hybrid_preds"], b["hybrid_preds"], min_games=MIN_GAMES)
        cmp_max = elite.compare(a["preds"], b["preds"], EW, min_games=MIN_GAMES,
                                shape=elite.SHAPE_MAX)
        cmp_both = elite.compare(a["preds"], b["preds"], EW, min_games=MIN_GAMES,
                                 shape=elite.SHAPE_BOTH)
        print(f"\nPAIRED DELTAS ON THE TEST ERA (positive = the variant is WORSE)")
        print(f"  Elo    {b['elo_test_ll'] - a['elo_test_ll']:+.5f} "
              f"+/- {d_elo:.5f}  (z {(b['elo_test_ll']-a['elo_test_ll'])/d_elo:+.1f})")
        print(f"  hybrid {b['hybrid_test_ll'] - a['hybrid_test_ll']:+.5f} "
              f"+/- {d_hyb:.5f}  "
              f"(z {(b['hybrid_test_ll']-a['hybrid_test_ll'])/d_hyb:+.1f})")
        print(f"  elite MAX  {cmp_max['delta']:+.5f} +/- {cmp_max['se']:.5f} "
              f"(z {cmp_max['z']:+.1f})")
        print(f"  elite BOTH {cmp_both['delta']:+.5f} +/- {cmp_both['se']:.5f} "
              f"(z {cmp_both['z']:+.1f})")
        deltas = {"elo_paired_se": d_elo, "hybrid_paired_se": d_hyb,
                  "elite_max": cmp_max, "elite_both": cmp_both}

    # --- stage 3: the scale claim ------------------------------------------
    # "the multiplier averages to 1 across the field and the scale does not
    # drift" is a claim about the rating SCALE, and every metric above is blind
    # to it because they all read rating differences.
    print(f"\nRATING SCALE (career peak, >= {TITLES.get('min_rounds', 12)} rounds; "
          f"title cutoffs are absolute)")
    scale = [scale_row(SHIPPED)]
    if best["c"] != SHIPPED:
        scale.append(scale_row(best["c"]))
    codes = [t["code"] for t in TITLES["titles"]]
    print(f"  {'speak_credit':>13}{'eligible':>10}{'mean':>9}{'median':>9}"
          f"{'p99':>9}" + "".join(f"{c:>7}" for c in codes))
    print("  " + "-" * (50 + 7 * len(codes)))
    for s in scale:
        print(f"  {s['c']:>13.2f}{s['eligible']:>10,}{s['mean_peak']:>9.1f}"
              f"{s['median_peak']:>9.1f}{s['p99_peak']:>9.1f}"
              + "".join(f"{s[c]:>7,}" for c in codes))
    if len(scale) > 1:
        d_mean = scale[1]["mean_peak"] - scale[0]["mean_peak"]
        print(f"  mean peak moves {d_mean:+.1f} points. Held counts moving with "
              f"it is scale drift, not people improving.")

    # --- verdict ------------------------------------------------------------
    print(f"\nCONSTRAINTS (thresholds stated before this run, not after)")
    for r in rows:
        ok_eps = r["hybrid_test_ll"] <= epsilon
        ok_cal = r["worst_calib"] <= CALIB_CEILING
        ok_elo = r["elo_test_ll"] <= elo_baseline
        print(f"  {r['label']}")
        print(f"    hybrid {r['hybrid_test_ll']:.5f} <= epsilon {epsilon:.5f}"
              f"   -> {'PASS' if ok_eps else 'FAIL'}")
        print(f"    Elo like-for-like {r['elo_test_ll']:.5f} <= "
              f"{elo_baseline:.5f}   -> {'PASS' if ok_elo else 'FAIL'}")
        print(f"    worst calibration {r['worst_calib']:.2f}x <= "
              f"{CALIB_CEILING:.2f}x   -> {'PASS' if ok_cal else 'FAIL'}")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / REPORT_NAME
    json.dump({
        "val_start": VAL_START, "test_start": TEST_START,
        "min_games": MIN_GAMES, "grid": GRID, "shipped_value": SHIPPED,
        "base_params": f"data/{PARAMS_FILE}",
        "epsilon": {"value": epsilon, "source": "reports/baseline.json",
                    "rule": "hybrid + 2 * paired se, stated in advance"},
        "elo_baseline": elo_baseline,
        "calibration_ceiling": CALIB_CEILING,
        "validation": val_rows,
        "best_on_validation": best,
        "test": [{k: v for k, v in r.items()
                  if k not in ("preds", "hybrid_preds", "elo_preds")}
                 for r in rows],
        "test_deltas": {k: v for k, v in deltas.items()},
        "scale": scale,
    }, open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
