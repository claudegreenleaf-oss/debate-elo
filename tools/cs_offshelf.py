"""Every published rating system I can get hold of, scored band by band.

The old bakeoff answered "which engine is best overall" and Elo won. That is a
different question from the one here: overall is an average dominated by the
81.7% of matches involving somebody inexperienced, so a system could win overall
while being beaten in every band that matters, or lose overall while being the
right choice for newcomers.

Two families are represented that the old bakeoff had no answer for:

  TrueSkill Through Time  - the batch smoother behind TrueSkill 2. Where online
      TrueSkill only ever propagates information forward, TTT passes messages
      BACKWARD in time as well: beating someone who later turns out to be strong
      retroactively raises your estimate of how good you were then. That is
      exactly the missing information for a debater with six rounds, so if any
      off-the-shelf method wins here it should be this one.
  Uncertainty-aware prediction - Elo predicts from a point estimate. Glicko-2,
      TrueSkill and TTT all widen the predicted distribution when either side is
      poorly known, which should show up as better log loss (calibration) at low
      experience even if accuracy is unchanged.

    .venv/bin/python tools/cs_offshelf.py
"""
from __future__ import annotations

import argparse
import math
import time
from statistics import NormalDist

import coldstart as cs
from npdl_elo.ratings import GlickoParams, run_elo, run_glicko
from npdl_elo.whr import WHR, WHRParams, _days

ND = NormalDist()


def elo(ctx):
    _, pr = run_elo(ctx.matches, ctx.params, predict_from=ctx.test,
                    schools=ctx.schools, leagues=ctx.leagues)
    return {p.match.match_id: p.expected for p in pr}


def glicko(ctx):
    _, pr, _, _ = run_glicko(ctx.matches, GlickoParams(side_adv=ctx.params.side_adv),
                       predict_from=ctx.test)
    return {p.match.match_id: p.expected for p in pr}


def trueskill_engine(ctx):
    import trueskill
    env = trueskill.TrueSkill(mu=25.0, sigma=25 / 3, beta=25 / 6, tau=25 / 300,
                              draw_probability=0.02)
    R, out = {}, {}
    get = lambda p: R.setdefault(p, env.create_rating())
    for m in ctx.matches:
        t1, t2 = [get(p) for p in m.gov], [get(p) for p in m.opp]
        denom = math.sqrt((len(t1) + len(t2)) * env.beta ** 2
                          + sum(r.sigma ** 2 for r in t1 + t2))
        if m.date[:10] >= ctx.test:
            dmu = sum(r.mu for r in t1) - sum(r.mu for r in t2)
            out[m.match_id] = ND.cdf(dmu / denom) if denom else 0.5
        ranks = [0, 1] if m.gov_score > 0.5 else ([1, 0] if m.gov_score < 0.5 else [0, 0])
        n1, n2 = env.rate([{p: R[p] for p in m.gov}, {p: R[p] for p in m.opp}], ranks=ranks)
        R.update(n1); R.update(n2)
    return out


def openskill_engine(ctx, model_name):
    import openskill.models as om
    model = getattr(om, model_name)()
    R, out = {}, {}
    get = lambda p: R.setdefault(p, model.rating(name=str(p)))
    for m in ctx.matches:
        t1, t2 = [get(p) for p in m.gov], [get(p) for p in m.opp]
        if m.date[:10] >= ctx.test:
            out[m.match_id] = model.predict_win([t1, t2])[0]
        ranks = [0, 1] if m.gov_score > 0.5 else ([1, 0] if m.gov_score < 0.5 else [0, 0])
        res = model.rate([t1, t2], ranks=ranks)
        for pid, r in zip(m.gov, res[0]):
            R[pid] = r
        for pid, r in zip(m.opp, res[1]):
            R[pid] = r
    return out


