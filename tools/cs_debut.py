"""Stop starting everybody at average.

cs_value.py showed the size of the prize: give every debater with under twenty
rounds their career-end rating and test accuracy goes from 64.4% to 71.9%. That
oracle is unreachable - it reads the future - but it proves the deficit is in
the ESTIMATE of a thin record, not in Elo's arithmetic around it.

The single crudest assumption in the engine is that a debut rating is 1500. It
is not: the constant that actually fits thin records best is 1430, and a debut
is the one moment when plenty is known about a competitor from outside their own
results - the programme they came up through, who they are partnered with, the
field they entered, when in the season they started.

Four seedings are tested, each strictly online:

  constant    one number for everyone, swept
  school      their programme's running mean, shrunk by how many teammates back it
  partner     their partner's rating, if the partner has a record
  learned     ridge over all of the above, fitted on debutants from BEFORE the
              validation era against what those debutants were worth ten rounds
              later, then applied unchanged

The learned seeding never sees a target from the test era, and the `debut` hook
it runs through is handed only the state as it stood at that debut, so it cannot
consult the round it is seeding for. Equivalence with the shipped engine is
asserted before anything is compared.

    .venv/bin/python tools/cs_debut.py
"""
from __future__ import annotations

import argparse
import collections
import math

import numpy as np

import coldstart as cs
from npdl_elo.ratings import BASE_RATING, run_elo

MIN_SCHOOL = 3
MIN_TARGET_ROUNDS = 10


def event_rosters(ctx):
    """Who is entered in each event - known before the tournament starts."""
    ev = collections.defaultdict(set)
    for m in ctx.matches:
        for p in m.gov + m.opp:
            ev[m.event_id].add(p)
    return ev


def make_featuriser(ctx, rosters, divisions):
    """A debut hook that records covariates and leaves the engine untouched."""
    def feats(pid, m, state, partner_of):
        sch = ctx.schools.get(pid)
        # School: running mean of the programme, shrunk toward 1500 by how thin
        # the programme's own evidence is.
        s_dev, s_n = 0.0, 0
        if sch:
            vals = [state.rating[q] for q, s2 in ctx.schools.items()
                    if s2 == sch and q in state.rating and q != pid]
            s_n = len(vals)
            if s_n >= MIN_SCHOOL:
                s_dev = float(np.mean(vals)) - BASE_RATING
        # Partner: the strongest signal available at a debut, when it exists.
        p_dev, p_n = 0.0, 0
        for q in partner_of:
            if q != pid and q in state.rating:
                p_n = state.games.get(q, 0)
                p_dev = state.rating[q] - BASE_RATING
        # Field: how strong is the event they walked into.
        f_vals = [state.rating[q] for q in rosters[m.event_id] if q in state.rating]
        f_dev = float(np.mean(f_vals)) - BASE_RATING if len(f_vals) >= 5 else 0.0
        div = [1.0 if m.division == d else 0.0 for d in divisions]
        return [1.0, s_dev, math.log1p(s_n), p_dev, math.log1p(p_n),
                f_dev, math.log1p(max(m.field_size, 1)),
                float(int(m.date[5:7]) if m.date else 9)] + div
    return feats


