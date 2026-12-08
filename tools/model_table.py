"""Assemble the candidate table: one row per model, aligned, with bootstrap CIs.

Reads whatever `.cache/scored_*.npz` files exist, so it can be run at any point
during a sweep and will simply show fewer rows. Every model is aligned to the
rounds every other model also scored before anything is compared, and the
baseline it is differenced against is named on the command line so the choice
is never implicit.

    python tools/model_table.py --baseline elo_retuned --era test
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tools.model_baseline import load as load_scored
from tools.model_protocol import (GATE_MIN_DELTA, align, bootstrap_delta,
                                  by_experience, cache_dir, reliability,
                                  summarise)


def available(era: str) -> list[str]:
    names = []
    for p in sorted(cache_dir().glob("scored_*.npz")):
        stem = p.stem[len("scored_"):]
        if stem.endswith(f"_{era}"):
            names.append(stem)
    return names


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--era", default="test", choices=("val", "test"))
    ap.add_argument("--baseline", default="elo_retuned")
    ap.add_argument("--boot", type=int, default=2000)
    ap.add_argument("--json", default=None)
    args = ap.parse_args()

    names = available(args.era)
    base_name = f"{args.baseline}_{args.era}"
    if base_name not in names:
        raise SystemExit(f"baseline {base_name} not scored yet; have {names}")
    names = [base_name] + [n for n in names if n != base_name]

    scored = align([load_scored(n) for n in names])
    base = scored[0]
    fits = {}
    for path in cache_dir().glob("*.json"):
        try:
            fits[path.stem] = json.loads(path.read_text())
        except (ValueError, OSError):
            continue

    rows = []
    print(f"{'model':28s} {'n':>7s} {'logloss':>9s} {'brier':>8s} {'acc':>7s} "
          f"{'ece':>7s}  delta vs {args.baseline}")
    for s in scored:
        m = summarise(s.prob, s.actual)
        ci = bootstrap_delta(s.prob, base.prob, s.actual, s.tourn, n_boot=args.boot)
        tag = "" if s.name == base.name else (
            "  WINS" if ci["delta"] <= -GATE_MIN_DELTA and ci["hi"] < 0 else
            "  loses" if ci["delta"] > 0 else "  not enough")
        print(f"{s.name:28s} {m['n']:7d} {m['log_loss']:9.5f} {m['brier']:8.5f} "
              f"{m['accuracy']:7.4f} {m['ece']:7.4f}  "
              f"{ci['delta']:+.5f} [{ci['lo']:+.5f}, {ci['hi']:+.5f}]{tag}")
        rows.append({"model": s.name, **m, "delta_vs_baseline": ci,
                     "by_experience": by_experience(s)})

    best = min(rows, key=lambda r: r["log_loss"])
    print(f"\nbest: {best['model']} at {best['log_loss']:.5f}")
    win = next(s for s in scored if s.name == best["model"])
    print("reliability diagram for the winner:")
    for b in reliability(win.prob, win.actual):
        print(f"  {b['bin']}  n={b['n']:6d}  predicted {b['predicted']:.4f}  "
              f"observed {b['observed']:.4f}  gap {b['observed'] - b['predicted']:+.4f}")

    out = Path(args.json) if args.json else cache_dir() / f"table_{args.era}.json"
    out.write_text(json.dumps(
        {"era": args.era, "baseline": base_name, "n_aligned": int(len(base.prob)),
         "rows": rows, "winner_reliability": reliability(win.prob, win.actual),
         "fit_metadata": fits},
        indent=2, sort_keys=True, default=float) + "\n")
    print(f"wrote {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
