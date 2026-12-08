"""Fit the shipped predictor and score it under the protocol.

The model is `npdl_elo/predictor.py`: a standardised L2 logistic regression over
per-person features, blended with the raw Elo forecast by an experience gate.
Both halves are fitted on data strictly before the era they are scored on.

    python tools/fit_predictor.py                 # select on validation, score on test
    python tools/fit_predictor.py --final         # also write data/predictor.json

`--final` refits on everything before the test boundary and writes the
parameters the bundle exports. Without it nothing is written, so an exploratory
run cannot quietly change what ships.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import predictor
from npdl_elo.config import DATA
from npdl_elo.ratings import EloParams
from tools.model_baseline import save as save_scored
from tools.model_protocol import (SEED, TEST_START, VAL_END, VAL_START, Scored,
                                  by_experience, cache_dir, load_causal_speaks,
                                  load_inputs, log_loss, reliability, summarise)

CACHE = "predictor_walk.npz"


def build_walk(params: EloParams, matches, ctx, force: bool = False):
    path = cache_dir() / CACHE
    if path.exists() and not force:
        z = np.load(path, allow_pickle=True)
        return (z["X"], z["y"], z["p_elo"], z["min_rounds"], z["match_id"],
                z["tourn_id"], z["date"])
    t0 = time.perf_counter()
    rows, meta, states, school_elo = predictor.walk(
        matches, params, ctx["schools"], speaks=ctx["speaks"],
        leagues=ctx["leagues"], feature_speaks=load_causal_speaks(matches))
    print(f"walked {len(rows):,} matches in {time.perf_counter() - t0:.0f}s", flush=True)
    X = np.asarray(rows, dtype=np.float64)
    y = np.array([m["y"] for m in meta], dtype=np.float64)
    p_elo = np.array([m["p_elo"] for m in meta], dtype=np.float64)
    mr = np.array([m["min_rounds"] for m in meta], dtype=np.int64)
    mid = np.array([m["match_id"] for m in meta], dtype=np.int64)
    tid = np.array([m["tourn_id"] for m in meta], dtype=np.int64)
    dates = np.array([m["date"] for m in meta], dtype="U10")
    np.savez(path, X=X, y=y, p_elo=p_elo, min_rounds=mr, match_id=mid,
             tourn_id=tid, date=dates)
    # The snapshot is what the bundle ships; written next to the walk so the
    # two can never come from different runs.
    snap = {"people": {int(p): states[p].to_row() for p in sorted(states)},
            "schools": school_elo}
    (cache_dir() / "predictor_snapshot.json").write_text(
        json.dumps(snap, sort_keys=True) + "\n")
    return X, y, p_elo, mr, mid, tid, dates


def fit(X, y, w, C: float):
    from sklearn.linear_model import LogisticRegression
    mean = X.mean(axis=0)
    scale = X.std(axis=0)
    # A constant column would divide by zero and its coefficient is meaningless
    # anyway, so it is neutralised rather than allowed to produce inf.
    scale[scale < 1e-9] = 1.0
    Z = (X - mean) / scale
    clf = LogisticRegression(C=C, max_iter=5000, solver="lbfgs", random_state=SEED)
    clf.fit(Z, (y > 0.5).astype(int), sample_weight=w)
    return mean, scale, clf


def apply(mean, scale, clf, X):
    return clf.predict_proba((X - mean) / scale)[:, 1]


def fit_gate(p_model, p_elo, y, min_rounds, edges):
    """One weight per experience bucket, minimising log loss on the mix."""
    grid = np.linspace(0.0, 1.0, 41)
    lo_edges = [0] + list(edges)
    hi_edges = list(edges) + [10 ** 9]
    out = []
    for lo, hi in zip(lo_edges, hi_edges):
        sel = (min_rounds >= lo) & (min_rounds < hi)
        if sel.sum() < 100:
            out.append(1.0 if lo < 10 else 0.5)
            continue
        losses = [log_loss(g * p_model[sel] + (1 - g) * p_elo[sel], y[sel])
                  for g in grid]
        out.append(float(grid[int(np.argmin(losses))]))
    return out


def apply_gate(gate, edges, p_model, p_elo, min_rounds):
    w = np.empty(len(p_model))
    lo_edges = [0] + list(edges)
    hi_edges = list(edges) + [10 ** 9]
    for g, lo, hi in zip(gate, lo_edges, hi_edges):
        w[(min_rounds >= lo) & (min_rounds < hi)] = g
    return w * p_model + (1 - w) * p_elo


def recency(dates, anchor: str, half_life: float):
    from datetime import date as _d

    def ordn(s):
        return _d(int(s[:4]), int(s[5:7]), int(s[8:10])).toordinal()
    a = ordn(anchor)
    age = np.array([a - ordn(s) for s in dates], dtype=np.float64)
    return np.exp(-np.maximum(age, 0.0) * np.log(2.0) / half_life)


def scored(name, mid, tid, prob, y, mr, sel) -> Scored:
    """`prob` is already restricted to `sel`, in ascending row order; the rest
    of the arrays are full length."""
    order = np.argsort(mid[sel], kind="stable")
    idx = np.where(sel)[0][order]
    prob = np.asarray(prob, dtype=np.float64)
    if len(prob) != len(idx):
        raise ValueError(f"{name}: {len(prob)} probabilities for {len(idx)} rows")
    return Scored(name, tuple(int(k) for k in mid[idx]), prob[order], y[idx],
                  tid[idx], mr[idx])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--final", action="store_true")
    ap.add_argument("--force-walk", action="store_true")
    ap.add_argument("--half-life", type=float, default=900.0)
    ap.add_argument("--top-k", type=int, default=10,
                    help="keep only this many features, by absolute standardised "
                         "coefficient on the fit era; 0 keeps all of them")
    ap.add_argument("--rolling", default=None,
                    help="rolling-origin report the ship gate reads "
                         "(default .cache/rolling.json)")
    args = ap.parse_args()

    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    matches, ctx = load_inputs()
    X, y, p_elo, mr, mid, tid, dates = build_walk(params, matches, ctx,
                                                  force=args.force_walk)

    tr = dates < VAL_START
    va = (dates >= VAL_START) & (dates < VAL_END)
    te = dates >= TEST_START
    print(f"{X.shape[0]:,} rows x {X.shape[1]} features; "
          f"train {tr.sum():,} val {va.sum():,} test {te.sum():,}", flush=True)

    # Sanity: the Elo probabilities recorded by the walk must reproduce the
    # baseline's log loss. If they do not, the walk is misaligned and every
    # number below is about a different set of rounds.
    print(f"  elo from the walk: val {log_loss(p_elo[va], y[va]):.5f} "
          f"test {log_loss(p_elo[te], y[te]):.5f}", flush=True)

    # Invariant: the Elo pushed through the candidate's own scoring path must
    # reproduce the baseline. It is the cheap check that catches a row-order bug,
    # which is otherwise invisible because every array stays the right length.
    check = scored("elo_roundtrip", mid, tid, p_elo[te], y, mr, te)
    if abs(log_loss(check.prob, check.actual) - log_loss(p_elo[te], y[te])) > 1e-12:
        raise SystemExit("row alignment is wrong in the predictor scoring path")

    results = {"features": predictor.FEATURES}
    best_C, best_ll = None, float("inf")
    w_tr = recency(dates[tr], VAL_START, args.half_life)
    for C in (0.0003, 0.001, 0.003, 0.01, 0.03, 0.1, 0.3, 1.0):
        mean, scale, clf = fit(X[tr], y[tr], w_tr, C)
        ll = log_loss(apply(mean, scale, clf, X[va]), y[va])
        print(f"  C={C}: val {ll:.5f}", flush=True)
        if ll < best_ll:
            best_C, best_ll = C, ll
    results["val_C"] = best_C
    results["val_log_loss_model"] = best_ll

    # The size rule from docs/MODELING.md, fixed before the folds were run: if a
    # ten-feature model reaches 80% or more of the full model's gain on the
    # rolling folds and passes the same criterion, the smaller one ships. The
    # ten are chosen by absolute standardised coefficient on the FIT era only.
    mean0, scale0, clf0 = fit(X[tr], y[tr], w_tr, best_C)
    cols = list(range(X.shape[1]))
    if args.top_k:
        cols = sorted(int(i) for i in np.argsort(-np.abs(clf0.coef_[0]))[:args.top_k])
        print(f"  top {args.top_k} features: "
              f"{[predictor.FEATURES[i] for i in cols]}", flush=True)
    X = X[:, cols]
    results["columns"] = cols
    results["feature_names"] = [predictor.FEATURES[i] for i in cols]

    mean, scale, clf = fit(X[tr], y[tr], w_tr, best_C)
    p_va = apply(mean, scale, clf, X[va])
    gate = fit_gate(p_va, p_elo[va], y[va], mr[va], predictor.GATE_EDGES)
    p_va_gated = apply_gate(gate, predictor.GATE_EDGES, p_va, p_elo[va], mr[va])
    results["gate"] = gate
    results["val_log_loss_gated"] = log_loss(p_va_gated, y[va])
    print(f"  gate {gate}: val {results['val_log_loss_gated']:.5f}", flush=True)
    save_scored(scored("predictor_val", mid, tid, p_va_gated, y, mr, va))

    # Refit on everything before the test boundary, then score once.
    fit_mask = tr | va
    w_fit = recency(dates[fit_mask], TEST_START, args.half_life)
    t0 = time.perf_counter()
    mean, scale, clf = fit(X[fit_mask], y[fit_mask], w_fit, best_C)
    results["fit_seconds"] = time.perf_counter() - t0
    p_te = apply(mean, scale, clf, X[te])
    p_te_gated = apply_gate(gate, predictor.GATE_EDGES, p_te, p_elo[te], mr[te])

    s_model = scored("predictor_model_test", mid, tid, p_te, y, mr, te)
    s = scored("predictor_test", mid, tid, p_te_gated, y, mr, te)
    save_scored(s_model)
    save_scored(s)
    results["test_model"] = summarise(s_model.prob, s_model.actual)
    results["test"] = summarise(s.prob, s.actual)
    results["test_by_experience"] = by_experience(s)
    results["test_reliability"] = reliability(s.prob, s.actual)
    print(f"predictor test: {results['test']}", flush=True)

    model = predictor.Predictor(
        features=results["feature_names"], columns=cols,
        mean=[float(v) for v in mean],
        scale=[float(v) for v in scale], coef=[float(v) for v in clf.coef_[0]],
        intercept=float(clf.intercept_[0]), gate_edges=list(predictor.GATE_EDGES),
        gate=[float(g) for g in gate], partner_alpha=float(params.partner_alpha),
        side_adv=float(params.side_adv))
    results["model"] = model.to_json()
    print("coefficients, largest first (standardised units):")
    for name, c in sorted(zip(predictor.FEATURES, clf.coef_[0]),
                          key=lambda kv: -abs(kv[1])):
        print(f"  {name:16s} {c:+.4f}")

    (cache_dir() / "predictor_fit.json").write_text(
        json.dumps(results, indent=2, sort_keys=True, default=float) + "\n")

    if args.final:
        # The ship gate. A model may not be written out on the strength of one
        # test era, however good that era looks: the rolling-origin report has
        # to clear the criterion in docs/MODELING.md first. Refusing here rather
        # than warning is deliberate - a warning in a log is not a gate.
        rolling_path = Path(args.rolling or (cache_dir() / "rolling.json"))
        if not rolling_path.exists():
            raise SystemExit(
                f"refusing to write data/predictor.json: no rolling-origin report at "
                f"{rolling_path}. Run tools/rolling_eval.py first.")
        report = json.loads(rolling_path.read_text())
        # Judge the shape that is about to be written, not a bigger one that
        # happens to be in the same report.
        variant = "top10" if args.top_k == 10 else "predictor"
        passed, reason = predictor.rolling_gate(report, variant=variant)
        print(f"rolling-origin gate: {'PASS' if passed else 'FAIL'} - {reason}",
              flush=True)
        if not passed:
            raise SystemExit("refusing to write data/predictor.json: " + reason)
        results["rolling_gate"] = {"passed": passed, "reason": reason,
                                   "report": str(rolling_path)}

        # What ships is refitted on EVERY round, which is what a deployment does
        # and is a different model from the one the table above reports. The
        # specification is identical, only the training window differs, and the
        # frozen pre-test fit is what the published numbers describe. Both are
        # kept, and `trained_through` says which is which.
        # numpy will not reduce a unicode array with max(), so the anchor comes
        # from a plain sorted comparison on the ISO strings.
        anchor = max(str(d) for d in dates)
        w_all = recency(dates, anchor, args.half_life)
        mean, scale, clf = fit(X, y, w_all, best_C)
        shipped = predictor.Predictor(
            features=results["feature_names"], columns=cols,
            mean=[float(v) for v in mean],
            scale=[float(v) for v in scale], coef=[float(v) for v in clf.coef_[0]],
            intercept=float(clf.intercept_[0]),
            gate_edges=list(predictor.GATE_EDGES), gate=[float(g) for g in gate],
            partner_alpha=float(params.partner_alpha),
            side_adv=float(params.side_adv))
        payload = shipped.to_json()
        payload["trained_through"] = anchor
        payload["measured_test_log_loss"] = results["test"]["log_loss"]
        payload["rolling_gate"] = reason
        out = DATA / "predictor.json"
        out.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")
        print(f"wrote {out} (trained through {payload['trained_through']})")

        # The evidence travels with the model. A fitted file whose rolling
        # report is only quoted in a commit message is a claim; one that ships
        # its report can be re-checked by anything that loads it, which is what
        # `tests/test_predictor.py` does.
        ev = DATA / "predictor_rolling.json"
        ev.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n")
        print(f"wrote {ev}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
