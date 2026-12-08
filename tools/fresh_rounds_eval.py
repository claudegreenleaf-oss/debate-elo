"""Score the model on rounds that did not exist when anything here was chosen.

The 2026-27 tournaments added to the cache on 2026-09-17 were not in the
database while any parameter in this project was being fitted or swept, by
anyone, at any point. That makes them the only genuinely untouched evidence
available, and the whole point of scoring them separately.

There are only a few hundred of them, so the interval is wide. It is reported
wide rather than dropped: a small sample is weak evidence, not no evidence, and
the honest way to present it is with its own error bar attached.

    python tools/fresh_rounds_eval.py --cutoff 2026-08-01
"""
from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import evaluate, predictor
from npdl_elo.config import DATA
from npdl_elo.ratings import EloParams, run_elo
from tools.fit_predictor import apply, apply_gate, fit, fit_gate, recency
from tools.model_protocol import (bootstrap_delta, cache_dir, load_causal_speaks,
                                  load_inputs, log_loss, summarise)
from tools.rolling_eval import C_GRID, walk_arrays


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cutoff", default="2026-08-01",
                    help="everything before this is fitting data; everything from "
                         "it is scored")
    ap.add_argument("--val-start", default="2025-08-01",
                    help="validation era for the Elo re-tune, C and the gate")
    ap.add_argument("--samples", type=int, default=120)
    ap.add_argument("--half-life", type=float, default=900.0)
    ap.add_argument("--top-k", type=int, default=10,
                    help="score the shipped ten-feature shape; 0 uses all of them")
    args = ap.parse_args()

    matches, ctx = load_inputs()
    shipped = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    fresh = [m for m in matches if m.date[:10] >= args.cutoff]
    if not fresh:
        raise SystemExit(f"no matches on or after {args.cutoff}")
    tourns = sorted({m.tourn_id for m in fresh})
    print(f"{len(fresh):,} rated rounds from {len(tourns)} tournaments on or after "
          f"{args.cutoff}: {tourns}", flush=True)

    retuned, info, _top = evaluate.tune_elo(
        matches, args.val_start, args.cutoff, n_samples=args.samples, min_games=0,
        seed=11, ctx=ctx, base=shipped)
    print(f"Elo re-tune on {args.val_start}..{args.cutoff}: "
          f"val {info['val_log_loss']:.5f}", flush=True)

    X, y, p_elo, mr, mid, tid, dates, _seasons = walk_arrays(
        matches, retuned, ctx, load_causal_speaks(matches))
    tr = dates < args.val_start
    va = (dates >= args.val_start) & (dates < args.cutoff)
    new = dates >= args.cutoff

    _s, preds = run_elo(matches, shipped, predict_from=args.cutoff, **ctx)
    lut = {p.match.match_id: p.expected for p in preds}
    p_shipped = np.array([lut[int(k)] for k in mid[new]], dtype=np.float64)

    w_tr = recency(dates[tr], args.val_start, args.half_life)
    best_C, best_ll = None, float("inf")
    for C in C_GRID:
        mean, scale, clf = fit(X[tr], y[tr], w_tr, C)
        ll = log_loss(apply(mean, scale, clf, X[va]), y[va])
        if ll < best_ll:
            best_C, best_ll = C, ll
    # Reduce to the shipped shape the same way `tools/fit_predictor.py` does:
    # by absolute standardised coefficient on the fit era, never on these rounds.
    mean, scale, clf = fit(X[tr], y[tr], w_tr, best_C)
    if args.top_k:
        cols = sorted(int(i) for i in np.argsort(-np.abs(clf.coef_[0]))[:args.top_k])
        X = X[:, cols]
        print(f"  top {args.top_k} features: "
              f"{[predictor.FEATURES[i] for i in cols]}", flush=True)
    mean, scale, clf = fit(X[tr], y[tr], w_tr, best_C)
    gate = fit_gate(apply(mean, scale, clf, X[va]), p_elo[va], y[va], mr[va],
                    predictor.GATE_EDGES)

    fit_mask = tr | va
    w_fit = recency(dates[fit_mask], args.cutoff, args.half_life)
    mean, scale, clf = fit(X[fit_mask], y[fit_mask], w_fit, best_C)
    p_new = apply_gate(gate, predictor.GATE_EDGES,
                       apply(mean, scale, clf, X[new]), p_elo[new], mr[new])

    ci = bootstrap_delta(p_new, p_elo[new], y[new], tid[new])
    ci_shipped = bootstrap_delta(p_new, p_shipped, y[new], tid[new])
    # With a handful of tournaments the clustered bootstrap has almost no
    # clusters to resample and its interval is close to uninformative. The
    # round-level interval is reported beside it as the OPTIMISTIC bound - it
    # assumes rounds inside a tournament are independent, which they are not -
    # so the truth is bracketed rather than represented by whichever of the two
    # suits the conclusion.
    ci_rounds = bootstrap_delta(p_new, p_elo[new], y[new],
                                np.arange(int(new.sum()), dtype=np.int64))
    out = {
        "cutoff": args.cutoff, "val_start": args.val_start,
        "n": int(new.sum()), "tournaments": tourns,
        "retuned_params": asdict(retuned),
        "C": best_C, "gate": [float(g) for g in gate],
        "elo_shipped": summarise(p_shipped, y[new]),
        "elo_retuned": summarise(p_elo[new], y[new]),
        "predictor": summarise(p_new, y[new]),
        "delta_vs_retuned": ci, "delta_vs_shipped": ci_shipped,
        "delta_vs_retuned_round_level": ci_rounds,
        "per_tournament": [
            {"tourn_id": int(t), "n": int((tid[new] == t).sum()),
             "elo_retuned": log_loss(p_elo[new][tid[new] == t], y[new][tid[new] == t]),
             "predictor": log_loss(p_new[tid[new] == t], y[new][tid[new] == t])}
            for t in tourns],
    }
    for k in ("elo_shipped", "elo_retuned", "predictor"):
        print(f"  {k:13s} {out[k]['log_loss']:.5f}  brier {out[k]['brier']:.5f}  "
              f"acc {out[k]['accuracy']:.4f}", flush=True)
    print(f"  predictor minus re-tuned Elo: {ci['delta']:+.5f} "
          f"[{ci['lo']:+.5f}, {ci['hi']:+.5f}] over {ci['clusters']} tournaments; "
          f"round level (optimistic) [{ci_rounds['lo']:+.5f}, {ci_rounds['hi']:+.5f}]")
    path = cache_dir() / "fresh_rounds.json"
    path.write_text(json.dumps(out, indent=2, sort_keys=True, default=float) + "\n")
    print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
