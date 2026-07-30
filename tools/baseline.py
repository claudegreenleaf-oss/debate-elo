"""Rung 0: re-score the shipped system, and fix the constraint thresholds.

Two jobs, both of which have to happen before any variant is measured.

**Re-baseline.** The published figures (hybrid 0.6219, Elo 0.6304, WHR 0.6417)
were measured on an earlier snapshot. The database now runs to 2026-05-30, which
moves the era split and adds a season, so those numbers are not the ones a new
variant would be beating. Everything is re-measured here on the current data. Any
delta quoted later in the ladder is against THESE numbers, not the published ones.

**State epsilon before starting.** The brief asks for a stated, justified epsilon
on global forward-chaining log loss. Picking it after seeing the variants would
make it a rationalisation, so it is computed here from the baseline's own noise:

    epsilon = shipped hybrid log loss + 2 * (paired standard error)

which says a variant may not regress by an amount this evaluation could actually
detect. The alternative of a round number like 0.0010 would be arbitrary in the
one direction that matters - it could permit a regression larger than the
instrument's resolution, or forbid one smaller than it.

The calibration constraint is the worst bucket's *confidence ratio*: how much
more extreme a bucket's claim was than what happened, |pred - 0.5| / |obs - 0.5|,
over buckets with at least 100 rounds behind them. Above 1.0 is overconfident.
That is the quantity SUMMARY.md section 4 reports as "1.58x overconfident" and
"worst bucket 1.15x", so the ~1.20x ceiling in the brief is comparable to it.

Run: python3 tools/baseline.py
"""
from __future__ import annotations

import json
import math

import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier

from _paths import DATA, REPORTS, connect, params

from npdl_elo import elite, evaluate, features
from npdl_elo.ratings import Pred, load_matches, load_schools, run_elo

MIN_GAMES = 3
CALIB_MIN_N = 100
EPS = 1e-12


def calibration_ratio(preds, bins: int = 10, min_games: int = MIN_GAMES,
                      min_n: int = CALIB_MIN_N) -> dict:
    """Worst confidence ratio over reliability buckets, and the table."""
    table = evaluate.calibration(preds, bins=bins, min_games=min_games)
    worst = 0.0
    worst_bin = None
    rows = []
    for row in table:
        if row["n"] < min_n:
            rows.append({**row, "ratio": None})
            continue
        # The 0.5 bucket boundary is where the ratio is undefined; skip a bucket
        # whose observed rate sits on the coin flip rather than reporting a
        # division by almost zero as a calibration failure.
        obs = abs(row["observed"] - 0.5)
        pred = abs(row["predicted"] - 0.5)
        if obs < 0.02:
            rows.append({**row, "ratio": None})
            continue
        r = pred / obs
        rows.append({**row, "ratio": r})
        if r > worst:
            worst, worst_bin = r, row["bin"]
    return {"worst_ratio": worst, "worst_bin": worst_bin, "table": rows}


def paired_se(preds_a, preds_b, min_games: int = MIN_GAMES) -> float:
    """Standard error of the per-round log-loss difference between two models."""
    a = {p.match.match_id: p for p in preds_a if p.min_games >= min_games}
    b = {p.match.match_id: p for p in preds_b if p.min_games >= min_games}
    shared = a.keys() & b.keys()

    def ll(p):
        q = min(max(p.expected, EPS), 1 - EPS)
        return -(p.actual * math.log(q) + (1 - p.actual) * math.log(1 - q))

    d = [ll(b[m]) - ll(a[m]) for m in shared]
    if len(d) < 2:
        return float("nan")
    mean = sum(d) / len(d)
    var = sum((x - mean) ** 2 for x in d) / (len(d) - 1)
    return math.sqrt(var / len(d))


