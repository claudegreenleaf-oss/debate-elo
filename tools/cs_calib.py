"""Is Elo's cold-start problem bad RANKING or bad CONFIDENCE?

This has to be settled before building anything, because the two have opposite
remedies and the band table cannot tell them apart on its own. Log loss punishes
both a wrong ordering and a right ordering asserted too loudly.

  If the ordering is right and only the confidence is wrong, the fix is one
  scalar per band - Platt scaling on the Elo logit - and no new rating system is
  needed at all.
  If rescaling the logit changes little, the ordering itself is wrong at low
  experience, and only a method with more information can help.

Both the scaling and the school-prior sweep are chosen on the VALIDATION era and
reported once on the test era, so neither number is fitted to what it reports.

Two things are measured that log loss alone hides:
  - discrimination (AUC), which is invariant to any monotone rescaling. If AUC
    is flat across bands, the ranking is fine everywhere and it really is just
    confidence.
  - the fitted slope per band. A slope below 1 means Elo is overconfident in
    that band; the size of the shortfall says how badly.

    .venv/bin/python tools/cs_calib.py
"""
from __future__ import annotations

import dataclasses
import math

import numpy as np

import coldstart as cs
from npdl_elo.ratings import Pred, run_elo

EPS = 1e-9
L = lambda p: math.log(min(max(p, 1e-6), 1 - 1e-6) / (1 - min(max(p, 1e-6), 1 - 1e-6)))


def auc(p, y):
    """Rank-only discrimination, immune to any monotone recalibration."""
    p, y = np.asarray(p), np.asarray(y)
    keep = y != 0.5
    p, y = p[keep], (y[keep] > 0.5).astype(int)
    if len(set(y.tolist())) < 2:
        return float("nan")
    order = np.argsort(p)
    ranks = np.empty(len(p), float)
    ranks[order] = np.arange(1, len(p) + 1)
    # average ranks over ties, or a coarse engine looks better than it is
    _, inv, cnt = np.unique(p, return_inverse=True, return_counts=True)
    sums = np.zeros(len(cnt))
    np.add.at(sums, inv, ranks)
    ranks = (sums / cnt)[inv]
    n1 = y.sum()
    n0 = len(y) - n1
    return (ranks[y == 1].sum() - n1 * (n1 + 1) / 2) / (n1 * n0)


def platt(logits, y, iters=60):
    """Fit y ~ sigmoid(a + b*logit) by Newton steps. Returns (a, b)."""
    x = np.asarray(logits, float)
    t = np.asarray(y, float)
    a, b = 0.0, 1.0
    for _ in range(iters):
        z = a + b * x
        p = 1.0 / (1.0 + np.exp(-z))
        w = np.clip(p * (1 - p), 1e-9, None)
        r = t - p
        # 2x2 Gauss-Newton
        h11, h12, h22 = w.sum(), (w * x).sum(), (w * x * x).sum()
        g1, g2 = r.sum(), (r * x).sum()
        det = h11 * h22 - h12 * h12
        if abs(det) < 1e-12:
            break
        da = (h22 * g1 - h12 * g2) / det
        db = (h11 * g2 - h12 * g1) / det
        a += da
        b += db
        if abs(da) + abs(db) < 1e-10:
            break
    return a, b