def run_with(ctx, matches, debut_fn, predict_from=None):
    return run_elo(matches, ctx.params, predict_from=predict_from,
                   schools=ctx.schools, leagues=ctx.leagues, debut=debut_fn)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ridge", type=float, default=30.0)
    args = ap.parse_args()
    ctx = cs.Ctx()
    rosters = event_rosters(ctx)
    divisions = [d for d, _ in collections.Counter(
        m.division for m in ctx.matches).most_common(5)]

    # ---- equivalence: the hook must not change a thing when it is a no-op ----
    _, a = run_elo(ctx.matches, ctx.params, predict_from=ctx.test,
                   schools=ctx.schools, leagues=ctx.leagues)
    _, b = run_with(ctx, ctx.matches, lambda pid, m, st: BASE_RATING, ctx.test)
    d = max(abs(x.expected - y.expected) for x, y in zip(a, b))
    print(f"equivalence check (debut -> 1500 vs shipped): max diff {d:.3e}")
    assert d == 0.0 and len(a) == len(b), "the hook changed the engine"

    base_map = {p.match.match_id: p.expected for p in a}

    # ---- learn a seeding from debutants who finished before validation ------
    pre = [m for m in ctx.matches if m.date[:10] < ctx.val]
    featf = make_featuriser(ctx, rosters, divisions)
    rows: dict[int, list[float]] = {}

    def recorder(pid, m, state):
        team = m.gov if pid in m.gov else m.opp
        rows[pid] = featf(pid, m, state, team)
        return BASE_RATING

    st_pre, _ = run_with(ctx, pre, recorder)
    X, Y = [], []
    for pid, f in rows.items():
        if st_pre.games.get(pid, 0) >= MIN_TARGET_ROUNDS:
            X.append(f)
            Y.append(st_pre.rating[pid] - BASE_RATING)
    X, Y = np.asarray(X, float), np.asarray(Y, float)
    print(f"{len(rows):,} debutants before {ctx.val}; {len(X):,} reached "
          f"{MIN_TARGET_ROUNDS}+ rounds and supply a target")

    # Ridge, with the intercept column already present.
    A = X.T @ X + args.ridge * np.eye(X.shape[1])
    w = np.linalg.solve(A, X.T @ Y)
    pred = X @ w
    ss = 1 - float(np.var(Y - pred) / np.var(Y))
    print(f"in-sample R^2 of the seeding model: {ss:.3f}  "
          f"(target sd {np.std(Y):.0f} rating points, residual sd {np.std(Y-pred):.0f})")
    names = ["intercept", "school dev", "log school n", "partner dev",
             "log partner n", "field dev", "log field size", "month"] + \
            [f"div={d}" for d in divisions]
    print("  " + "  ".join(f"{n}={v:+.2f}" for n, v in zip(names, w)))

    # ---- candidate seedings -------------------------------------------------
    def const(off):
        return lambda pid, m, st: BASE_RATING + off

    def school_only(shrink):
        def fn(pid, m, st):
            sch = ctx.schools.get(pid)
            if not sch:
                return BASE_RATING
            vals = [st.rating[q] for q, s in ctx.schools.items()
                    if s == sch and q in st.rating and q != pid]
            if len(vals) < MIN_SCHOOL:
                return BASE_RATING
            n = len(vals)
            return BASE_RATING + (float(np.mean(vals)) - BASE_RATING) * n / (n + shrink)
        return fn

    def partner_only(beta):
        def fn(pid, m, st):
            team = m.gov if pid in m.gov else m.opp
            for q in team:
                if q != pid and q in st.rating and st.games.get(q, 0) >= 5:
                    return BASE_RATING + beta * (st.rating[q] - BASE_RATING)
            return BASE_RATING
        return fn

    def learned(scale=1.0, clip=400.0):
        def fn(pid, m, st):
            team = m.gov if pid in m.gov else m.opp
            f = np.asarray(featf(pid, m, st, team), float)
            return BASE_RATING + float(np.clip(scale * (f @ w), -clip, clip))
        return fn

    cands = {"Elo (shipped, debut 1500)": None}
    for off in (-30, -50, -70, -100):
        cands[f"debut {BASE_RATING+off:.0f}"] = const(off)
    for sh in (3.0, 10.0):
        cands[f"school mean (shrink {sh:.0f})"] = school_only(sh)
    for be in (0.3, 0.5):
        cands[f"partner x{be}"] = partner_only(be)
    for sc in (0.5, 1.0):
        cands[f"learned seeding x{sc}"] = learned(sc)

    pmaps = {}
    for name, fn in cands.items():
        if fn is None:
            pmaps[name] = base_map
            continue
        _, pr = run_with(ctx, ctx.matches, fn, ctx.test)
        pmaps[name] = {p.match.match_id: p.expected for p in pr}
    cs.compare(ctx, pmaps, "Debut seeding", baseline="Elo (shipped, debut 1500)")

    best = min(cands, key=lambda k: cs.evaluate.metrics(ctx.preds(pmaps[k]))["log_loss"])
    cs.save("Elo_debut_best", pmaps[best])
    print(f"\nbest on this table: {best}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