def self_se(preds, min_games: int = MIN_GAMES) -> float:
    """Standard error of a single model's mean log loss."""
    sel = [p for p in preds if p.min_games >= min_games]
    v = []
    for p in sel:
        q = min(max(p.expected, EPS), 1 - EPS)
        v.append(-(p.actual * math.log(q) + (1 - p.actual) * math.log(1 - q)))
    mean = sum(v) / len(v)
    var = sum((x - mean) ** 2 for x in v) / (len(v) - 1)
    return math.sqrt(var / len(v))


def build_hybrid(conn, matches, p, schools, test_start, val_start):
    """The shipped PREDICT stack: gated blend of the engine and the rating.

    Reuses tools/hybrid.py's design - engine fitted on everything before the
    boundary, gate weights fitted on the validation era and applied unchanged -
    with the paths fixed and the gate read from the shipped file rather than
    refitted, because refitting it here would make the baseline a different
    system from the one that ships.
    """
    X, y, kept = features.build(conn, matches, p, schools)
    X = np.array(X, dtype=np.float32)
    y = np.array(y, dtype=np.float32)
    dates = np.array([m.date[:10] for m in kept])

    prior, seen = [], {}
    for m in kept:
        prior.append(min(seen.get(x, 0) for x in m.gov + m.opp))
        for x in m.gov + m.opp:
            seen[x] = seen.get(x, 0) + 1
    prior = np.array(prior)

    _, elo_preds = run_elo(matches, p, predict_from=None,
                           **evaluate.engine_context(conn))
    elo_of = {q.match.match_id: q.expected for q in elo_preds}
    elo_all = np.array([elo_of.get(m.match_id, 0.5) for m in kept])

    clf = HistGradientBoostingClassifier(
        max_iter=400, learning_rate=0.06, max_depth=6, min_samples_leaf=40,
        l2_regularization=1.0, early_stopping=True, validation_fraction=0.15,
        random_state=0)
    train = dates < test_start
    w = np.abs(y[train] - 0.5) * 2 + 1e-3
    clf.fit(X[train], (y[train] > 0.5).astype(int), sample_weight=w)

    te = dates >= test_start
    engine = clf.predict_proba(X[te])[:, 1]

    gate_file = json.load(open(DATA / "hybrid_gate.json"))
    bands = []
    for k, v in gate_file.items():
        lo, hi = k.split("-")
        bands.append((int(lo), int(hi), float(v)))
    bands.sort()

    def gate_for(n):
        for lo, hi, v in bands:
            if lo <= n <= hi:
                return v
        return 0.5

    gate = np.array([gate_for(n) for n in prior[te]])
    hybrid = gate * engine + (1 - gate) * elo_all[te]

    tm = [m for m, k in zip(kept, te) if k]
    pn = prior[te]

    def mk(v):
        return [Pred(float(np.clip(a, 1e-6, 1 - 1e-6)), float(m.gov_score), m, int(n))
                for a, m, n in zip(v, tm, pn)]

    return {"elo": mk(elo_all[te]), "engine": mk(engine), "hybrid": mk(hybrid),
            "elo_full_stream": elo_preds, "gate": gate_file}


