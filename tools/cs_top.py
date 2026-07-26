"""Accuracy where it is actually read: the top of the table.

Every figure quoted so far is a mean over all 50,357 rounds, and 82% of those
involve somebody with under twenty rounds. That makes the headline metric an
average over the part of the table nobody looks at, and it is why several
changes that improved it were still wrong - and why one that mattered enormously
(ratings inflating for debaters who had left) was invisible to it entirely.

Two subsets are scored here, both chosen so that no configuration can define
its own test set:

  top vs top       each side fielding at least one debater from a FIXED top
                   100, taken once from the pre-session configuration and held
                   constant for every candidate. Letting each config pick its
                   own top 100 would score each on the rounds it already
                   agrees with. Requiring all four to be top-100 leaves
                   nothing - the best debaters mostly play everyone else.
  top involved     any top-100 debater in the round at all.
  deep elims       quarterfinals or later, by rooms. Model-free by
                   construction, and these are the rounds that decide who ends
                   up at the top.

Scored across rolling windows, since a single era over so few rounds is noise.

    .venv/bin/python tools/cs_top.py
"""
from __future__ import annotations

import dataclasses
import json
import os
from concurrent.futures import ProcessPoolExecutor

import numpy as np

import coldstart as cs
from npdl_elo.ratings import EloParams, load_speaks, run_elo

# The configuration in place before any of this session's work - used only to
# fix the top-100 membership, never scored as a candidate here.
REFERENCE = dict(
    k_init=72.0, k_final=32.0, k_tau=90.0, side_adv=-10.0, panel_exp=0.25,
    season_carry=1.15, elim_weight=0.5, partner_alpha=0.8, mismatch_damp=1.0,
    motion_shrink=50.0, field_exp=0.25, prior_kappa=0.0, margin_weight=0.6,
    margin_ramp=20.0, judge_exp_weight=0.0, judge_parli_weight=3.0,
    time_k=0.15, time_cap=3.0, home_league_adj=50.0)

_G = {}


def _init():
    ctx = cs.Ctx()
    _G["ctx"] = ctx
    _G["z"] = load_speaks(ctx.conn)
    _G["live"] = json.load(open(f"{cs.DATA}/elo_params.json"))
    st, _ = run_elo(ctx.matches, EloParams(**REFERENCE), schools=ctx.schools,
                    leagues=ctx.leagues)
    elig = [p for p, n in st.games.items() if n >= 20]
    _G["top"] = set(sorted(elig, key=lambda p: -st.rating[p])[:100])
    d = sorted({m.date[:10] for m in ctx.matches if m.date})
    _G["cuts"] = [d[int(len(d) * f)] for f in np.arange(0.45, 0.96, 0.05)]


def _score(job):
    label, kw = job
    ctx, z, top = _G["ctx"], _G["z"], _G["top"]
    P = EloParams(**{**_G["live"], **kw})
    acc = {"all": [[], []], "top vs top": [[], []], "top involved": [[], []],
           "deep elim": [[], []]}
    for cut in _G["cuts"]:
        y, m0 = int(cut[:4]), int(cut[5:7]) + 6
        end = f"{y + (m0 - 1) // 12}-{(m0 - 1) % 12 + 1:02d}-01"
        _, pr = run_elo(ctx.matches, P, predict_from=cut, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        sel = [q for q in pr if cut <= q.match.date[:10] < end]
        subs = {
            "all": sel,
            "top vs top": [q for q in sel
                           if any(p in top for p in q.match.gov)
                           and any(p in top for p in q.match.opp)],
            "top involved": [q for q in sel
                             if any(p in top for p in q.match.gov + q.match.opp)],
            "deep elim": [q for q in sel if q.match.is_elim
                          and 0 < q.match.elim_sections <= 4],
        }
        for k, v in subs.items():
            st = cs.evaluate.metrics(v)
            if st.get("n", 0) >= 60:
                acc[k][0].append(st["accuracy"])
                acc[k][1].append(st["n"])
    return label, {k: (float(np.mean(v[0])) if v[0] else float("nan"),
                       int(np.sum(v[1])), len(v[0])) for k, v in acc.items()}


# speak_ke sets how fast the speaks estimate fades as a win record grows. The
# first pass showed speaks helping enormously overall and HURTING top-vs-top,
# so the question is whether a faster fade keeps the cold-start gain while
# leaving two established debaters alone.
CANDIDATES = [
    ("live (speak_ke 12)", {}),
    ("panel 1.0 + depth 0.3", {"panel_exp": 1.0, "elim_depth_exp": 0.3}),
    ("speak_ke 6", {"speak_ke": 6.0}),
    ("speak_ke 4", {"speak_ke": 4.0}),
    ("speak_ke 2", {"speak_ke": 2.0}),
    ("speak_ke 4 + panel/depth", {"speak_ke": 4.0, "panel_exp": 1.0,
                                  "elim_depth_exp": 0.3}),
    ("speak_ke 2 + panel/depth", {"speak_ke": 2.0, "panel_exp": 1.0,
                                  "elim_depth_exp": 0.3}),
    ("speaks off entirely", {"speak_a": 0.0}),
]


def main():
    with ProcessPoolExecutor(min(len(CANDIDATES), os.cpu_count() or 4),
                             initializer=_init) as ex:
        res = list(ex.map(_score, CANDIDATES))
    base = dict(res)["live (speak_ke 12)"]
    print(f"  {'configuration':<24}{'all':>9}{'top vs top':>12}"
          f"{'top involved':>14}{'deep elim':>11}{'d top-v-top':>13}")
    print("  " + "-" * 84)
    for label, d in res:
        a, t, i, e = (d["all"][0], d["top vs top"][0], d["top involved"][0],
                      d["deep elim"][0])
        dt = t - base["top vs top"][0]
        mark = "" if label.startswith("live") else f"{100*dt:>+9.2f}pp"
        print(f"  {label:<24}{100*a:>8.2f}%{100*t:>11.2f}%{100*i:>13.2f}%"
              f"{100*e:>10.2f}%{mark:>13}")
    n = dict(res)["live (speak_ke 12)"]
    print(f"\n  rounds scored: all {n['all'][1]:,}, top vs top "
          f"{n['top vs top'][1]:,}, top involved {n['top involved'][1]:,}, "
          f"deep elim {n['deep elim'][1]:,}")
    print("  top-100 membership is fixed from the pre-session engine, so no")
    print("  candidate is scored on a field it selected for itself.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
