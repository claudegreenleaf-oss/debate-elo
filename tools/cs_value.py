"""How much is a thin record actually worth, and how much is there to win?

cs_calib.py ruled out the easy answers: Elo's probabilities are already well
calibrated in every band, and its discrimination (AUC ~0.70) barely moves with
experience. So the low-experience deficit is invisible in ordinary prediction
metrics, and before building a replacement rating system it is worth asking
whether there is anything there to win at all.

This measures it by substitution. Every debater with fewer than `--thresh`
prior rounds has their rating swapped out at prediction time, and nothing else
about the engine changes:

  blind    1500 - the uninformed default. The gap to baseline is how much
           information their thin record currently carries.
  best-c   the single constant that fits best, chosen on validation. The gap
           from blind to best-c is what a corrected DEBUT VALUE alone buys -
           no features, no new model, one number.
  oracle   the rating they finish their career with. Deliberately leaky: it is
           an upper bound on any cold-start estimator, and the distance from
           baseline to oracle is the entire prize. If that gap is small, no
           amount of modelling will help and the honest answer is to say so.

The reconstruction of the engine's own probability from the captured state is
asserted against the engine's output before any counterfactual is trusted.

    .venv/bin/python tools/cs_value.py --thresh 20
"""
from __future__ import annotations

import argparse
import math

import numpy as np

import coldstart as cs
from npdl_elo.ratings import (BASE_RATING, Pred, expected, run_elo, team_strength)


def capture(ctx, predict_from):
    """Every test-era match with both sides' pre-round state attached."""
    rows = []
    keep = {}

    def hook(m, gr, orr, state, lg):
        rows.append((
            m,
            list(gr), [state.games.get(p, 0) for p in m.gov],
            [state.home_bonus(p, lg) for p in m.gov], list(m.gov),
            list(orr), [state.games.get(p, 0) for p in m.opp],
            [state.home_bonus(p, lg) for p in m.opp], list(m.opp),
        ))

    state, preds = run_elo(ctx.matches, ctx.params, predict_from=predict_from,
                           schools=ctx.schools, leagues=ctx.leagues, on_predict=hook)
    keep = {p.match.match_id: p.expected for p in preds}
    return state, rows, keep


def prob(ctx, row, sub=None, thresh=0):
    """Rebuild the engine's forecast, optionally substituting thin ratings."""
    a = ctx.params.partner_alpha
    m, gr, gn, gh, gp, orr, on, oh, op = row
    if sub is not None:
        gr = [sub(p, r, n) if n < thresh else r for p, r, n in zip(gp, gr, gn)]
        orr = [sub(p, r, n) if n < thresh else r for p, r, n in zip(op, orr, on)]
    rg = team_strength(gr, a) + sum(gh) / max(len(gh), 1)
    ro = team_strength(orr, a) + sum(oh) / max(len(oh), 1)
    return expected(rg, ro, ctx.params.side_adv)


def score(ctx, rows, ps, label, base=None):
    preds = [Pred(min(max(p, 1e-9), 1 - 1e-9), r[0].gov_score, r[0],
                  ctx.prior[r[0].match_id]) for r, p in zip(rows, ps)]
    return cs.row(label, preds, "log_loss", base)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--thresh", type=int, default=20,
                    help="a rating is 'thin' below this many prior rounds")
    args = ap.parse_args()
    ctx = cs.Ctx()

    # Validation pass, used only to choose the best constant.
    st_v, rows_v, _ = capture(ctx, ctx.val)
    rows_v = [r for r in rows_v if ctx.val <= r[0].date[:10] < ctx.test]
    ys_v = np.array([r[0].gov_score for r in rows_v])

    def ll_of(ps, ys):
        q = np.clip(np.asarray(ps), 1e-9, 1 - 1e-9)
        return float(np.mean(-(ys * np.log(q) + (1 - ys) * np.log(1 - q))))

    best_c, best_ll = BASE_RATING, math.inf
    for c in range(1300, 1601, 10):
        ps = [prob(ctx, r, lambda p, rt, n, c=c: float(c), args.thresh) for r in rows_v]
        v = ll_of(ps, ys_v)
        if v < best_ll:
            best_c, best_ll = c, v
    print(f"best constant debut value, chosen on validation: {best_c}  "
          f"(vs the shipped {BASE_RATING:.0f})")

    # Test pass.
    state, rows, engine_p = capture(ctx, ctx.test)
    rows = [r for r in rows if r[0].date[:10] >= ctx.test]
    rebuilt = [prob(ctx, r) for r in rows]
    err = max(abs(p - engine_p[r[0].match_id]) for r, p in zip(rows, rebuilt))
    print(f"reconstruction check: max |rebuilt - engine| = {err:.2e}")
    assert err < 1e-9, "counterfactuals are meaningless if the rebuild is wrong"

    final = state.rating
    print(f"\nsubstituting the rating of every debater with < {args.thresh} "
          f"prior rounds\n{len(rows):,} test matches; "
          f"{sum(1 for r in rows if ctx.prior[r[0].match_id] < args.thresh):,} "
          f"have at least one")

    cs.header(f"value of a thin record  -  log loss")
    base = score(ctx, rows, rebuilt, "baseline (Elo as shipped)")
    for label, sub in (
        ("blind (all thin -> 1500)", lambda p, r, n: BASE_RATING),
        (f"best constant ({best_c})", lambda p, r, n: float(best_c)),
        ("ORACLE (career-end rating)", lambda p, r, n: final.get(p, BASE_RATING)),
    ):
        score(ctx, rows, [prob(ctx, r, sub, args.thresh) for r in rows], label, base)

    cs.header(f"value of a thin record  -  accuracy")
    pr = lambda ps: [Pred(min(max(p, 1e-9), 1 - 1e-9), r[0].gov_score, r[0],
                          ctx.prior[r[0].match_id]) for r, p in zip(rows, ps)]
    cs.row("baseline (Elo as shipped)", pr(rebuilt), "accuracy")
    for label, sub in (
        ("blind (all thin -> 1500)", lambda p, r, n: BASE_RATING),
        (f"best constant ({best_c})", lambda p, r, n: float(best_c)),
        ("ORACLE (career-end rating)", lambda p, r, n: final.get(p, BASE_RATING)),
    ):
        cs.row(label, pr([prob(ctx, r, sub, args.thresh) for r in rows]), "accuracy")

    # How far is the shipped debut value from where debutants actually land?
    debut = [final.get(p, BASE_RATING) for p, n in
             ((p, ctx.career.get(p, 0)) for p in ctx.career) if n >= 10]
    print(f"\ncareer-end rating of debaters with >=10 rounds: "
          f"mean {np.mean(debut):.0f}, median {np.median(debut):.0f}, "
          f"sd {np.std(debut):.0f}  (n={len(debut):,})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
