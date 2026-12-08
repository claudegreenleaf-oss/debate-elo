"""Candidate (d): logistic pools of the rating systems.

Weights are fitted on the validation era and applied unchanged to the test era.
Pooling happens in logit space rather than by averaging probabilities, because
the average of two calibrated forecasts is underconfident by construction and a
pool should be able to sharpen as well as hedge.

Two pools are reported: the rating systems on their own, which is the question
"is there information in Glicko or TrueSkill that the Elo does not have", and
the same pool with the predictor added, which is the question "does the
predictor still need them".

    python tools/model_ensemble.py --members elo_retuned glicko ts
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.model_baseline import load as load_scored
from tools.model_baseline import save as save_scored
from tools.model_protocol import (Scored, align, cache_dir, log_loss, summarise)
from tools.model_ratings import apply_pool, fit_pool


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--members", nargs="+", required=True)
    ap.add_argument("--name", default=None)
    args = ap.parse_args()
    name = args.name or "pool_" + "_".join(args.members)

    val = align([load_scored(f"{m}_val") for m in args.members])
    test = align([load_scored(f"{m}_test") for m in args.members])

    w = fit_pool([s.prob for s in val], val[0].actual)
    p_val = apply_pool(w, [s.prob for s in val])
    p_test = apply_pool(w, [s.prob for s in test])

    out = {"members": args.members,
           "weights": {m: float(x) for m, x in zip(args.members, w[:-1])},
           "intercept": float(w[-1]),
           "val": {"log_loss": log_loss(p_val, val[0].actual),
                   "members": {m: log_loss(s.prob, s.actual)
                               for m, s in zip(args.members, val)}},
           "test": summarise(p_test, test[0].actual)}
    for era, s0, prob in (("val", val[0], p_val), ("test", test[0], p_test)):
        save_scored(Scored(f"{name}_{era}", s0.keys, prob, s0.actual, s0.tourn,
                           s0.min_games))
    print(json.dumps(out, indent=2, default=float))
    (cache_dir() / f"{name}.json").write_text(
        json.dumps(out, indent=2, sort_keys=True, default=float) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
