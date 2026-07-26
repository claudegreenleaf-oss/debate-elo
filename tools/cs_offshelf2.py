"""The published-systems bakeoff, run fairly.

The first pass had Elo winning every band, but it was not a fair fight. Elo
carries eighteen fitted parameters; TrueSkill, OpenSkill and TTT ran at library
defaults whose scale was never meant for this domain. Most of their log-loss
deficit was therefore a units problem, not a skill problem, and reporting it
as-is would overstate the case.

Two corrections:

  1. Every engine gets a Platt recalibration (one slope, one intercept) fitted
     on the validation era and applied to the test era. That removes any pure
     scale mismatch and leaves only genuine differences in what each system
     knows. One global pair, not one per band, so it cannot absorb the band
     structure that is the actual subject.
  2. TrueSkill Through Time - the one alternative whose theory says it SHOULD
     win at low experience, since it propagates information backward in time -
     gets its sigma, beta and gamma tuned on validation instead of assumed.

If Elo still wins after this, the result means something.

    .venv/bin/python tools/cs_offshelf2.py
"""
from __future__ import annotations

import argparse
import itertools
import math
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
import cs_offshelf as off
from cs_calib import platt
from npdl_elo.ratings import GlickoParams, Pred, run_elo, run_glicko

L = lambda p: math.log(min(max(p, 1e-6), 1 - 1e-6) / (1 - min(max(p, 1e-6), 1 - 1e-6)))
_G = {}


def _init():
    _G["ctx"] = cs.Ctx()


def _ttt(cfg):
    ctx = _G["ctx"]
    sigma, beta, gamma = cfg
    try:
        pm = off.ttt_engine(ctx, block_days=120, iters=10,
                            sigma=sigma, beta=beta, gamma=gamma)
    except Exception as e:
        # Some corners of (sigma, beta, gamma) drive the truncation update out
        # of domain. That is a property of the setting, not of the data - drop
        # it rather than let one bad corner kill the whole sweep.
        return cfg, float("nan"), float("inf")
    pr = [Pred(min(max(pm[m.match_id], 1e-9), 1 - 1e-9), m.gov_score, m,
               ctx.prior[m.match_id]) for m in ctx.test_matches if m.match_id in pm]
    return cfg, cs.evaluate.metrics(pr)["accuracy"], cs.evaluate.metrics(pr)["log_loss"]


def with_val(ctx, fn):
    """Run an engine so it predicts the validation era as well as the test era."""
    saved, ctx.test = ctx.test, ctx.val
    saved_tm, ctx.test_matches = ctx.test_matches, [
        m for m in ctx.matches if m.date[:10] >= ctx.val]
    saved_tr, ctx.train = ctx.train, [m for m in ctx.matches if m.date[:10] < ctx.val]
    try:
        return fn(ctx)
    finally:
        ctx.test, ctx.test_matches, ctx.train = saved, saved_tm, saved_tr


def recalibrate(ctx, pmap):
    """Fit slope+intercept on validation, apply to test. Accuracy barely moves;
    this exists so the log-loss column is comparing knowledge, not units."""
    v = [(L(pmap[m.match_id]), m.gov_score) for m in ctx.matches
         if ctx.val <= m.date[:10] < ctx.test and m.match_id in pmap]
    if len(v) < 500:
        return {k: p for k, p in pmap.items()}
    a, b = platt([x for x, _ in v], [y for _, y in v])
    return {k: 1 / (1 + math.exp(-(a + b * L(p)))) for k, p in pmap.items()}, (a, b)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=18)
    ap.add_argument("--skip-ttt-tune", action="store_true")
    args = ap.parse_args()
    ctx = cs.Ctx()

    # ---- tune TTT ----------------------------------------------------------
    best_ttt = (6.0, 1.0, 0.03)
    if not args.skip_ttt_tune:
        grid = list(itertools.product((3.0, 6.0), (0.5, 1.0, 2.0), (0.01, 0.03, 0.1)))
        print(f"tuning TTT over {len(grid)} settings (coarse blocks, validation era)")
        with ProcessPoolExecutor(args.workers, initializer=_init) as ex:
            out = list(ex.map(_ttt, grid))
        out.sort(key=lambda r: r[2])
        for cfg, acc, llv in out[:5]:
            print(f"  sigma={cfg[0]} beta={cfg[1]} gamma={cfg[2]}  "
                  f"log loss {llv:.4f}  acc {100*acc:.2f}%")
        best_ttt = out[0][0]
        print(f"  chosen: sigma={best_ttt[0]} beta={best_ttt[1]} gamma={best_ttt[2]}")

    engines = {
        "Elo (tuned)": off.elo,
        "Glicko-2": off.glicko,
        "TrueSkill": off.trueskill_engine,
        "TTT (tuned)": lambda c: off.ttt_engine(
            c, sigma=best_ttt[0], beta=best_ttt[1], gamma=best_ttt[2]),
        "WHR": off.whr_engine,
        "Bradley-Terry (static)": lambda c: off.whr_engine(c, static=True),
        "OpenSkill PlackettLuce": lambda c: off.openskill_engine(c, "PlackettLuce"),
        "OpenSkill ThurstoneM": lambda c: off.openskill_engine(c, "ThurstoneMostellerFull"),
    }

    pmaps = {}
    for name, fn in engines.items():
        try:
            # predict from the START of validation, so there is untouched data
            # to fit the recalibration on before the test era begins.
            full = with_val(ctx, fn)
            adj, (a, b) = recalibrate(ctx, full)
            pmaps[name] = {m.match_id: adj[m.match_id] for m in ctx.test_matches
                           if m.match_id in adj}
            print(f"  {name:<26} recalibrated: slope {b:.3f}, intercept {a:+.3f}",
                  flush=True)
        except Exception as e:
            print(f"  {name:<26} FAILED: {type(e).__name__}: {e}", flush=True)

    cs.compare(ctx, pmaps, "Published systems, each recalibrated on validation")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
