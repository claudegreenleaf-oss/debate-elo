"""The two Elo baselines every candidate is measured against.

There are two of them on purpose. The README records that the shipped
parameters had `k_init` and the rating-linked K damping swept on the test era
before it was frozen, so scoring a new model against the shipped row would give
the new model a handicap the baseline never had to carry. The honest comparison
is against an Elo whose parameters were chosen on the validation era and then
left alone, so both are reported:

- **shipped**: `data/elo_params.json` exactly as it is served.
- **retuned**: the same engine, parameters chosen by `evaluate.tune_elo` on the
  validation era only, scored once on the test era.

Both write their per-round probabilities to `.cache/` so candidates can be
compared against them without rerunning anything.

    python tools/model_baseline.py --samples 400
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import evaluate
from npdl_elo.config import DATA
from npdl_elo.ratings import EloParams, run_elo
from tools.model_protocol import (MIN_GAMES, TEST_START, VAL_END, VAL_START,
                                  Scored, by_experience, cache_dir,
                                  load_inputs, summarise)


def score(preds, lo: str, hi: str, name: str, min_games: int = MIN_GAMES) -> Scored:
    """Turn `run_elo` predictions into the protocol's aligned arrays.

    Sorted by match id so two models' arrays line up element for element
    regardless of the order their loops happened to produce.
    """
    sel = [p for p in preds
           if lo <= p.match.date[:10] < hi and p.min_games >= min_games]
    sel.sort(key=lambda p: p.match.match_id)
    return Scored(
        name=name,
        keys=tuple(p.match.match_id for p in sel),
        prob=np.array([p.expected for p in sel], dtype=np.float64),
        actual=np.array([p.actual for p in sel], dtype=np.float64),
        tourn=np.array([p.match.tourn_id for p in sel], dtype=np.int64),
        min_games=np.array([p.min_games for p in sel], dtype=np.int64),
    )


def save(s: Scored) -> Path:
    path = cache_dir() / f"scored_{s.name}.npz"
    np.savez(path, keys=np.array(s.keys, dtype=np.int64), prob=s.prob,
             actual=s.actual, tourn=s.tourn, min_games=s.min_games)
    return path


def load(name: str) -> Scored:
    z = np.load(cache_dir() / f"scored_{name}.npz")
    return Scored(name, tuple(int(k) for k in z["keys"]), z["prob"], z["actual"],
                  z["tourn"], z["min_games"])


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--samples", type=int, default=400,
                    help="random-search configurations for the retune")
    ap.add_argument("--skip-retune", action="store_true")
    args = ap.parse_args()

    matches, ctx = load_inputs()
    shipped = EloParams(**json.loads((DATA / "elo_params.json").read_text()))

    results: dict[str, dict] = {}

    t0 = time.perf_counter()
    _, preds = run_elo(matches, shipped, predict_from=VAL_START, **ctx)
    fit_s = time.perf_counter() - t0
    for era, lo, hi in (("val", VAL_START, VAL_END), ("test", TEST_START, "9999")):
        s = score(preds, lo, hi, f"elo_shipped_{era}")
        save(s)
        results[f"elo_shipped_{era}"] = summarise(s.prob, s.actual)
        results[f"elo_shipped_{era}_by_experience"] = by_experience(s)
        print(f"elo_shipped {era}: {results[f'elo_shipped_{era}']}", flush=True)
    results["elo_shipped_fit_seconds"] = fit_s
    results["elo_shipped_params"] = asdict(shipped)

    if not args.skip_retune:
        t0 = time.perf_counter()
        best, info, _top = evaluate.tune_elo(
            matches, VAL_START, VAL_END, n_samples=args.samples,
            min_games=MIN_GAMES, seed=11, ctx=ctx, base=shipped)
        tune_s = time.perf_counter() - t0
        print(f"retune: {info} in {tune_s / 60:.1f} min", flush=True)
        _, preds = run_elo(matches, best, predict_from=VAL_START, **ctx)
        for era, lo, hi in (("val", VAL_START, VAL_END), ("test", TEST_START, "9999")):
            s = score(preds, lo, hi, f"elo_retuned_{era}")
            save(s)
            results[f"elo_retuned_{era}"] = summarise(s.prob, s.actual)
            results[f"elo_retuned_{era}_by_experience"] = by_experience(s)
            print(f"elo_retuned {era}: {results[f'elo_retuned_{era}']}", flush=True)
        results["elo_retuned_fit_seconds"] = tune_s
        results["elo_retuned_params"] = asdict(best)
        (cache_dir() / "elo_retuned_params.json").write_text(
            json.dumps(asdict(best), indent=2, sort_keys=True) + "\n")

    out = cache_dir() / "baseline.json"
    out.write_text(json.dumps(results, indent=2, sort_keys=True) + "\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
