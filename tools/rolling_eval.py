"""Rolling-origin evaluation: refit everything, per fold, and see if the gain holds.

One fixed test era is not enough evidence for a 39-coefficient model, and the
era from 2025-01-26 has been this project's yardstick for weeks, so it is not
untouched in the way a holdout is meant to be. This script holds out each of the
seasons 2022 to 2025 in turn and refits **everything** strictly on data before
that fold's first match:

- the Elo hyperparameters, re-tuned on the previous season;
- the feature matrix, rebuilt from that fold's own Elo parameters;
- the standardisation means and scales;
- the regularisation strength and the gate weights;
- the conformal calibration.

Nothing is carried between folds. A fold that reused any of them would be
scoring a model that had already seen its own future.

Also run here, on the same folds and under the same rules:

- **top-10**: the ten features with the largest absolute standardised
  coefficient in that fold's own fit era, refitted from scratch on those ten.
  The selection never sees the fold.
- **elo_sos**: the smallest thing that could work, the rating gap plus strength
  of schedule.
- **a leakage check**: the feature rows for every match before the fold must be
  bit-identical whether or not the fold's matches are in the input at all.

    python tools/rolling_eval.py --samples 120

Writes `.cache/rolling.json`, which is what the ship gate in
`tools/fit_predictor.py --final` reads.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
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

C_GRID = (0.0003, 0.001, 0.003, 0.01, 0.03, 0.1, 0.3, 1.0)
TOP_K = 10


def walk_arrays(matches, params, ctx, feature_speaks=None):
    """Run the causal walk once and return it as aligned arrays."""
    rows, meta, _states, _schools = predictor.walk(
        matches, params, ctx["schools"], speaks=ctx["speaks"], leagues=ctx["leagues"],
        feature_speaks=feature_speaks)
    return (np.asarray(rows, dtype=np.float64),
            np.array([m["y"] for m in meta], dtype=np.float64),
            np.array([m["p_elo"] for m in meta], dtype=np.float64),
            np.array([m["min_rounds"] for m in meta], dtype=np.int64),
            np.array([m["match_id"] for m in meta], dtype=np.int64),
            np.array([m["tourn_id"] for m in meta], dtype=np.int64),
            np.array([m["date"] for m in meta], dtype="U10"),
            np.array([m["season"] for m in meta], dtype=np.int64))


def elo_probs(matches, params, ctx, predict_from: str):
    """The engine's own forecasts, keyed by match id."""
    _state, preds = run_elo(matches, params, predict_from=predict_from, **ctx)
    return {p.match.match_id: p.expected for p in preds}


def fit_predict(X, y, dates, tr, va, fold, p_elo, mr, val_start, anchor, half_life,
                cols=None):
    """Select on the validation era, refit on the fit era, score the fold.

    ``cols`` restricts the feature set; the standardisation is recomputed on the
    restricted matrix so a reduced model is not carrying the full model's scales.
    ``val_start`` is passed in rather than derived from `dates[va]`, because
    numpy will not reduce a unicode array and `min()` on one raises.
    """
    Xc = X if cols is None else X[:, cols]
    fit_mask = tr | va
    w_tr = recency(dates[tr], val_start, half_life)
    best_C, best_ll = None, float("inf")
    for C in C_GRID:
        mean, scale, clf = fit(Xc[tr], y[tr], w_tr, C)
        ll = log_loss(apply(mean, scale, clf, Xc[va]), y[va])
        if ll < best_ll:
            best_C, best_ll = C, ll
    mean, scale, clf = fit(Xc[tr], y[tr], w_tr, best_C)
    gate = fit_gate(apply(mean, scale, clf, Xc[va]), p_elo[va], y[va], mr[va],
                    predictor.GATE_EDGES)

    w_fit = recency(dates[fit_mask], anchor, half_life)
    mean, scale, clf = fit(Xc[fit_mask], y[fit_mask], w_fit, best_C)
    p_model = apply(mean, scale, clf, Xc[fold])
    p_out = apply_gate(gate, predictor.GATE_EDGES, p_model, p_elo[fold], mr[fold])
    return {"prob": p_out, "raw": p_model, "C": best_C, "gate": gate,
            "val_log_loss": best_ll, "coef": clf.coef_[0], "mean": mean,
            "scale": scale}


