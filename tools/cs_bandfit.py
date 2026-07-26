"""Which parameters actually want different values in different bands?

Fitting a separate parameter set per experience band means 24 x 6 = 144 free
values against 8,755 validation matches, which would overfit spectacularly and
tell us nothing about whether the idea was right. It also adds discontinuities:
a debater's behaviour would jump at exactly 20 rounds, and we have already seen
that cost real accuracy when speak_max_games did it.

So this asks the cheaper question first. Sweep each parameter on its own and
record where the minimum lies IN EACH BAND. If every band wants the same value,
segmenting that parameter buys nothing however it is fitted. If the bands
disagree sharply, that parameter is a genuine candidate.

Worth remembering while reading the output: k_tau, speak_ke, prior_kappa and
margin_ramp are already smooth functions of experience, so disagreement there
is an argument for retuning the curve, not for replacing it with steps.

    .venv/bin/python tools/cs_bandfit.py --workers 24
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
from npdl_elo.ratings import EloParams, load_speaks, run_elo

SWEEP = {
    "k_init":          [40, 72, 100, 130, 157],
    "k_final":         [16, 26, 32, 40, 52],
    "k_tau":           [10, 22, 45, 90, 150],
    "side_adv":        [-30, -22, -15, -8, 0],
    "season_carry":    [1.0, 1.1, 1.24, 1.35],
    "elim_weight":     [0.3, 0.6, 1.02, 1.4],
    "partner_alpha":   [0.6, 0.75, 0.92, 0.98],
    "mismatch_damp":   [0.0, 0.36, 1.0, 2.0],
    "motion_shrink":   [25, 90, 191],
    "prior_kappa":     [0.0, 6.0, 18.0, 32.0],
    "margin_weight":   [0.0, 0.2, 0.5, 0.8, 0.98],
    "margin_ramp":     [0.0, 8.0, 16.0, 40.0],
    "time_k":          [0.0, 0.15, 0.31, 0.5],
    "home_league_adj": [0.0, 20.0, 43.0, 80.0],
    "speak_gamma":     [90, 140, 180, 260, 350],
    "speak_a":         [0.4, 0.7, 0.9, 1.0],
    "speak_ke":        [8, 15, 22, 40, 70],
    "speak_ks":        [0.5, 1.4, 3.0, 6.0],
    "partner_split":   [0.0, 0.07, 0.15, 0.25],
}
_G = {}


def _init():
    _G["ctx"] = cs.Ctx()
    _G["z"] = load_speaks(_G["ctx"].conn)
    _G["base"] = json.load(open(f"{cs.DATA}/elo_params_retuned_banded.json"))
    _G["base"]["monotone_result"] = True


def _run(job):
    key, val = job
    ctx, z = _G["ctx"], _G["z"]
    p = EloParams(**{**_G["base"], key: val})
    _, pr = run_elo(ctx.matches, p, predict_from=ctx.val, schools=ctx.schools,
                    leagues=ctx.leagues, speaks=z)
    sel = [q for q in pr if ctx.val <= q.match.date[:10] < ctx.test]
    return key, val, [s["log_loss"] if s else float("nan")
                      for s in cs.band_stats(sel)]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=24)
    args = ap.parse_args()

    jobs = [(k, v) for k, vs in SWEEP.items() for v in vs]
    print(f"{len(jobs)} single-parameter fits on the validation era, "
          f"{args.workers} workers\n")
    with ProcessPoolExecutor(args.workers, initializer=_init) as ex:
        res = list(ex.map(_run, jobs, chunksize=1))

    by = {}
    for key, val, bands in res:
        by.setdefault(key, []).append((val, bands))

    labels = [cs.band_label(b) for b in cs.BANDS]
    print(f"  {'parameter':<18}" + "".join(f"{l:>10}" for l in labels)
          + f"{'spread':>9}")
    print("  " + "-" * (18 + 10 * len(labels) + 9))
    rows = []
    for key, entries in by.items():
        entries.sort()
        best, ref = [], None
        for bi in range(len(cs.BANDS)):
            vals = [(b[bi], v) for v, b in entries if not np.isnan(b[bi])]
            best.append(min(vals)[1] if vals else float("nan"))
        # How much does the best-per-band choice beat one value everywhere?
        # Measured as the loss a band takes when forced onto the median choice.
        pooled = sorted(best)[len(best) // 2]
        gap = 0.0
        for bi in range(len(cs.BANDS)):
            d = {v: b[bi] for v, b in entries}
            if pooled in d and best[bi] in d and not np.isnan(d[pooled]):
                gap += d[pooled] - d[best[bi]]
        rows.append((gap, key, best))
    rows.sort(reverse=True)
    for gap, key, best in rows:
        cells = "".join(f"{v:>10.4g}" for v in best)
        print(f"  {key:<18}{cells}{gap:>9.4f}")

    print("\n  Each cell is the value that band would pick if it could choose")
    print("  alone. 'spread' is the total validation log loss the bands give up")
    print("  by being forced onto one shared value - the ceiling on what")
    print("  segmenting that parameter could ever recover, before any")
    print("  overfitting or discontinuity cost is paid back.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
