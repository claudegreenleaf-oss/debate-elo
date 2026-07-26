"""Optimise for predicting the top of the table, not the average round.

The engine's parameters were all fitted against a mean over 50,357 rounds, 82%
of which involve somebody with under twenty rounds. That is the wrong objective
if what matters is the top 200 and especially the top 50: those debaters appear
in a small minority of rounds, so they have almost no say in the number being
minimised.

This fits the same twenty-four parameters against an objective built only from
rounds involving them, weighted 60/40 toward the top 50.

Two things guard against the obvious danger of fitting a narrow subset:

  fixed membership   the top 50 and top 200 are taken once from the
                     pre-session engine and frozen. If membership were
                     recomputed per candidate, each would be scored on the
                     field it already agrees with.
  window holdout     the objective only ever sees the EARLIER rolling windows.
                     The later windows are never touched during fitting and
                     are what the result is reported on. A gain that does not
                     survive them is fitting noise, which is how the last
                     several candidates were caught.

    .venv/bin/python tools/cs_topfit.py --restarts 4 --steps 40
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
from cs_top import REFERENCE
from cs_tune import BOUNDS, KEYS, to_theta, to_x
from npdl_elo.ratings import EloParams, load_speaks, run_elo

_G = {}


def _init(n_fit=6):
    ctx = cs.Ctx()
    _G["ctx"] = ctx
    _G["z"] = load_speaks(ctx.conn)
    _G["live"] = json.load(open(f"{cs.DATA}/elo_params.json"))
    st, _ = run_elo(ctx.matches, EloParams(**REFERENCE), schools=ctx.schools,
                    leagues=ctx.leagues)
    elig = sorted([p for p, n in st.games.items() if n >= 20],
                  key=lambda p: -st.rating[p])
    _G["t50"], _G["t200"] = set(elig[:50]), set(elig[:200])
    d = sorted({m.date[:10] for m in ctx.matches if m.date})
    cuts = [d[int(len(d) * f)] for f in np.arange(0.45, 0.96, 0.05)]
    _G["fit"], _G["hold"] = cuts[:n_fit], cuts[n_fit:]


def _windows(P, cuts):
    """Accuracy on top-50 and top-200 rounds, averaged over the given windows.

    One engine pass covers every window: predictions from the earliest cut
    onward are simply sliced, rather than re-running per window.
    """
    ctx, z = _G["ctx"], _G["z"]
    _, pr = run_elo(ctx.matches, P, predict_from=cuts[0], schools=ctx.schools,
                    leagues=ctx.leagues, speaks=z)
    a50, a200 = [], []
    for cut in cuts:
        y, m0 = int(cut[:4]), int(cut[5:7]) + 6
        end = f"{y + (m0 - 1) // 12}-{(m0 - 1) % 12 + 1:02d}-01"
        sel = [q for q in pr if cut <= q.match.date[:10] < end]
        for grp, out in ((_G["t50"], a50), (_G["t200"], a200)):
            v = [q for q in sel
                 if any(p in grp for p in q.match.gov + q.match.opp)]
            st = cs.evaluate.metrics(v)
            if st.get("n", 0) >= 60:
                out.append(st["accuracy"])
    return (float(np.mean(a50)) if a50 else float("nan"),
            float(np.mean(a200)) if a200 else float("nan"))


def _eval(theta):
    base = dict(_G["live"])
    base.update(to_x(theta))
    try:
        a50, a200 = _windows(EloParams(**base), _G["fit"])
    except Exception:
        return 9.9
    if math.isnan(a50) or math.isnan(a200):
        return 9.9
    return -(0.6 * a50 + 0.4 * a200)      # minimised, so negate


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--restarts", type=int, default=4)
    ap.add_argument("--steps", type=int, default=40)
    ap.add_argument("--workers", type=int, default=96)
    ap.add_argument("--lr", type=float, default=0.20)
    ap.add_argument("--h", type=float, default=0.15)
    args = ap.parse_args()

    _init()
    live = EloParams(**_G["live"])
    n = len(KEYS)
    rng = np.random.default_rng(0)
    starts = [to_theta(_G["live"])]
    while len(starts) < args.restarts:
        starts.append(to_theta(_G["live"]) + rng.normal(0.0, 0.7, n))
    TH = np.array(starts)
    R = len(TH)
    m = np.zeros_like(TH); v = np.zeros_like(TH)
    best = [(9.9, None)] * R

    print(f"fitting {n} parameters on {len(_G['fit'])} windows, holding back "
          f"{len(_G['hold'])}\nobjective: 0.6 x top-50 accuracy + 0.4 x top-200")
    with ProcessPoolExecutor(args.workers, initializer=_init) as ex:
        for step in range(1, args.steps + 1):
            batch = []
            for r in range(R):
                batch.append(TH[r])
                for j in range(n):
                    for s in (+1, -1):
                        d = np.zeros(n); d[j] = s * args.h
                        batch.append(TH[r] + d)
            vals = list(ex.map(_eval, batch, chunksize=2))
            per = 1 + 2 * n
            for r in range(R):
                blk = vals[r * per:(r + 1) * per]
                if blk[0] < best[r][0]:
                    best[r] = (blk[0], TH[r].copy())
                g = np.array([(blk[1 + 2 * j] - blk[2 + 2 * j]) / (2 * args.h)
                              for j in range(n)])
                m[r] = 0.9 * m[r] + 0.1 * g
                v[r] = 0.999 * v[r] + 0.001 * g * g
                TH[r] -= args.lr * (m[r] / (1 - 0.9 ** step)) / (
                    np.sqrt(v[r] / (1 - 0.999 ** step)) + 1e-8)
                TH[r] = np.clip(TH[r], -6.0, 6.0)
            if step % 5 == 0 or step == 1:
                print(f"  step {step:>3}  best fit objective "
                      f"{-min(b[0] for b in best):.4f}", flush=True)

    best.sort(key=lambda b: b[0])
    tuned = dict(_G["live"]); tuned.update(to_x(best[0][1]))
    print("\nwhat moved:")
    for k in KEYS:
        if abs(_G["live"].get(k, 0) - tuned[k]) > 1e-6:
            print(f"  {k:<20}{_G['live'].get(k, 0):>10.3f} -> {tuned[k]:>10.3f}")

    print(f"\n{'':<22}{'top-50':>10}{'top-200':>10}   (accuracy)")
    for label, P in (("live", live), ("fitted for the top", EloParams(**tuned))):
        f50, f200 = _windows(P, _G["fit"])
        h50, h200 = _windows(P, _G["hold"])
        print(f"  {label + ', fit windows':<20}{100*f50:>9.2f}%{100*f200:>9.2f}%")
        print(f"  {label + ', HELD OUT':<20}{100*h50:>9.2f}%{100*h200:>9.2f}%")
    json.dump(tuned, open(f"{cs.DATA}/elo_params_top.json", "w"), indent=1)
    print(f"\nwritten to {cs.DATA}/elo_params_top.json (not adopted here)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