def leakage_check(matches, params, ctx, fold_start: str, feature_speaks=None) -> dict:
    """Rebuild the walk with the fold and everything after it deleted.

    If a single feature of a single earlier match moves, something in the walk
    is reading forward. This is the mechanical version of the audit table in
    docs/MODELING.md, and it covers the whole feature vector at once rather than
    one feature at a time.
    """
    before = [m for m in matches if m.date[:10] < fold_start]
    # The truncated run rebuilds its OWN causal speaks table from the truncated
    # match list, so the check covers the speaker-point standardisation too
    # rather than handing both runs the same precomputed numbers.
    from npdl_elo import db as _db
    from npdl_elo.config import DATA as _DATA
    speaks_before = predictor.load_causal_speaks(
        _db.connect(str(_DATA / "npdl.sqlite")), before)
    Xa, _y, pa, _mr, ida, _t, _d, _s = walk_arrays(matches, params, ctx, feature_speaks)
    Xb, _y, pb, _mr, idb, _t, _d, _s = walk_arrays(before, params, ctx, speaks_before)
    keep = np.isin(ida, idb)
    if int(keep.sum()) != len(idb):
        raise ValueError("truncating the match list changed which matches are rated")
    order_a = np.argsort(ida[keep], kind="stable")
    order_b = np.argsort(idb, kind="stable")
    Xa_s = Xa[keep][order_a]
    Xb_s = Xb[order_b]
    worst = float(np.max(np.abs(Xa_s - Xb_s))) if len(Xb_s) else 0.0
    worst_elo = float(np.max(np.abs(pa[keep][order_a] - pb[order_b]))) if len(Xb_s) else 0.0
    return {"rows_compared": int(len(Xb_s)), "worst_feature_difference": worst,
            "worst_elo_difference": worst_elo, "clean": worst == 0.0 and worst_elo == 0.0}


def run_fold(season: int, matches, ctx, shipped: EloParams, samples: int,
             half_life: float, do_leakage: bool, feature_speaks=None) -> dict:
    fold_dates = sorted(m.date[:10] for m in matches if m.season == season)
    if not fold_dates:
        raise SystemExit(f"season {season} has no matches")
    fold_start = fold_dates[0]
    val_dates = sorted(m.date[:10] for m in matches if m.season == season - 1)
    if not val_dates:
        raise SystemExit(f"season {season - 1} has no matches to validate on")
    val_start = val_dates[0]
    print(f"\n=== fold {season}: validate {val_start}..{fold_start}, "
          f"score {fold_start}.. ({len(fold_dates):,} matches) ===", flush=True)

    # The re-tune is the expensive part of a fold by an order of magnitude, and
    # it depends on nothing but the season and the sample count, so it is cached.
    # Without this, any bug downstream of it costs the whole sweep again.
    tune_cache = cache_dir() / f"retune_{season}_{samples}.json"
    if tune_cache.exists():
        cached = json.loads(tune_cache.read_text())
        retuned = EloParams(**cached["params"])
        print(f"  Elo re-tune: val {cached['val_log_loss']:.5f} (cached)", flush=True)
        info = {"val_log_loss": cached["val_log_loss"], "configs": cached["configs"]}
    else:
        t0 = time.perf_counter()
        retuned, info, _top = evaluate.tune_elo(
            matches, val_start, fold_start, n_samples=samples, min_games=0, seed=11,
            ctx=ctx, base=shipped)
        print(f"  Elo re-tune: val {info['val_log_loss']:.5f} over {info['configs']} "
              f"configs in {(time.perf_counter() - t0) / 60:.1f} min", flush=True)
        tune_cache.write_text(json.dumps(
            {"params": asdict(retuned), "val_log_loss": info["val_log_loss"],
             "configs": info["configs"]}, indent=2, sort_keys=True) + "\n")

    X, y, p_elo, mr, mid, tid, dates, seasons = walk_arrays(
        matches, retuned, ctx, feature_speaks)
    tr = dates < val_start
    va = (dates >= val_start) & (dates < fold_start)
    fold = seasons == season
    if not (tr.sum() and va.sum() and fold.sum()):
        raise SystemExit(f"fold {season} has an empty era")

    shipped_p = elo_probs(matches, shipped, ctx, fold_start)
    p_shipped = np.array([shipped_p[int(k)] for k in mid[fold]], dtype=np.float64)

    out: dict = {
        "season": season, "fold_start": fold_start, "val_start": val_start,
        "retune_val_log_loss": info["val_log_loss"],
        "n": int(fold.sum()), "n_train": int(tr.sum()), "n_val": int(va.sum()),
        "tournaments": int(len(np.unique(tid[fold]))),
        "retuned_params": asdict(retuned),
        "elo_shipped": summarise(p_shipped, y[fold]),
        "elo_retuned": summarise(p_elo[fold], y[fold]),
    }

    speaks_cols = {predictor.FEATURES.index(f)
                   for f in ("speaks_gov", "speaks_opp", "speaks_diff")}
    variants = {
        "predictor": None,
        "top10": None,
        "elo_sos": [predictor.FEATURES.index(f)
                    for f in ("elo_diff", "sos_diff", "elo_mean")],
        # The one input in the whole vector that is not strictly causal:
        # `load_speaks` standardises a speaker score inside its (event, judge)
        # cell using every ballot that judge ever cast, including ones after the
        # round being scored. The z of a past round therefore borrows a little
        # future. This variant deletes the three features that carry it, so the
        # size of the problem is measured rather than argued about.
        "no_speaks": [i for i in range(len(predictor.FEATURES))
                      if i not in speaks_cols],
    }

    full = fit_predict(X, y, dates, tr, va, fold, p_elo, mr, val_start, fold_start,
                       half_life)
    order = np.argsort(-np.abs(full["coef"]))[:TOP_K]
    variants["top10"] = sorted(int(i) for i in order)
    out["top10_features"] = [predictor.FEATURES[i] for i in variants["top10"]]

    for name, cols in variants.items():
        res = full if name == "predictor" else fit_predict(
            X, y, dates, tr, va, fold, p_elo, mr, val_start, fold_start, half_life,
            cols=cols)
        ci = bootstrap_delta(res["prob"], p_elo[fold], y[fold], tid[fold])
        out[name] = {**summarise(res["prob"], y[fold]), "C": res["C"],
                     "gate": [float(g) for g in res["gate"]],
                     "val_log_loss": res["val_log_loss"],
                     "delta": ci["delta"], "lo": ci["lo"], "hi": ci["hi"],
                     "clusters": ci["clusters"]}
        print(f"  {name:10s} fold {out[name]['log_loss']:.5f}  "
              f"delta {ci['delta']:+.5f} [{ci['lo']:+.5f}, {ci['hi']:+.5f}]", flush=True)

    # The gate reads the top-level delta, so the predictor's is promoted.
    out["delta"] = out["predictor"]["delta"]
    out["lo"] = out["predictor"]["lo"]
    out["hi"] = out["predictor"]["hi"]

    if do_leakage:
        out["leakage"] = leakage_check(matches, retuned, ctx, fold_start,
                                       feature_speaks)
        print(f"  leakage check: {out['leakage']}", flush=True)
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=120,
                    help="Elo re-tune configurations per fold")
    ap.add_argument("--half-life", type=float, default=900.0)
    ap.add_argument("--folds", type=int, nargs="+", default=list(predictor.ROLLING_FOLDS))
    ap.add_argument("--leakage-on", type=int, default=None,
                    help="season to run the truncation leakage check on "
                         "(default: the first fold; it doubles that fold's cost)")
    ap.add_argument("--out", default=None)
    ap.add_argument("--merge", nargs="+", default=None,
                    help="combine per-fold reports written by parallel runs and "
                         "apply the gate to the whole set")
    args = ap.parse_args()

    if args.merge:
        folds = []
        for path in sorted(args.merge):
            folds.extend(json.loads(Path(path).read_text())["folds"])
        folds.sort(key=lambda f: f["season"])
        return _finish(folds, args)

    matches, ctx = load_inputs()
    speaks = load_causal_speaks(matches)
    shipped = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    leak_on = args.leakage_on if args.leakage_on is not None else args.folds[0]

    folds = [run_fold(s, matches, ctx, shipped, args.samples, args.half_life,
                      do_leakage=(s == leak_on), feature_speaks=speaks)
             for s in sorted(args.folds)]
    return _finish(folds, args)