def ttt_engine(ctx, block_days=45, iters=12, sigma=6.0, beta=1.0, gamma=0.03):
    """TrueSkill Through Time, forward-chained.

    TTT is a smoother, not an online filter, so it has to be refitted. The rule
    that keeps it honest: a block is predicted from a fit that contains only
    matches strictly before it. The backward pass may rewrite history all it
    likes within that window - it can never see the round it is forecasting.
    """
    import trueskillthroughtime as T

    def build(games):
        comp = [[[str(p) for p in m.gov], [str(p) for p in m.opp]] for m in games]
        # results are scores, higher wins; a split panel is an explicit draw.
        res = [[m.gov_score, 1.0 - m.gov_score] for m in games]
        times = [int(_days(m.date)) for m in games]
        h = T.History(composition=comp, results=res, times=times,
                      sigma=sigma, beta=beta, gamma=gamma, p_draw=0.02)
        h.convergence(iterations=iters, verbose=False)
        return h

    def skills(h, cutoff):
        """Latest posterior for each agent at or before `cutoff` (days)."""
        cur = {}
        for name, curve in h.learning_curves().items():
            best = None
            for t, g in curve:
                if t <= cutoff:
                    best = g
                else:
                    break
            if best is not None:
                cur[name] = (best.mu, best.sigma)
        return cur

    blocks = {}
    for m in ctx.test_matches:
        blocks.setdefault(int(_days(m.date)) // block_days, []).append(m)

    out, history = {}, list(ctx.train)
    for k in sorted(blocks):
        blk = blocks[k]
        h = build(history)
        cutoff = max(int(_days(m.date)) for m in history)
        sk = skills(h, cutoff)
        for m in blk:
            g = [sk.get(str(p), (0.0, sigma)) for p in m.gov]
            o = [sk.get(str(p), (0.0, sigma)) for p in m.opp]
            dmu = sum(x[0] for x in g) - sum(x[0] for x in o)
            var = sum(x[1] ** 2 for x in g + o) + (len(g) + len(o)) * beta ** 2
            out[m.match_id] = ND.cdf(dmu / math.sqrt(var)) if var > 0 else 0.5
        history.extend(blk)
        print(f"    ttt block {k}: {len(blk):,} matches, history {len(history):,}",
              flush=True)
    return out


def whr_engine(ctx, static=False, block_days=7):
    import json as _json
    import os
    p = f"{cs.DATA}/whr_search.json"
    best = (_json.load(open(p))[0]["params"] if os.path.exists(p)
            else {"w2": 6e-4, "side_adv": -30.0, "virtual_games": 0.5, "prior_var": 2.0})
    if static:
        model = WHR(WHRParams(side_adv=best["side_adv"], virtual_games=1.0,
                              prior_var=best["prior_var"], tolerance=1e-5), static=True)
    else:
        model = WHR(WHRParams(**best, tolerance=1e-5))
    model.add(ctx.train)
    model.fit(iterations=200)
    blocks = {}
    for m in ctx.test_matches:
        blocks.setdefault(int(_days(m.date)) // block_days, []).append(m)
    out = {}
    for k in sorted(blocks):
        blk = blocks[k]
        for m in blk:
            out[m.match_id] = model.predict(m.gov, m.opp)
        model.add(blk)
        model.fit(iterations=8)
    return out


ENGINES = {
    "Elo (tuned)": elo,
    "Glicko-2": glicko,
    "TrueSkill": trueskill_engine,
    "TTT (smoother)": ttt_engine,
    "WHR": whr_engine,
    "Bradley-Terry (static)": lambda c: whr_engine(c, static=True),
    "OpenSkill PlackettLuce": lambda c: openskill_engine(c, "PlackettLuce"),
    "OpenSkill BTFull": lambda c: openskill_engine(c, "BradleyTerryFull"),
    "OpenSkill ThurstoneM": lambda c: openskill_engine(c, "ThurstoneMostellerFull"),
}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", nargs="*", default=None)
    args = ap.parse_args()

    ctx = cs.Ctx()
    print(f"{len(ctx.matches):,} matches | test era from {ctx.test} "
          f"| {len(ctx.test_matches):,} test matches")

    pmaps = {}
    for name, fn in ENGINES.items():
        if args.only and not any(a.lower() in name.lower() for a in args.only):
            continue
        t = time.time()
        try:
            pmaps[name] = fn(ctx)
            cs.save(name.replace(" ", "_").replace("(", "").replace(")", ""), pmaps[name])
            print(f"  {name:<26} {len(pmaps[name]):>7,} preds  {time.time()-t:>6.0f}s",
                  flush=True)
        except Exception as e:
            print(f"  {name:<26} FAILED: {type(e).__name__}: {e}", flush=True)

    cs.compare(ctx, pmaps, "Published rating systems")


if __name__ == "__main__":
    raise SystemExit(main())
