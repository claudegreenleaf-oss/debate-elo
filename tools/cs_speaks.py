"""Six rounds of win/loss is six bits. Six rounds of speaker points is not.

This is the real asymmetry behind the cold-start problem. A debater with six
rounds has given the rating system six binary outcomes, and those outcomes are
about their TEAM, shared with a partner, decided by a panel that splits more
often than not. Over the same six rounds a judge also wrote down a number for
that debater individually, on a continuous scale. Elo throws almost all of that
away - `margin_weight` uses the team's points DIFFERENCE as a nudge to the
update target, and nothing uses a debater's own score as evidence about them.

So this tests a second, independent estimator built only from speaks, and fuses
it with Elo by precision: when a record is thin the speaks estimate carries most
of the weight, and it hands back to Elo as wins accumulate.

Standardisation matters more than the fusion. Raw points are uncomparable -
different judges use different ranges and the league has run at least three
different scales - so every score is turned into a z within the (event, judge)
cell that produced it. That is also the fix for the scale mess: a judge's own
mean and spread absorb whatever scale they were using, with no need to detect it.

Everything is online: a debater's speaks estimate before a round uses only
rounds already completed. Fusion parameters are chosen on the validation era and
reported once on the test era.

    .venv/bin/python tools/cs_speaks.py
"""
from __future__ import annotations

import argparse
import collections
import math

import numpy as np

import coldstart as cs
from npdl_elo.ratings import (BASE_RATING, Pred, expected, load_speaks, run_elo,
                              team_strength)

MIN_CELL = 8          # scores needed in an (event, judge) cell to standardise there
MIN_EVENT = 20        # ... falling back to the event as a whole


def speak_z(ctx):
    """(match_id, person_id) -> mean standardised speaker score.

    Lives in the engine now (ratings.load_speaks) so the standardisation has
    one implementation; this wrapper only reports the coverage.
    """
    out = load_speaks(ctx.conn, MIN_CELL, MIN_EVENT)
    covered = len({k[0] for k in out})
    print(f"{len(out):,} (round, debater) z-scores covering {covered:,} matches "
          f"({100*covered/len(ctx.by_id):.1f}% of all rounds)")
    return out


def capture(ctx, predict_from):
    rows = []

    def hook(m, gr, orr, state, lg):
        rows.append((m, list(gr), [state.games.get(p, 0) for p in m.gov],
                     [state.home_bonus(p, lg) for p in m.gov], list(m.gov),
                     list(orr), [state.games.get(p, 0) for p in m.opp],
                     [state.home_bonus(p, lg) for p in m.opp], list(m.opp)))

    st, preds = run_elo(ctx.matches, ctx.params, predict_from=predict_from,
                        schools=ctx.schools, leagues=ctx.leagues, on_predict=hook)
    return st, rows, {p.match.match_id: p.expected for p in preds}


def speak_state(ctx, z):
    """Online: each match's per-player (mean z, count) using only earlier rounds."""
    tot = collections.defaultdict(float)
    cnt = collections.defaultdict(int)
    before = {}
    for m in ctx.matches:
        before[m.match_id] = {p: (tot[p] / cnt[p] if cnt[p] else 0.0, cnt[p])
                              for p in m.gov + m.opp}
        for p in m.gov + m.opp:
            v = z.get((m.match_id, p))
            if v is not None:
                tot[p] += v
                cnt[p] += 1
    return before


def fused(ctx, row, before, gamma, a, ke, ks):
    """Elo, pulled toward the speaks estimate by how thin the win record is."""
    m, gr, gn, gh, gp, orr, on, oh, op = row
    st = before[m.match_id]

    def adj(pids, ratings, games):
        out = []
        for p, r, n in zip(pids, ratings, games):
            zb, nz = st.get(p, (0.0, 0))
            if nz <= 0:
                out.append(r)
                continue
            lam = a * (ke / (n + ke)) * (nz / (nz + ks))
            out.append(r + lam * ((BASE_RATING + gamma * zb) - r))
        return out

    A = ctx.params.partner_alpha
    rg = team_strength(adj(gp, gr, gn), A) + sum(gh) / max(len(gh), 1)
    ro = team_strength(adj(op, orr, on), A) + sum(oh) / max(len(oh), 1)
    return expected(rg, ro, ctx.params.side_adv)