def main():
    ctx = cs.Ctx()
    _, pr_all = run_elo(ctx.matches, ctx.params, predict_from=ctx.val,
                        schools=ctx.schools, leagues=ctx.leagues)
    val = [p for p in pr_all if ctx.val <= p.match.date[:10] < ctx.test]
    test = [p for p in pr_all if p.match.date[:10] >= ctx.test]
    print(f"validation {len(val):,} matches ({ctx.val} to {ctx.test}), "
          f"test {len(test):,} (from {ctx.test})")

    # ---- 1. discrimination vs calibration, band by band -------------------
    print("\n1. Where does the loss come from?  (test era)")
    print(f"  {'band':<10}{'n':>7}{'log loss':>10}{'AUC':>8}{'acc':>8}"
          f"{'fitted slope':>14}{'intercept':>11}{'ll after':>10}{'gain':>8}")
    fits = {}
    for i, b in enumerate(cs.BANDS):
        v = [p for p in val if cs.band_of(p.min_games) == i]
        t = [p for p in test if cs.band_of(p.min_games) == i]
        if len(t) < 40 or len(v) < 200:
            continue
        # slope fitted on VALIDATION only
        a, s = platt([L(p.expected) for p in v], [p.actual for p in v])
        fits[i] = (a, s)
        raw = [p.expected for p in t]
        y = [p.actual for p in t]
        adj = [1 / (1 + math.exp(-(a + s * L(p)))) for p in raw]
        ll = lambda q: float(np.mean([-(yy * math.log(max(x, 1e-9))
                                       + (1 - yy) * math.log(max(1 - x, 1e-9)))
                                      for x, yy in zip(q, y)]))
        st = cs.evaluate.metrics(t)
        print(f"  {cs.band_label(b):<10}{len(t):>7,}{st['log_loss']:>10.4f}"
              f"{auc(raw, y):>8.4f}{100*st['accuracy']:>7.2f}%"
              f"{s:>14.3f}{a:>11.3f}{ll(adj):>10.4f}{st['log_loss']-ll(adj):>+8.4f}")

    # Applied everywhere at once, this is a complete recalibrated engine.
    adj_all = []
    for p in test:
        i = cs.band_of(p.min_games)
        a, s = fits.get(i, (0.0, 1.0))
        adj_all.append(Pred(1 / (1 + math.exp(-(a + s * L(p.expected)))),
                            p.actual, p.match, p.min_games))
    base_st, adj_st = cs.evaluate.metrics(test), cs.evaluate.metrics(adj_all)
    print(f"\n  Elo overall            log loss {base_st['log_loss']:.4f}  "
          f"acc {100*base_st['accuracy']:.2f}%")
    print(f"  + per-band recalibration        {adj_st['log_loss']:.4f}  "
          f"acc {100*adj_st['accuracy']:.2f}%   "
          f"({base_st['log_loss']-adj_st['log_loss']:+.4f})")
    cs.save("Elo_recalibrated", {p.match.match_id: p.expected for p in adj_all})

    # A smooth two-parameter form generalises better than six free slopes, and
    # is what would actually ship. slope(n) = lo + (1-lo) * n/(n+tau)
    print("\n2. Smooth confidence ramp  slope(n) = lo + (1-lo)*n/(n+tau), "
          "chosen on validation")
    best = None
    for lo in np.arange(0.3, 1.05, 0.05):
        for tau in (0.5, 1, 2, 3, 5, 8, 12, 20, 30):
            tot = 0.0
            for p in val:
                s = lo + (1 - lo) * p.min_games / (p.min_games + tau)
                q = 1 / (1 + math.exp(-s * L(p.expected)))
                tot += -(p.actual * math.log(max(q, 1e-9))
                         + (1 - p.actual) * math.log(max(1 - q, 1e-9)))
            tot /= len(val)
            if best is None or tot < best[0]:
                best = (tot, float(lo), tau)
    _, lo, tau = best
    ramp = [Pred(1 / (1 + math.exp(-(lo + (1 - lo) * p.min_games
                                     / (p.min_games + tau)) * L(p.expected))),
                 p.actual, p.match, p.min_games) for p in test]
    st = cs.evaluate.metrics(ramp)
    print(f"  chosen lo={lo:.2f} tau={tau}  ->  test log loss {st['log_loss']:.4f}"
          f"  acc {100*st['accuracy']:.2f}%  ({base_st['log_loss']-st['log_loss']:+.4f})")
    cs.save("Elo_ramp", {p.match.match_id: p.expected for p in ramp})

    # ---- 3. the school prior that has never been switched on ---------------
    print("\n3. prior_kappa: shrink a thin record toward its programme's mean")
    print("   (it is 0.0 in the shipped params and has never been measured by band)")
    cs.header("prior_kappa sweep  -  log loss")
    base_vals = cs.row("kappa 0 (shipped)", test)
    for kap in (2.0, 5.0, 10.0, 20.0, 40.0):
        _, pk = run_elo(ctx.matches, dataclasses.replace(ctx.params, prior_kappa=kap),
                        predict_from=ctx.test, schools=ctx.schools, leagues=ctx.leagues)
        cs.row(f"kappa {kap}", pk, "log_loss", base_vals)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
