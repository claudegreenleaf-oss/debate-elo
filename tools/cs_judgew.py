"""Two extensions to speaks fusion: whose scores count, and for how long.

1. WHOSE. A z-score from a judge who has sat three hundred ballots is a better
   read on a debater than one from a parent judging their first tournament, and
   the fusion currently treats them identically. Scores from judges with at
   least `judge_min` prior ballots are multiplied by `judge_mult`, which raises
   both the score's pull AND the evidence count behind it - so an experienced
   panel makes a thin record less thin, not just differently placed. The prior
   count is strictly before the tournament in question, so nothing about the
   round leaks into its own weight.

2. FOR HOW LONG. `speak_ke` already decays the fusion smoothly in the length of
   the win record. Whether a hard cutoff on top of that helps is a separate
   question with a different shape, so `speak_max_games` is fitted here rather
   than assumed - including 0, meaning no cutoff at all.

Everything is chosen on the validation era and reported once on the test era,
then band by band. A gain that lives in one band and is paid for in another is
not a gain, and only the band table shows that.

    .venv/bin/python tools/cs_judgew.py
"""
from __future__ import annotations

import argparse
import dataclasses
import itertools
import json
import os
from concurrent.futures import ProcessPoolExecutor

import coldstart as cs
from npdl_elo.ratings import load_speaks, run_elo

_G = {}


def _init():
    _G["ctx"] = cs.Ctx()
    _G["sp"] = {}


def _speaks(jmin, jmult):
    key = (jmin, jmult)
    if key not in _G["sp"]:
        _G["sp"][key] = load_speaks(_G["ctx"].conn, judge_min=jmin, judge_mult=jmult)
    return _G["sp"][key]


def _score(job):
    jmin, jmult, kw = job
    ctx = _G["ctx"]
    z = _speaks(jmin, jmult)
    _, pr = run_elo(ctx.matches, dataclasses.replace(ctx.params, **kw),
                    predict_from=ctx.val, schools=ctx.schools,
                    leagues=ctx.leagues, speaks=z)
    val = [q for q in pr if ctx.val <= q.match.date[:10] < ctx.test]
    return jmin, jmult, kw, cs.evaluate.metrics(val)["log_loss"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--workers", type=int, default=min(48, os.cpu_count() or 8))
    args = ap.parse_args()
    ctx = cs.Ctx()
    base_sp = json.load(open(f"{cs.DATA}/speak_params.json"))
    print(f"starting from the fitted fusion: {base_sp}")

    judge = [(0, 1.0)] + [(m, x) for m, x in itertools.product(
        (20, 50, 100, 200, 400), (0.6, 0.8, 1.25, 1.6, 2.2))]
    engine = [dict(speak_gamma=g, speak_a=a, speak_ke=ke, speak_ks=ks,
                   speak_max_games=mx)
              for g, a, ke, ks, mx in itertools.product(
                  (200.0, 260.0, 320.0), (0.9, 1.0), (6.0, 12.0, 25.0),
                  (1.0, 2.0, 4.0), (0, 10, 20, 30, 50, 80))]
    jobs = [(jm, jx, kw) for (jm, jx) in judge for kw in engine]
    print(f"{len(judge)} judge-weight settings x {len(engine)} engine settings "
          f"= {len(jobs):,} fits on {args.workers} workers")

    with ProcessPoolExecutor(args.workers, initializer=_init) as ex:
        res = list(ex.map(_score, jobs, chunksize=8))
    res.sort(key=lambda r: r[3])

    print("\ntop of the validation search:")
    for jm, jx, kw, v in res[:6]:
        jw = "off" if jx == 1.0 else f">={jm} ballots x{jx}"
        print(f"  {v:.5f}  judge {jw:<22} "
              f"gamma {kw['speak_gamma']:.0f} a {kw['speak_a']} ke {kw['speak_ke']:.0f} "
              f"ks {kw['speak_ks']:.0f} cutoff {kw['speak_max_games']}")
    jm, jx, kw, _ = res[0]

    # Best setting with judge weighting switched OFF, to separate the two ideas.
    plain = next(r for r in res if r[1] == 1.0)
    # ... and the best with no hard cutoff, likewise.
    nocut = next(r for r in res if r[2]["speak_max_games"] == 0)

    variants = {}
    for label, (a_jm, a_jx, a_kw) in (
        ("Elo (shipped)", (0, 1.0, {})),
        ("fusion, as committed", (0, 1.0, base_sp)),
        ("fusion, cutoff fitted", (plain[0], plain[1], plain[2])),
        ("fusion, no cutoff", (nocut[0], nocut[1], nocut[2])),
        ("fusion + judge weighting", (jm, jx, kw)),
    ):
        z = load_speaks(ctx.conn, judge_min=a_jm, judge_mult=a_jx) if a_kw else None
        _, pr = run_elo(ctx.matches, dataclasses.replace(ctx.params, **a_kw),
                        predict_from=ctx.test, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        variants[label] = {p.match.match_id: p.expected for p in pr}
    cs.compare(ctx, variants, "Judge weighting and a fitted cutoff",
               baseline="Elo (shipped)")

    print(f"\nchosen: judge_min={jm} judge_mult={jx} {kw}")
    edges = []
    if kw["speak_max_games"] in (0, 80):
        edges.append("speak_max_games")
    if jx in (0.6, 2.2):
        edges.append("judge_mult")
    if jm in (20, 400) and jx != 1.0:
        edges.append("judge_min")
    if edges:
        print(f"  NOTE: {edges} sit at a grid edge")
    json.dump({**kw, "judge_min": jm, "judge_mult": jx},
              open(f"{cs.DATA}/speak_params2.json", "w"), indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