def main() -> None:
    conn = connect()
    matches = load_matches(conn)
    schools = load_schools(conn)
    ctx = evaluate.engine_context(conn)
    p = params()
    val_start, test_start = evaluate.split_eras(matches)
    ew = elite.load(DATA / "elite_weights.json")

    print(f"{len(matches):,} rated matches | val {val_start} | test {test_start}")

    out = build_hybrid(conn, matches, p, schools, test_start, val_start)

    print(f"\nCONSTRAINT SURFACE - forward chaining, test era, min_games={MIN_GAMES}")
    print(f"  {'model':<26}{'log loss':>10}{'+/- se':>9}{'acc':>8}"
          f"{'worst calib':>13}{'n':>7}")
    print("  " + "-" * 73)
    rows = {}
    for label, key in (("Elo rating alone", "elo"),
                       ("Prediction engine", "engine"),
                       ("Experience-gated hybrid", "hybrid")):
        st = evaluate.metrics(out[key], min_games=MIN_GAMES)
        cal = calibration_ratio(out[key])
        se = self_se(out[key])
        rows[key] = {"log_loss": st["log_loss"], "se": se,
                     "accuracy": st["accuracy"], "brier": st["brier"],
                     "n": st["n"], "worst_calib": cal["worst_ratio"],
                     "worst_bin": cal["worst_bin"], "calibration": cal["table"]}
        print(f"  {label:<26}{st['log_loss']:>10.5f}{se:>9.5f}"
              f"{st['accuracy']*100:>7.2f}%{cal['worst_ratio']:>12.2f}x{st['n']:>7}")

    # --- epsilon ------------------------------------------------------------
    se_pair = paired_se(out["elo"], out["hybrid"])
    h = rows["hybrid"]["log_loss"]
    epsilon = h + 2 * se_pair
    print(f"\nEPSILON, stated before any variant is measured")
    print(f"  shipped hybrid, current data      {h:.5f}")
    print(f"  paired se (hybrid vs Elo)         {se_pair:.5f}")
    print(f"  epsilon = hybrid + 2*paired se    {epsilon:.5f}")
    print(f"  published figure for reference    0.62190")
    print(f"  entropy floor / coin              0.554 / 0.693")
    head = 0.693 - 0.554
    print(f"  2*se as a share of total headroom {200*se_pair/head:.2f}% of "
          f"{head:.3f} nats")

    # --- the arbiter --------------------------------------------------------
    # Elo over the full forward-chained stream. Every forecast is out of sample;
    # see npdl_elo/elite.py on why the arbiter does not run on the test era.
    print(f"\nARBITER SURFACE - elite-weighted, full forward-chained stream")
    el = elite.elite_loss(out["elo_full_stream"], ew, min_games=MIN_GAMES,
                          shape=elite.SHAPE_MAX)
    el_b = elite.elite_loss(out["elo_full_stream"], ew, min_games=MIN_GAMES,
                            shape=elite.SHAPE_BOTH)
    conc = elite.elite_concordance(out["elo_full_stream"], ew)
    print(f"  rounds scored                     {el['n']:,}")
    print(f"  unweighted, same rounds           {el['log_loss_same_rounds']:.5f}")
    print(f"  {'':<34}{'MAX':>10}{'BOTH':>10}")
    print(f"  {'effective n (weighted)':<34}{el['effective_n']:>10,.0f}"
          f"{el_b['effective_n']:>10,.0f}")
    print(f"  {'elite-weighted log loss':<34}{el['elite_log_loss']:>10.5f}"
          f"{el_b['elite_log_loss']:>10.5f}")
    print(f"  {'elite-weighted accuracy':<34}{el['elite_accuracy']*100:>9.2f}%"
          f"{el_b['elite_accuracy']*100:>9.2f}%")
    # The MAX surface scoring BELOW the unweighted loss on the same rounds is the
    # diagnostic that forced the second surface: elite-vs-field rounds are
    # lopsided and therefore easy, so weighting toward them makes the metric look
    # better without any ordering having improved.
    print(f"\n  elite-vs-elite rounds             {conc['n']:,}")
    print(f"  elite-vs-elite accuracy           {conc.get('accuracy', float('nan'))*100:.2f}%")
    print(f"  elite-vs-elite AUC                {conc.get('auc', float('nan')):.4f}")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "baseline.json"
    json.dump({
        "val_start": val_start, "test_start": test_start,
        "min_games": MIN_GAMES,
        "constraint_surface": rows,
        "epsilon": {"value": epsilon, "hybrid": h, "paired_se": se_pair,
                    "rule": "hybrid + 2 * paired se",
                    "published_reference": 0.6219},
        "arbiter": {"elite_loss_max": el, "elite_loss_both": el_b,
                    "concordance": conc},
        "gate": out["gate"],
    }, open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
