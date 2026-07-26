"""Does fixing newcomers actually improve veterans? The upper bound.

The argument is that better cold-start estimates must lift the whole table,
because experienced debaters keep having to play inexperienced ones: if a
newcomer is carried too low, the veteran who beats them is credited too much,
and that error is baked into the veteran's rating forever.

The mechanism is real. Its SIZE is an empirical question, and the honest way to
bound it is to grant the newcomers a perfect rating and see what the veterans
gain. So every debater under twenty rounds is carried at their career-end
rating - which reads the future and is therefore unusable in production, but is
exactly the right instrument here, because no achievable cold-start method can
beat it.

The 40+ band is the measurement. Both debaters in those matches have at least
forty rounds, so neither is being substituted at prediction time; their ratings
differ from the shipped engine's ONLY through the history of updates they
accumulated against thin opponents. Whatever shows up in that column is the
entire spillover, at its theoretical maximum.

    .venv/bin/python tools/cs_spill.py
"""
from __future__ import annotations

import argparse
import dataclasses

import coldstart as cs
from npdl_elo.ratings import BASE_RATING, run_elo


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--thresh", type=int, default=20)
    args = ap.parse_args()
    ctx = cs.Ctx()

    state, base = run_elo(ctx.matches, ctx.params, predict_from=ctx.test,
                          schools=ctx.schools, leagues=ctx.leagues)
    oracle = state.rating
    print(f"oracle = career-end rating of {len(oracle):,} debaters "
          f"(reads the future by construction; that is the point)")

    # Carry every thin record at the oracle, in the update path as well as the
    # forecast, by routing it through the speaks channel at full weight.
    z = {}
    for m in ctx.matches:
        for p in m.gov + m.opp:
            z[(m.match_id, p)] = oracle.get(p, BASE_RATING) - BASE_RATING
    kw = dict(speak_gamma=1.0, speak_a=1.0, speak_ke=1e12, speak_ks=0.0,
              speak_in_update=True, speak_max_games=args.thresh)
    _, orc = run_elo(ctx.matches, dataclasses.replace(ctx.params, **kw),
                     predict_from=ctx.test, schools=ctx.schools,
                     leagues=ctx.leagues, speaks=z,
                     debut=lambda pid, m, st: oracle.get(pid, BASE_RATING))

    ids = {p.match.match_id for p in base} & {p.match.match_id for p in orc}
    pm = {"Elo (shipped)": {p.match.match_id: p.expected for p in base if p.match.match_id in ids},
          f"thin (<{args.thresh}) carried at ORACLE":
              {p.match.match_id: p.expected for p in orc if p.match.match_id in ids}}
    cs.compare(ctx, pm, "Spillover upper bound", baseline="Elo (shipped)")

    print(f"\nRead the 40+ column only. Both debaters there have 40+ rounds, so")
    print(f"neither is substituted at prediction time - the difference is purely")
    print(f"the veterans' own ratings having been built against correctly-rated")
    print(f"opponents. That is the ceiling on the spillover argument.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