def _finish(folds: list[dict], args) -> int:
    """Apply the gate and the size rule to a complete set of folds.

    Separate from the run so that folds computed in parallel and merged are
    judged by exactly the same code as folds computed in one pass.
    """
    def gain(key):
        return float(np.mean([-f[key]["delta"] for f in folds]))

    mean_gain = gain("predictor")
    top10_gain = gain("top10")
    report = {
        "folds": folds,
        "mean_gain": {k: gain(k) for k in
                      ("predictor", "top10", "elo_sos", "no_speaks")},
        "top10_share_of_gain": top10_gain / mean_gain if mean_gain else float("nan"),
        "size_rule": predictor.ROLLING_SIZE_RULE,
        "samples_per_fold": args.samples,
    }
    passed, reason = predictor.rolling_gate(report)
    report["gate"] = {"passed": passed, "reason": reason}

    top10_report = {"folds": [{"season": f["season"], **f["top10"]} for f in folds]}
    t_passed, t_reason = predictor.rolling_gate(top10_report)
    report["top10_gate"] = {"passed": t_passed, "reason": t_reason}
    report["size_rule_selects_top10"] = bool(
        t_passed and mean_gain > 0
        and top10_gain / mean_gain >= predictor.ROLLING_SIZE_RULE)

    out = Path(args.out) if args.out else cache_dir() / "rolling.json"
    out.write_text(json.dumps(report, indent=2, sort_keys=True, default=float) + "\n")
    print(f"\ngate: {'PASS' if passed else 'FAIL'} - {reason}")
    print("mean gain: " + ", ".join(f"{k} {v:+.5f}"
                                    for k, v in report["mean_gain"].items())
          + f" (top10 is {report['top10_share_of_gain']:.1%} of the predictor's)")
    print(f"size rule selects the ten-feature model: {report['size_rule_selects_top10']}")
    print(f"wrote {out}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
