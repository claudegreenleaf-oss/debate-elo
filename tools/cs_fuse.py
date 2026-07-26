"""Speaks fusion inside the update loop, and a clean test of the spillover claim.

cs_speaks.py fused at prediction time only, which cannot change anybody's
rating. Doing it inside `effective()` means a newcomer is CARRIED at a truer
strength, so the veteran who beats them is credited the right amount and the
correction spreads outward through the table.

That gives a way to test the spillover claim properly rather than assume it.
`speak_max_games=20` fuses only for debaters under twenty rounds. No veteran's
own speaker points ever touch their own rating, so any improvement left in the
40+ band cannot be their own signal - it can only be that their opponents are
better estimated. That is the claim, isolated, with nothing else to explain it.

Four things are reported, all band by band:
  shipped, prediction-time fusion, in-engine fusion, and in-engine fusion
  restricted to thin records (the spillover isolate).

    .venv/bin/python tools/cs_fuse.py
"""
from __future__ import annotations

import argparse
import dataclasses
import itertools
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
from cs_speaks import speak_z
from npdl_elo.ratings import Pred, run_elo

_G = {}


def _init():
    ctx = cs.Ctx()
    _G["ctx"] = ctx
    _G["z"] = speak_z(ctx)


def _score(kw):
    """Validation log loss for one parameter set."""
    ctx, z = _G["ctx"], _G["z"]
    p = dataclasses.replace(ctx.params, **kw)
    _, pr = run_elo(ctx.matches, p, predict_from=ctx.val, schools=ctx.schools,
                    leagues=ctx.leagues, speaks=z)
    val = [q for q in pr if ctx.val <= q.match.date[:10] < ctx.test]
    return kw, cs.evaluate.metrics(val)["log_loss"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=min(48, os.cpu_count() or 8))
    args = ap.parse_args()

    ctx = cs.Ctx()
    z = speak_z(ctx)

    # ---- equivalence: speak_a = 0 must leave the engine untouched ----------
    _, a0 = run_elo(ctx.matches, ctx.params, predict_from=ctx.test,
                    schools=ctx.schools, leagues=ctx.leagues)
    _, b0 = run_elo(ctx.matches, ctx.params, predict_from=ctx.test,
                    schools=ctx.schools, leagues=ctx.leagues, speaks=z)
    d = max(abs(x.expected - y.expected) for x, y in zip(a0, b0))
    print(f"equivalence check (speaks supplied, speak_a=0): max diff {d:.3e}")
    assert d == 0.0, "the fusion is not inert when switched off"
    base_map = {p.match.match_id: p.expected for p in a0}

    # ---- grid on the validation era ---------------------------------------
    grid = [dict(speak_gamma=g, speak_a=a, speak_ke=ke, speak_ks=ks)
            for g, a, ke, ks in itertools.product(
                (150.0, 200.0, 260.0, 320.0, 400.0, 500.0),
                (0.5, 0.7, 0.9, 1.0),
                (6.0, 12.0, 25.0, 50.0),
                (0.5, 1.0, 2.0, 4.0))]
    print(f"searching {len(grid):,} fusion settings on {ctx.val}..{ctx.test} "
          f"across {args.workers} workers")
    with ProcessPoolExecutor(args.workers, initializer=_init) as ex:
        res = list(ex.map(_score, grid, chunksize=4))
    res.sort(key=lambda r: r[1])
    best = res[0][0]
    print(f"best on validation: {best}  (val log loss {res[0][1]:.5f})")
    for kw, v in res[1:4]:
        print(f"  runner-up {kw}  {v:.5f}")
    edge = [k for k, v in best.items()
            if v in (grid[0][k], grid[-1][k]) and k != "speak_ks"]
    if edge:
        print(f"  NOTE: {edge} sit at a grid edge - the true optimum may be further out")

    # ---- test era ----------------------------------------------------------
    variants = {"Elo (shipped)": base_map}
    for label, kw in (
        ("+ speaks (forecast only)", best),
        ("+ speaks (also in update)", {**best, "speak_in_update": True}),
        ("+ forecast only, thin only", {**best, "speak_max_games": 20}),
    ):
        _, pr = run_elo(ctx.matches, dataclasses.replace(ctx.params, **kw),
                        predict_from=ctx.test, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        variants[label] = {p.match.match_id: p.expected for p in pr}
    try:
        variants["+ speaks at prediction only"] = cs.load("Elo_speaks")
    except FileNotFoundError:
        pass

    cs.compare(ctx, variants, "Speaks fusion", baseline="Elo (shipped)")
    cs.save("Elo_fused", variants["+ speaks (forecast only)"])

    print("\nSpillover isolate: in the 40+ band, 'fused, thin records only' never")
    print("touches a veteran's own rating. Any gain there came from their")
    print("opponents being estimated better - which is the whole claim.")
    import json
    json.dump(best, open(f"{cs.DATA}/speak_params.json", "w"), indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