def ll(ps, ys):
    q = np.clip(np.asarray(ps), 1e-9, 1 - 1e-9)
    return float(np.mean(-(ys * np.log(q) + (1 - ys) * np.log(1 - q))))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--gammas", type=float, nargs="*",
                    default=[60, 100, 150, 200, 260])
    args = ap.parse_args()
    ctx = cs.Ctx()
    z = speak_z(ctx)
    before = speak_state(ctx, z)

    # --- how much does a debater's own speaks say, on its own? --------------
    print("\n0. Standalone: predict the round from prior speaks alone, no Elo")
    _, rows_all, _ = capture(ctx, ctx.test)
    te = [r for r in rows_all if r[0].date[:10] >= ctx.test]
    ys = np.array([r[0].gov_score for r in te])
    for g in (100.0, 200.0):
        ps = []
        for r in te:
            m = r[0]
            st = before[m.match_id]
            gz = [st.get(p, (0.0, 0))[0] for p in m.gov]
            oz = [st.get(p, (0.0, 0))[0] for p in m.opp]
            ps.append(expected(BASE_RATING + g * float(np.mean(gz)),
                               BASE_RATING + g * float(np.mean(oz)),
                               ctx.params.side_adv))
        pr = [Pred(min(max(p, 1e-9), 1 - 1e-9), r[0].gov_score, r[0],
                   ctx.prior[r[0].match_id]) for r, p in zip(te, ps)]
        cs.row(f"speaks only, gamma={g:.0f}", pr, "accuracy") if g == args.gammas[0] else None
        st_ = cs.evaluate.metrics(pr)
        print(f"   gamma {g:>5.0f}   log loss {st_['log_loss']:.4f}   "
              f"acc {100*st_['accuracy']:.2f}%")

    # --- fusion parameters, chosen on validation ----------------------------
    _, rows_v, _ = capture(ctx, ctx.val)
    va = [r for r in rows_v if ctx.val <= r[0].date[:10] < ctx.test]
    ys_v = np.array([r[0].gov_score for r in va])
    best = None
    for gamma in args.gammas:
        for a in (0.3, 0.5, 0.7, 0.9):
            for ke in (3.0, 6.0, 12.0, 25.0):
                for ks in (1.0, 3.0, 6.0):
                    v = ll([fused(ctx, r, before, gamma, a, ke, ks) for r in va], ys_v)
                    if best is None or v < best[0]:
                        best = (v, gamma, a, ke, ks)
    _, gamma, a, ke, ks = best
    print(f"\nchosen on validation: gamma={gamma:.0f} a={a} ke={ke} ks={ks} "
          f"(val log loss {best[0]:.4f})")

    # --- test era ------------------------------------------------------------
    mk = lambda ps: [Pred(min(max(p, 1e-9), 1 - 1e-9), r[0].gov_score, r[0],
                          ctx.prior[r[0].match_id]) for r, p in zip(te, ps)]
    base = mk([fused(ctx, r, before, gamma, 0.0, ke, ks) for r in te])
    cs.header("Elo fused with a speaks estimate  -  log loss")
    bv = cs.row("Elo (shipped)", base)
    pm = {}
    for lab, aa in (("+ speaks fusion", a), ("+ speaks, half strength", a / 2)):
        ps = [fused(ctx, r, before, gamma, aa, ke, ks) for r in te]
        cs.row(lab, mk(ps), "log_loss", bv)
        pm[lab] = ps
    cs.header("Elo fused with a speaks estimate  -  accuracy")
    cs.row("Elo (shipped)", base, "accuracy")
    for lab, ps in pm.items():
        cs.row(lab, mk(ps), "accuracy")

    cs.save("Elo_speaks", {r[0].match_id: p
                           for r, p in zip(te, pm["+ speaks fusion"])})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
