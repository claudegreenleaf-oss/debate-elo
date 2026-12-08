"""Calibrate the predictor's conformal set and probability band, and measure them.

Calibration is on the validation era, coverage is measured once on the test era,
so the reported coverage is out of sample in the same sense every other number
in `docs/MODELING.md` is.

    python tools/fit_conformal_pred.py --alpha 0.1 --final
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import conformal
from npdl_elo.config import DATA
from tools.model_baseline import load as load_scored
from tools.model_protocol import cache_dir


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--alpha", type=float, default=0.1)
    ap.add_argument("--final", action="store_true",
                    help="write data/predictor_conformal.json")
    args = ap.parse_args()

    cal = load_scored("predictor_val")
    test = load_scored("predictor_test")

    ps = conformal.calibrate_prediction_set(cal.prob, cal.actual, cal.min_games,
                                            alpha=args.alpha)
    band = conformal.calibrate_probability_band(cal.prob, cal.actual, cal.min_games,
                                                cal.tourn, alpha=args.alpha)

    cov = conformal.prediction_set_coverage(ps, test.prob, test.actual, test.min_games)
    bcov = conformal.probability_band_coverage(band, test.prob, test.actual,
                                               test.min_games, test.tourn)
    print(f"prediction set, alpha {args.alpha}: coverage {cov['coverage']:.4f} "
          f"against a target of {cov['target']:.2f}, "
          f"mean set size {cov['mean_set_size']:.3f} on {cov['n']:,} rounds")
    for k, v in cov["by_bucket"].items():
        print(f"  prior rounds {k:9s} n={v['n']:6d}  coverage {v['coverage']:.4f}  "
              f"mean size {v['mean_set_size']:.3f}")
    print(f"probability band, alpha {args.alpha}: {bcov['inside']}/{bcov['cells']} "
          f"cells inside, fallback half-width {band.fallback:.4f}")

    out = {"alpha": args.alpha, "prediction_set": ps.to_json(),
           "probability_band": band.to_json(),
           "prediction_set_coverage": cov, "probability_band_coverage": bcov}
    (cache_dir() / "predictor_conformal.json").write_text(
        json.dumps(out, indent=2, sort_keys=True, default=float) + "\n")
    if args.final:
        path = DATA / "predictor_conformal.json"
        path.write_text(json.dumps(
            {"alpha": args.alpha, "prediction_set": ps.to_json(),
             "probability_band": band.to_json()},
            indent=2, sort_keys=True, default=float) + "\n")
        print(f"wrote {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
