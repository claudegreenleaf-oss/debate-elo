"""Does the NUMBER mean anything for a debater with six rounds?

Match prediction and leaderboard trust are different questions, and the band
tables only answer the first. A match involving a newcomer can be easy to call
purely because the opponent is a known veteran - the newcomer's own rating can
be near-noise and the forecast still lands. That is why Elo's accuracy is
actually HIGHEST in the thinnest bands while the rating shown next to those
names is the least trustworthy thing on the site.

Reliability is the right instrument, and it needs no outcome to score against.
Split the matches into two independent halves, rate everybody twice from
scratch, and ask how well the two ratings for the same debater agree. A number
that is reproducible is measuring something; a number that is not is noise
dressed as precision, whatever its predictive record.

Both the raw Elo rating and the speaks-fused rating are scored, because they
differ in exactly the place that matters: forecast-only fusion leaves the stored
rating alone, so if the fused value is the more reproducible one, it is also the
one that belongs on the leaderboard.

    .venv/bin/python tools/cs_reliab.py
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import random

import numpy as np

import coldstart as cs
from cs_speaks import speak_z
from npdl_elo.ratings import run_elo


def spearman(a, b):
    ra = np.argsort(np.argsort(a))
    rb = np.argsort(np.argsort(b))
    return float(np.corrcoef(ra, rb)[0, 1])


def halves(ctx, seed):
    """Two disjoint match streams, each in chronological order."""
    rng = random.Random(seed)
    a, b = [], []
    for m in ctx.matches:
        (a if rng.random() < 0.5 else b).append(m)
    return a, b


def rate(ctx, ms, params, z):
    st, _ = run_elo(ms, params, schools=ctx.schools, leagues=ctx.leagues, speaks=z)
    raw = dict(st.rating)
    fused = {p: st.speak_adj(p, r) for p, r in st.rating.items()}
    return raw, fused, dict(st.games)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--seeds", type=int, default=3)
    args = ap.parse_args()
    ctx = cs.Ctx()
    z = speak_z(ctx)
    sp = json.load(open(f"{cs.DATA}/speak_params.json"))
    params = dataclasses.replace(ctx.params, **sp)
    print(f"fusion params: {sp}")

    BANDS = [(1, 4), (5, 9), (10, 19), (20, 39), (40, 10 ** 9)]
    lab = lambda b: f"{b[0]}-{b[1]}" if b[1] < 10 ** 9 else f"{b[0]}+"
    acc = {lab(b): {"raw": [], "fused": [], "n": []} for b in BANDS}

    for seed in range(args.seeds):
        A, B = halves(ctx, seed)
        ra, fa, ga = rate(ctx, A, params, z)
        rb, fb, gb = rate(ctx, B, params, z)
        common = [p for p in ra if p in rb]
        for b in BANDS:
            sel = [p for p in common if b[0] <= min(ga.get(p, 0), gb.get(p, 0)) <= b[1]]
            if len(sel) < 30:
                continue
            k = lab(b)
            acc[k]["raw"].append(spearman([ra[p] for p in sel], [rb[p] for p in sel]))
            acc[k]["fused"].append(spearman([fa[p] for p in sel], [fb[p] for p in sel]))
            acc[k]["n"].append(len(sel))

    print(f"\nSplit-half reliability, {args.seeds} random splits.")
    print("Spearman between two independent ratings of the same debater.")
    print("Band = rounds available IN EACH HALF, so '5-9' is a debater with")
    print("roughly 10-20 career rounds.\n")
    print(f"  {'rounds/half':<14}{'debaters':>10}{'Elo raw':>12}{'+ speaks':>12}{'gain':>10}")
    print("  " + "-" * 58)
    for b in BANDS:
        k = lab(b)
        if not acc[k]["raw"]:
            continue
        r, f = np.mean(acc[k]["raw"]), np.mean(acc[k]["fused"])
        print(f"  {k:<14}{int(np.mean(acc[k]['n'])):>10,}{r:>12.3f}{f:>12.3f}{f-r:>+10.3f}")
    print("\n  1.0 would mean the two halves agree perfectly. Read the top row as")
    print("  the honest reliability of a thin record's published number.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
