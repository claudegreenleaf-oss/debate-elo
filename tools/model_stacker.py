"""Candidate (c): a stacker over the engine's causal features.

Two shapes are fitted, because they cost very different amounts to ship:

- **logistic**: standardised features into an L2 logistic regression. If this is
  close to the tree model it is the one to ship, because a linear form is a
  dozen lines of JavaScript and can be written down in the docs as a formula.
- **boosted**: `HistGradientBoostingClassifier`. Ships only if it wins by enough
  to be worth exporting a forest to the browser.

And one blend:

- **gated**: the boosted model and the Elo, mixed by how many prior rounds the
  least-established debater in the round has. The README already found the
  engine's advantage is concentrated in debuts, so a gate is the natural way to
  keep the rating's behaviour where it is strong. Gate weights are least-squares
  fitted per experience bucket on the validation era and applied unchanged.

Protocol: hyperparameters are chosen by fitting on the train era and scoring on
the validation era. The winner is then refitted on everything before the test
boundary and scored once. The fitted coefficients are frozen through the test
era even though the *features* keep updating, which is what a deployment that
retrains periodically actually does, and is strictly less information than
refitting inside the test era would give.

    python tools/model_stacker.py --mode live
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import features
from tools.model_baseline import load as load_scored
from tools.model_baseline import save as save_scored
from tools.model_protocol import (SEED, TEST_START, VAL_END, VAL_START, Scored,
                                  cache_dir, log_loss, summarise)
from tools.model_features import load_features

# The gate's buckets. The boundaries are the README's, so the new table can be
# read against the one already published.
GATE_BUCKETS = ((0, 3), (3, 10), (10, 25), (25, 50), (50, 10 ** 9))

# The subset a shipped predictor can actually evaluate in a browser.
#
# Everything here is a property of a person, a school or the round's context, so
# the site can carry one small row per debater and assemble a matchup from two
# of them. The features left out are the ones that need a matrix: head to head
# records, common opponents, school against school, the partnership's own rating,
# and per-judge history. Those are real signal, and the measurement below is what
# says whether they are worth shipping an O(n^2) lookup for.
SHIPPABLE = [
    "elo_diff", "elo_gov", "elo_opp",
    "gov_partner_gap", "opp_partner_gap",
    "gov_exp_min", "opp_exp_min", "exp_diff",
    "gov_form", "opp_form", "form_diff",
    "gov_speaks", "opp_speaks", "speaks_diff",
    "gov_rust", "opp_rust",
    "gov_seasons", "opp_seasons",
    "gov_school_elo", "opp_school_elo",
    "side_edge_gov", "side_edge_opp", "side_edge_diff",
    "off_peak_gov", "off_peak_opp", "off_peak_diff",
    "career_days_gov", "career_days_opp",
    "vol_gov", "vol_opp",
    "same_school", "same_state", "cross_region",
    "is_elim", "n_ballots", "field_size", "round_seq",
    "is_novice", "is_jv", "is_open",
]


def era_masks(meta) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    d = meta["date"]
    return d < VAL_START, (d >= VAL_START) & (d < VAL_END), d >= TEST_START


def make_scored(name: str, prob, meta, y, sel) -> Scored:
    """Wrap probabilities that are ALREADY in `ordered(sel)` order.

    Every design matrix in this file comes out of `ordered`, which sorts by
    match id, so the probabilities are too. Sorting again here scrambled the
    test-era predictions against their own outcomes and produced a model that
    scored 0.78 log loss at 50.8% accuracy while its validation numbers looked
    fine, because the validation numbers were computed without a round trip
    through this function.
    """
    order = np.argsort(meta["match_id"][sel], kind="stable")
    idx = np.where(sel)[0][order]
    prob = np.asarray(prob, dtype=np.float64)
    if len(prob) != len(idx):
        raise ValueError(f"{name}: {len(prob)} probabilities for {len(idx)} rows")
    return Scored(name, tuple(int(k) for k in meta["match_id"][idx]), prob,
                  y[idx].astype(np.float64), meta["tourn_id"][idx],
                  meta["min_games"][idx])


def recency_weight(dates: np.ndarray, anchor: str, half_life_days: float) -> np.ndarray:
    """Exponential decay on age, so a fit dominated by 2015 does not describe 2025."""
    from datetime import date as _date

    def days(s: str) -> int:
        return _date(int(s[:4]), int(s[5:7]), int(s[8:10])).toordinal()

    a = days(anchor)
    age = np.array([a - days(s) for s in dates], dtype=np.float64)
    return np.exp(-np.maximum(age, 0.0) * np.log(2.0) / half_life_days)


def fit_logistic(Xtr, ytr, wtr, C: float):
    from sklearn.linear_model import LogisticRegression
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    pipe = make_pipeline(
        StandardScaler(),
        LogisticRegression(C=C, max_iter=2000, solver="lbfgs", random_state=SEED))
    pipe.fit(Xtr, (ytr > 0.5).astype(int), logisticregression__sample_weight=wtr)
    return pipe


def fit_boosted(Xtr, ytr, wtr, **kw):
    from sklearn.ensemble import HistGradientBoostingClassifier
    clf = HistGradientBoostingClassifier(random_state=SEED, **kw)
    clf.fit(Xtr, (ytr > 0.5).astype(int), sample_weight=wtr)
    return clf


def gate_weights(prob_engine, prob_elo, actual, min_games) -> dict:
    """Per-bucket weight on the engine, chosen to minimise log loss on the mix.

    A one-dimensional search per bucket rather than a closed form, because log
    loss in the mixing weight is not quadratic and the closed-form least squares
    answer is the wrong one for the metric that decides.
    """
    out = {}
    grid = np.linspace(0.0, 1.0, 41)
    for lo, hi in GATE_BUCKETS:
        sel = (min_games >= lo) & (min_games < hi)
        if sel.sum() < 100:
            out[lo] = 1.0 if lo < 10 else 0.5
            continue
        losses = [log_loss(w * prob_engine[sel] + (1 - w) * prob_elo[sel], actual[sel])
                  for w in grid]
        out[lo] = float(grid[int(np.argmin(losses))])
    return out


def apply_gate(weights: dict, prob_engine, prob_elo, min_games):
    w = np.empty(len(prob_engine), dtype=np.float64)
    for lo, hi in GATE_BUCKETS:
        sel = (min_games >= lo) & (min_games < hi)
        w[sel] = weights[lo]
    return w * prob_engine + (1 - w) * prob_elo


def align_elo(meta, sel, elo: Scored) -> np.ndarray:
    """The Elo probability for each feature row, matched by match id.

    The two pipelines drop different matches, so positional alignment is wrong
    and would be invisible: the arrays are the same length often enough. Raises
    rather than filling a default, because a silently defaulted Elo column is a
    silently broken blend.
    """
    order = np.argsort(meta["match_id"][sel], kind="stable")
    ids = meta["match_id"][sel][order]
    lut = {k: i for i, k in enumerate(elo.keys)}
    missing = [int(i) for i in ids if int(i) not in lut]
    if missing:
        raise ValueError(f"{len(missing)} matches have features but no Elo prediction, "
                         f"first {missing[:5]}")
    return elo.prob[np.array([lut[int(i)] for i in ids])]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", default="live",
                    choices=("full", "live", "minimal", "shippable"))
    ap.add_argument("--half-life", type=float, default=900.0)
    ap.add_argument("--quick", action="store_true", help="one configuration only")
    args = ap.parse_args()

    X, y, meta = load_features()
    if args.mode == "shippable":
        missing = [f for f in SHIPPABLE if f not in meta["features"]]
        if missing:
            raise SystemExit(f"SHIPPABLE names no longer in the matrix: {missing}")
        cols = [meta["features"].index(f) for f in SHIPPABLE]
    else:
        cols = features.columns(args.mode)
    X = X[:, cols]
    names = [meta["features"][i] for i in cols]
    tr, va, te = era_masks(meta)
    print(f"mode {args.mode}: {X.shape[1]} features, "
          f"train {tr.sum():,} val {va.sum():,} test {te.sum():,}", flush=True)

    elo_val = load_scored("elo_shipped_val")
    elo_test = load_scored("elo_shipped_test")
    p_elo_val = align_elo(meta, va, elo_val)
    p_elo_test = align_elo(meta, te, elo_test)

    def ordered(sel):
        order = np.argsort(meta["match_id"][sel], kind="stable")
        idx = np.where(sel)[0][order]
        return X[idx], y[idx].astype(np.float64), meta["min_games"][idx]

    Xva, yva, gva = ordered(va)
    Xte, yte, gte = ordered(te)

    # Invariant: pushing the Elo's own probabilities through the same wrapping
    # as a candidate's must reproduce the baseline's log loss. It is the one
    # cheap check that catches a row-order bug, which is otherwise invisible
    # because every array stays the right length.
    check = make_scored("elo_roundtrip_test", p_elo_test, meta, y, te)
    ref = log_loss(elo_test.prob, elo_test.actual)
    got = log_loss(check.prob, check.actual)
    if abs(ref - got) > 1e-9:
        raise ValueError(f"row alignment is wrong: Elo scores {got:.6f} through the "
                         f"candidate path against {ref:.6f} through the baseline path")

    w_tr = recency_weight(meta["date"][tr], VAL_START, args.half_life)
    results: dict = {"mode": args.mode, "features": names}

    # --- logistic ---------------------------------------------------------
    best_lr, best_lr_ll = None, float("inf")
    # Reaches below 0.003 because the first sweep pinned the winner at the
    # strongest end of the grid, and a parameter resting on a bound means the
    # bound was the constraint rather than the data.
    for C in ([1.0] if args.quick else [0.0003, 0.001, 0.003, 0.01, 0.03, 0.1, 0.3, 1.0]):
        t0 = time.perf_counter()
        m = fit_logistic(X[tr], y[tr], w_tr, C)
        ll = log_loss(m.predict_proba(Xva)[:, 1], yva)
        print(f"  logistic C={C}: val {ll:.5f} ({time.perf_counter() - t0:.0f}s)", flush=True)
        if ll < best_lr_ll:
            best_lr, best_lr_ll = C, ll
    results["logistic_val"] = {"C": best_lr, "log_loss": best_lr_ll}

    # --- boosted ----------------------------------------------------------
    grid = [dict(learning_rate=0.05, max_leaf_nodes=31, max_iter=400, l2_regularization=1.0,
                 min_samples_leaf=40)]
    if not args.quick:
        grid = [dict(learning_rate=lr, max_leaf_nodes=ln, max_iter=600,
                     l2_regularization=l2, min_samples_leaf=msl)
                for lr in (0.03, 0.06)
                for ln in (15, 31)
                for l2 in (1.0, 10.0)
                for msl in (40, 200)]
    best_gb, best_gb_ll, best_gb_model = None, float("inf"), None
    for kw in grid:
        t0 = time.perf_counter()
        m = fit_boosted(X[tr], y[tr], w_tr, early_stopping=True, validation_fraction=0.1,
                        n_iter_no_change=25, **kw)
        ll = log_loss(m.predict_proba(Xva)[:, 1], yva)
        print(f"  boosted {kw} iters={m.n_iter_}: val {ll:.5f} "
              f"({time.perf_counter() - t0:.0f}s)", flush=True)
        if ll < best_gb_ll:
            best_gb, best_gb_ll, best_gb_model = kw, ll, m
    results["boosted_val"] = {"config": best_gb, "log_loss": best_gb_ll,
                              "n_iter": int(best_gb_model.n_iter_)}

    # --- gates, fitted on the validation era ------------------------------
    p_gb_val = best_gb_model.predict_proba(Xva)[:, 1]
    lr_val_model = fit_logistic(X[tr], y[tr], w_tr, best_lr)
    p_lr_val = lr_val_model.predict_proba(Xva)[:, 1]

    weights = gate_weights(p_gb_val, p_elo_val, yva, gva)
    p_gate_val = apply_gate(weights, p_gb_val, p_elo_val, gva)
    results["gate_weights"] = weights
    results["gated_val"] = {"log_loss": log_loss(p_gate_val, yva)}
    print(f"  gate(boosted) {weights}: val {results['gated_val']['log_loss']:.5f}", flush=True)

    lr_weights = gate_weights(p_lr_val, p_elo_val, yva, gva)
    p_lrgate_val = apply_gate(lr_weights, p_lr_val, p_elo_val, gva)
    results["logistic_gate_weights"] = lr_weights
    results["logistic_gated_val"] = {"log_loss": log_loss(p_lrgate_val, yva)}
    print(f"  gate(logistic) {lr_weights}: val "
          f"{results['logistic_gated_val']['log_loss']:.5f}", flush=True)

    # --- refit on everything before the test boundary, score once ---------
    fit_mask = tr | va
    w_fit = recency_weight(meta["date"][fit_mask], TEST_START, args.half_life)
    timings = {}

    t0 = time.perf_counter()
    lr_final = fit_logistic(X[fit_mask], y[fit_mask], w_fit, best_lr)
    timings["logistic"] = time.perf_counter() - t0
    p_lr_test = lr_final.predict_proba(Xte)[:, 1]

    t0 = time.perf_counter()
    gb_final = fit_boosted(X[fit_mask], y[fit_mask], w_fit, early_stopping=True,
                           validation_fraction=0.1, n_iter_no_change=25, **best_gb)
    timings["boosted"] = time.perf_counter() - t0
    p_gb_test = gb_final.predict_proba(Xte)[:, 1]
    p_gate_test = apply_gate(weights, p_gb_test, p_elo_test, gte)
    p_lrgate_test = apply_gate(lr_weights, p_lr_test, p_elo_test, gte)

    for name, prob in (("stack_logistic", p_lr_test), ("stack_boosted", p_gb_test),
                       ("stack_gated", p_gate_test),
                       ("stack_logistic_gated", p_lrgate_test)):
        s = make_scored(f"{name}_{args.mode}_test", prob, meta, y, te)
        save_scored(s)
        results[f"{name}_test"] = summarise(s.prob, s.actual)
        print(f"{name} test: {results[f'{name}_test']}", flush=True)

    # Validation-era predictions too, so the table can show both columns. These
    # come from the models fitted on the train era only: reusing the refitted
    # ones would be scoring a model on rounds it was trained on.
    for name, prob in (("stack_logistic", p_lr_val), ("stack_boosted", p_gb_val),
                       ("stack_gated", p_gate_val),
                       ("stack_logistic_gated", p_lrgate_val)):
        save_scored(make_scored(f"{name}_{args.mode}_val", prob, meta, y, va))

    results["fit_seconds"] = timings
    out = cache_dir() / f"stacker_{args.mode}.json"
    out.write_text(json.dumps(results, indent=2, sort_keys=True, default=float) + "\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
