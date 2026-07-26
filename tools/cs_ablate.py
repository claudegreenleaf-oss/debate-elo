"""Which mechanisms earn their place, and which are just surface area?

The engine has accumulated a lot of machinery. Every piece of it is a way for
the published number to do something a reader will not expect, and none of it
is free: it all has to be explained on the methodology page and defended when
somebody's rank looks wrong.

So each mechanism is switched OFF in turn and the cost measured - not on one
era, and not only on the overall average, but on the top of the table as well,
since that is what gets read. Anything that costs nothing on any of them is
surface area and should go.

Neutral values, not zeroes: turning off K decay means a constant K, not K = 0.

    .venv/bin/python tools/cs_ablate.py
"""
from __future__ import annotations

import json
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
from cs_top import REFERENCE
from npdl_elo.ratings import EloParams, load_speaks, run_elo

_G = {}

# name -> the parameter settings that switch the mechanism off
ABLATIONS = [
    ("K decays with experience", lambda p: {"k_init": p["k_final"]}),
    ("side advantage",           lambda p: {"side_adv": 0.0}),
    ("panel size weighting",     lambda p: {"panel_exp": 0.0}),
    ("season regression",        lambda p: {"season_carry": 1.0}),
    ("elim weighting",           lambda p: {"elim_weight": 1.0,
                                            "elim_depth_exp": 0.0}),
    ("elim DEPTH only",          lambda p: {"elim_depth_exp": 0.0}),
    ("stronger-partner blend",   lambda p: {"partner_alpha": 0.5}),
    ("mismatch damping",         lambda p: {"mismatch_damp": 0.0}),
    ("motion correction",        lambda p: {"motion_shrink": 0.0}),
    ("field size weighting",     lambda p: {"field_exp": 0.0}),
    ("speaker margin target",    lambda p: {"margin_weight": 0.0}),
    ("rust (time since played)", lambda p: {"time_k": 0.0}),
    ("home league",              lambda p: {"home_league_adj": 0.0}),
    ("speaks fusion",            lambda p: {"speak_a": 0.0}),
    ("monotonicity guarantee",   lambda p: {"monotone_result": False}),
]


def _init():
    ctx = cs.Ctx()
    _G["ctx"] = ctx
    _G["z"] = load_speaks(ctx.conn)
    _G["live"] = json.load(open(f"{cs.DATA}/elo_params.json"))
    st, _ = run_elo(ctx.matches, EloParams(**REFERENCE), schools=ctx.schools,
                    leagues=ctx.leagues)
    elig = sorted([p for p, n in st.games.items() if n >= 20],
                  key=lambda p: -st.rating[p])
    _G["t50"], _G["t200"] = set(elig[:50]), set(elig[:200])
    d = sorted({m.date[:10] for m in ctx.matches if m.date})
    _G["cuts"] = [d[int(len(d) * f)] for f in np.arange(0.45, 0.96, 0.05)]


def _score(job):
    label, kw = job
    ctx, z = _G["ctx"], _G["z"]
    P = EloParams(**{**_G["live"], **kw})
    _, pr = run_elo(ctx.matches, P, predict_from=_G["cuts"][0],
                    schools=ctx.schools, leagues=ctx.leagues, speaks=z)
    out = {"all": [], "top200": [], "top50": []}
    for cut in _G["cuts"]:
        y, m0 = int(cut[:4]), int(cut[5:7]) + 6
        end = f"{y + (m0 - 1) // 12}-{(m0 - 1) % 12 + 1:02d}-01"
        sel = [q for q in pr if cut <= q.match.date[:10] < end]
        for key, grp in (("all", None), ("top200", _G["t200"]), ("top50", _G["t50"])):
            v = sel if grp is None else [
                q for q in sel if any(p in grp for p in q.match.gov + q.match.opp)]
            st = cs.evaluate.metrics(v)
            if st.get("n", 0) >= 60:
                out[key].append(st["accuracy"])
    return label, {k: float(np.mean(v)) if v else float("nan")
                   for k, v in out.items()}


def main():
    _init()
    live = dict(_G["live"])
    jobs = [("(nothing removed)", {})] + [
        (name, fn(live)) for name, fn in ABLATIONS]
    with ProcessPoolExecutor(min(len(jobs), os.cpu_count() or 4),
                             initializer=_init) as ex:
        res = list(ex.map(_score, jobs))
    base = dict(res)["(nothing removed)"]

    rows = []
    for label, d in res:
        if label == "(nothing removed)":
            continue
        rows.append((base["all"] - d["all"], base["top200"] - d["top200"],
                     base["top50"] - d["top50"], label))
    rows.sort()

    print(f"  cost of REMOVING each mechanism (positive = it was earning its "
          f"place)\n")
    print(f"  {'mechanism':<28}{'all':>9}{'top-200':>10}{'top-50':>10}")
    print("  " + "-" * 57)
    for da, d200, d50, label in rows:
        print(f"  {label:<28}{100*da:>+8.2f}%{100*d200:>+9.2f}%{100*d50:>+9.2f}%")
    print(f"\n  baseline: all {100*base['all']:.2f}%, "
          f"top-200 {100*base['top200']:.2f}%, top-50 {100*base['top50']:.2f}%")
    print("  Negative in every column means the engine is better WITHOUT it.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
