"""Retune the whole engine in a continuous space, by gradient descent.

Every parameter currently shipped was fitted in a world without a speaks
estimator, and several of them are partial substitutes for it - margin_weight
already pulls speaker points into the update target via the TEAM's points
difference, k_init/k_tau exist to let a thin record move fast, prior_kappa is
the other cold-start mechanism. So all of them are refitted jointly rather than
bolting the new terms onto an optimum chosen for the old engine.

The search is continuous, not a grid. Every parameter is mapped through a
bounded sigmoid into an unconstrained coordinate

    x = lo + (hi - lo) * sigmoid(theta)

so the optimiser moves freely, can land anywhere between what a grid would have
offered, and cannot leave a valid range. The engine has no analytic gradient -
it is a sequential loop over 50,357 matches - so the gradient is taken by
central differences, which is exact to O(h^2) and, since the objective is
deterministic, is not fighting any noise. Adam then does the descending, with
per-parameter step sizes that matter here because the parameters have wildly
different curvature.

Cost is handled by parallelism, not by cutting corners: every restart's 2N
perturbations for a step are one batch, so a step costs one engine run of
wall-clock rather than 2N of them.

Chosen on validation, then reported on the test era AND the earlier era.
Twenty-four parameters against 8,755 validation matches will overfit
something; two independent eras are how that gets caught rather than assumed
away. If the retune does not beat the incumbent on both, it is not adopted.

    .venv/bin/python tools/cs_tune.py --restarts 8 --steps 60
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import math
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
from npdl_elo.ratings import EloParams, load_speaks, run_elo

# (low, high) for each parameter. Wide enough that the optimum should not sit
# against a bound; anything that ends up pinned is reported.
BOUNDS = {
    "k_init":             (8.0, 160.0),
    "k_final":            (4.0, 64.0),
    "k_tau":              (5.0, 250.0),
    "side_adv":           (-60.0, 40.0),
    "panel_exp":          (0.0, 1.0),
    "season_carry":       (0.5, 1.5),
    "elim_weight":        (0.1, 2.0),
    "partner_alpha":      (0.5, 0.98),
    "mismatch_damp":      (0.0, 4.0),
    "motion_shrink":      (0.0, 200.0),
    "field_exp":          (0.0, 0.8),
    "prior_kappa":        (0.0, 40.0),
    "margin_weight":      (0.0, 1.0),
    "margin_ramp":        (0.0, 80.0),
    "time_k":             (0.0, 0.8),
    "time_cap":           (1.0, 6.0),
    "home_league_adj":    (0.0, 200.0),
    "judge_exp_weight":   (0.0, 0.6),
    "judge_parli_weight": (1.0, 8.0),
    "speak_gamma":        (50.0, 600.0),
    "speak_a":            (0.0, 1.0),
    "speak_ke":           (2.0, 120.0),
    "speak_ks":           (0.1, 12.0),
    "partner_split":      (0.0, 0.4),
}
KEYS = list(BOUNDS)
_G = {}


def to_x(theta):
    """Unconstrained coordinates -> engine parameters."""
    out = {}
    for k, t in zip(KEYS, theta):
        lo, hi = BOUNDS[k]
        out[k] = lo + (hi - lo) / (1.0 + math.exp(-float(t)))
    return out


def to_theta(x):
    t = []
    for k in KEYS:
        lo, hi = BOUNDS[k]
        u = min(max((float(x[k]) - lo) / (hi - lo), 1e-4), 1 - 1e-4)
        t.append(math.log(u / (1 - u)))
    return np.array(t)


def _init(banded=False):
    _G["ctx"] = cs.Ctx()
    _G["z"] = load_speaks(_G["ctx"].conn)
    _G["banded"] = banded


def _eval(theta):
    """Validation log loss - pooled, or averaged over experience bands.

    Pooled loss is dominated by the thin bands, which are 82% of all rounds, so
    an optimiser is free to buy them by degrading the veterans. That is exactly
    what the unconstrained fit did: better on validation, worse than the
    incumbent at 40+ in both held-out eras. Weighting bands equally removes the
    incentive, at the cost of no longer optimising the number that gets
    reported - which is the right trade when the top of the table is what
    people actually read.
    """
    ctx, z = _G["ctx"], _G["z"]
    base = dataclasses.asdict(ctx.params)
    base.update(to_x(theta))
    _, pr = run_elo(ctx.matches, EloParams(**base), predict_from=ctx.val,
                    schools=ctx.schools, leagues=ctx.leagues, speaks=z)
    sel = [q for q in pr if ctx.val <= q.match.date[:10] < ctx.test]
    if not sel:
        return 9.9
    if not _G.get("banded"):
        return cs.evaluate.metrics(sel)["log_loss"]
    vals = [s["log_loss"] for s in cs.band_stats(sel) if s]
    return sum(vals) / len(vals) if vals else 9.9


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--restarts", type=int, default=8)
    ap.add_argument("--steps", type=int, default=60)
    ap.add_argument("--workers", type=int, default=96)
    ap.add_argument("--cap-margin", type=float, default=None,
                    help="upper bound on margin_weight, so the rest of the "
                         "engine has to compensate rather than lean on it")
    ap.add_argument("--banded", action="store_true",
                    help="weight experience bands equally in the objective")
    ap.add_argument("--lr", type=float, default=0.20)
    ap.add_argument("--h", type=float, default=0.12)
    args = ap.parse_args()

    if args.cap_margin is not None:
        BOUNDS["margin_weight"] = (0.0, args.cap_margin)
        print(f"margin_weight capped at {args.cap_margin}")
    ctx = cs.Ctx()
    z = load_speaks(ctx.conn)
    n = len(KEYS)
    rng = np.random.default_rng(0)

    # Restart 0 is the incumbent, restart 1 the config measured earlier, the
    # rest are spread across the box so a single basin cannot be mistaken for
    # the answer.
    starts = [to_theta(dataclasses.asdict(ctx.params)),
              to_theta(dataclasses.asdict(dataclasses.replace(
                  ctx.params, speak_gamma=260.0, speak_a=1.0, speak_ke=12.0,
                  speak_ks=2.0, partner_split=0.05)))]
    while len(starts) < args.restarts:
        starts.append(rng.normal(0.0, 1.6, n))
    TH = np.array(starts[:args.restarts])
    R = len(TH)

    m = np.zeros_like(TH)
    v = np.zeros_like(TH)
    b1, b2, eps = 0.9, 0.999, 1e-8
    best = [(9.9, None)] * R

    print(f"{n} parameters, {R} restarts, {args.steps} Adam steps, "
          f"central differences (h={args.h}) on {args.workers} workers")
    print(f"validation era {ctx.val}..{ctx.test}\n")

    with ProcessPoolExecutor(args.workers, initializer=_init,
                             initargs=(args.banded,)) as ex:
        for step in range(1, args.steps + 1):
            # One batch: every restart's centre plus its 2N perturbations.
            batch = []
            for r in range(R):
                batch.append(TH[r])
                for j in range(n):
                    for s in (+1, -1):
                        d = np.zeros(n)
                        d[j] = s * args.h
                        batch.append(TH[r] + d)
            vals = list(ex.map(_eval, batch, chunksize=2))

            per = 1 + 2 * n
            for r in range(R):
                blk = vals[r * per:(r + 1) * per]
                f0 = blk[0]
                if f0 < best[r][0]:
                    best[r] = (f0, TH[r].copy())
                g = np.array([(blk[1 + 2 * j] - blk[2 + 2 * j]) / (2 * args.h)
                              for j in range(n)])
                m[r] = b1 * m[r] + (1 - b1) * g
                v[r] = b2 * v[r] + (1 - b2) * g * g
                mh = m[r] / (1 - b1 ** step)
                vh = v[r] / (1 - b2 ** step)
                TH[r] -= args.lr * mh / (np.sqrt(vh) + eps)
                TH[r] = np.clip(TH[r], -6.0, 6.0)
            if step % 5 == 0 or step == 1:
                cur = sorted(b[0] for b in best)
                print(f"  step {step:>3}  best {cur[0]:.5f}  "
                      f"median restart {cur[len(cur)//2]:.5f}", flush=True)

    best.sort(key=lambda b: b[0])
    best_ll, theta = best[0]
    tuned = dataclasses.asdict(ctx.params)
    tuned.update(to_x(theta))
    print(f"\nbest validation log loss {best_ll:.5f} "
          f"(incumbent restart reached {best[[i for i, b in enumerate(best)][0]][0]:.5f}; "
          f"spread {best[0][0]:.5f}..{best[-1][0]:.5f})")

    inc = dataclasses.asdict(ctx.params)
    print("\nwhat moved:")
    for k in KEYS:
        if abs(inc[k] - tuned[k]) > 1e-6:
            print(f"  {k:<20}{inc[k]:>10.3f} -> {tuned[k]:>10.3f}")
    pinned = [k for k in KEYS
              if min(abs(tuned[k] - BOUNDS[k][0]),
                     abs(tuned[k] - BOUNDS[k][1])) < 0.01 * (BOUNDS[k][1] - BOUNDS[k][0])]
    print(f"\npinned against a bound: {pinned or 'none'}")

    dates = sorted({mm.date[:10] for mm in ctx.matches if mm.date})
    prev_test = dates[int(len(dates) * 0.70)]
    committed = dataclasses.replace(ctx.params, speak_gamma=260.0, speak_a=1.0,
                                    speak_ke=12.0, speak_ks=2.0, partner_split=0.05)
    for label, cut in (("TEST era", ctx.test), ("EARLIER era", prev_test)):
        pm = {}
        for name, p in (("Elo (shipped)", ctx.params),
                        ("speaks config only", committed),
                        ("fully retuned", EloParams(**tuned))):
            _, pr = run_elo(ctx.matches, p, predict_from=cut, schools=ctx.schools,
                            leagues=ctx.leagues, speaks=z)
            pm[name] = {q.match.match_id: q.expected for q in pr}
        saved = ctx.test_matches
        ctx.test_matches = [mm for mm in ctx.matches if mm.date[:10] >= cut]
        try:
            cs.compare(ctx, pm, label, baseline="Elo (shipped)")
        finally:
            ctx.test_matches = saved

    tag = ("banded" if args.banded else "pooled") + (
        f"_mw{args.cap_margin:g}" if args.cap_margin is not None else "")
    json.dump(tuned, open(f"{cs.DATA}/elo_params_retuned_{tag}.json", "w"), indent=1)
    print(f"\nwritten to {cs.DATA}/elo_params_retuned_{tag}.json (not adopted here)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
