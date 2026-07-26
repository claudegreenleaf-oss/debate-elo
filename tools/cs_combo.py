"""Do the two cold-start fixes stack, and does the win survive a second era?

Two mechanisms came out of this: a learned debut seeding (what a debater is
worth before they have any record) and speaks fusion (a second estimator from
their own scores, folded into the forecast). They act at different moments, so
they should compose - but "should" is not a measurement, and two fixes aimed at
the same deficit often overlap far more than they look like they will.

The single-era result is also not enough on its own. Every number so far comes
from one test era, and a 1.2pp gain that only exists in 2025-26 is a fluke, not
a finding. So the whole comparison is repeated on the PREVIOUS season's boundary
- parameters refitted from scratch on data before it, nothing carried over.

    .venv/bin/python tools/cs_combo.py
"""
from __future__ import annotations

import argparse
import dataclasses
import json

import numpy as np

import coldstart as cs
import cs_debut
from cs_speaks import speak_z
from npdl_elo.ratings import BASE_RATING, run_elo


def learned_seeder(ctx, val_cut):
    """Refit cs_debut's ridge seeding using only data before `val_cut`."""
    rosters = cs_debut.event_rosters(ctx)
    import collections
    divisions = [d for d, _ in collections.Counter(
        m.division for m in ctx.matches).most_common(5)]
    featf = cs_debut.make_featuriser(ctx, rosters, divisions)
    pre = [m for m in ctx.matches if m.date[:10] < val_cut]
    rows = {}

    def rec(pid, m, state):
        team = m.gov if pid in m.gov else m.opp
        rows[pid] = featf(pid, m, state, team)
        return BASE_RATING

    st, _ = run_elo(pre, ctx.params, schools=ctx.schools, leagues=ctx.leagues,
                    debut=rec)
    X = np.asarray([f for p, f in rows.items()
                    if st.games.get(p, 0) >= cs_debut.MIN_TARGET_ROUNDS], float)
    Y = np.asarray([st.rating[p] - BASE_RATING for p in rows
                    if st.games.get(p, 0) >= cs_debut.MIN_TARGET_ROUNDS], float)
    w = np.linalg.solve(X.T @ X + 30.0 * np.eye(X.shape[1]), X.T @ Y)

    def seed(pid, m, state):
        team = m.gov if pid in m.gov else m.opp
        f = np.asarray(featf(pid, m, state, team), float)
        return BASE_RATING + float(np.clip(f @ w, -400.0, 400.0))
    return seed, len(X)


def era(ctx, z, sp, val_cut, test_cut, title):
    seed, n = learned_seeder(ctx, val_cut)
    print(f"\n{title}: seeding fitted on {n:,} debutants before {val_cut}; "
          f"test era from {test_cut}")
    fused = dataclasses.replace(ctx.params, **sp)
    variants = {}
    for label, params, dbt in (
        ("Elo (shipped)", ctx.params, None),
        ("+ learned debut seeding", ctx.params, seed),
        ("+ speaks fusion", fused, None),
        ("+ both", fused, seed),
    ):
        _, pr = run_elo(ctx.matches, params, predict_from=test_cut,
                        schools=ctx.schools, leagues=ctx.leagues,
                        speaks=z, debut=dbt)
        variants[label] = {p.match.match_id: p.expected for p in pr}
    saved = ctx.test_matches
    ctx.test_matches = [m for m in ctx.matches if m.date[:10] >= test_cut]
    try:
        cs.compare(ctx, variants, title, baseline="Elo (shipped)")
    finally:
        ctx.test_matches = saved
    return variants


def main():
    ap = argparse.ArgumentParser()
    args = ap.parse_args()
    ctx = cs.Ctx()
    z = speak_z(ctx)
    sp = json.load(open(f"{cs.DATA}/speak_params.json"))

    era(ctx, z, sp, ctx.val, ctx.test, "Test era (as reported throughout)")

    # A season earlier: same protocol, nothing reused. Fusion parameters are
    # refit on the earlier validation window rather than inherited, or this
    # would just be the first result wearing a different date.
    dates = sorted({m.date[:10] for m in ctx.matches if m.date})
    prev_test = dates[int(len(dates) * 0.70)]
    prev_val = dates[int(len(dates) * 0.55)]
    import itertools
    best, bv = None, float("inf")
    for g, a, ke, ks in itertools.product((200.0, 260.0, 320.0), (0.7, 0.9, 1.0),
                                          (6.0, 12.0, 25.0), (1.0, 2.0, 4.0)):
        kw = dict(speak_gamma=g, speak_a=a, speak_ke=ke, speak_ks=ks)
        _, pr = run_elo(ctx.matches, dataclasses.replace(ctx.params, **kw),
                        predict_from=prev_val, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        v = cs.evaluate.metrics([q for q in pr
                                 if prev_val <= q.match.date[:10] < prev_test])["log_loss"]
        if v < bv:
            best, bv = kw, v
    print(f"\nearlier era: fusion refit from scratch -> {best} (val {bv:.5f})")
    era(ctx, z, best, prev_val, prev_test, "Held-out replication, one season earlier")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
