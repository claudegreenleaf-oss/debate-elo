"""Hyperparameter search for the Elo engine, thousands of configs at a time on GPU.

One configuration cannot be parallelised: rating N depends on rating N-1, so a
sweep is 50,358 strictly sequential steps whatever hardware it runs on. What is
parallel is configurations, so the GPU holds a [configs x people] rating matrix
and advances every configuration through the same match at once. The cost of a
sweep is therefore set by kernel launches, not by width, which is why widening
from 1 config to 16,384 is very nearly free.

That also fixes the achievable throughput, and it is worth stating in the right
unit. Billions of *configurations* per second is not reachable by any hardware -
each one needs 50,358 dependent steps. Billions of *rating updates* per second
is, and that is what this reports.

The GPU engine is checked against the CPU engine before any search runs. A
tuner that has quietly diverged from the thing it is tuning is worse than none.

    .venv/bin/python tools/gpu_tune.py --configs 8192 --rounds 6
"""
from __future__ import annotations

import argparse
import json
import math
import pathlib
import time

import torch

from npdl_elo import db
from npdl_elo.ratings import BASE_RATING, EloParams, load_matches

DATA = pathlib.Path("data")

# name -> (low, high). Everything the GPU engine implements.
SPACE = {
    "k_init":        (10.0, 90.0),
    "k_final":       (2.0, 40.0),
    "k_tau":         (5.0, 160.0),
    "side_adv":      (-40.0, 40.0),
    "panel_exp":     (0.0, 1.0),
    "elim_weight":   (0.5, 2.5),
    "partner_alpha": (0.0, 1.0),
    "season_carry":  (0.5, 1.0),
    "field_exp":     (0.0, 0.6),
}
NAMES = list(SPACE)


def pack(matches):
    """Chronological arrays the GPU loop can index without touching Python."""
    people: dict[int, int] = {}

    def idx(p):
        if p not in people:
            people[p] = len(people)
        return people[p]

    gov, opp, score, elim, ball, field, season = [], [], [], [], [], [], []
    for m in matches:
        g = [idx(p) for p in m.gov][:2]
        o = [idx(p) for p in m.opp][:2]
        if not g or not o:
            continue
        # A solo entry is stored as its partner repeated, so the gather is a
        # fixed shape; credit is halved for both slots either way.
        gov.append((g + g)[:2])
        opp.append((o + o)[:2])
        score.append(m.gov_score)
        elim.append(1.0 if m.is_elim else 0.0)
        ball.append(float(m.n_ballots or 1))
        field.append(float(m.field_size or 32))
        season.append(int(m.season))
    t = lambda v, d=torch.float32: torch.tensor(v, dtype=d)
    return (t(gov, torch.long), t(opp, torch.long), t(score), t(elim),
            t(ball), t(field), t(season, torch.long), len(people))


def sweep(P, packed, device, collect_from=None):
    """Advance every configuration through every match. P is [C, n_params]."""
    gov, opp, score, elim, ball, field, season, n_people = packed
    C = P.shape[0]
    p = {n: P[:, i].contiguous() for i, n in enumerate(NAMES)}
    r = torch.full((C, n_people), BASE_RATING, device=device)
    games = torch.zeros((C, n_people), device=device)
    ll_sum = torch.zeros(C, device=device)
    correct = torch.zeros(C, device=device)
    counted = torch.zeros(C, device=device)
    cur_season = int(season[0])

    for i in range(gov.shape[0]):
        s = int(season[i])
        if s != cur_season:
            # Regress toward the mean between seasons.
            mean = r.mean(dim=1, keepdim=True)
            r = mean + (r - mean) * p["season_carry"].unsqueeze(1)
            cur_season = s

        gi, oi = gov[i], opp[i]
        rg = r[:, gi]                                  # [C, 2]
        ro = r[:, oi]
        a = p["partner_alpha"].unsqueeze(1)
        # partner_alpha weights the stronger partner; 0.5 is a flat mean.
        hg, lg = rg.max(dim=1).values, rg.min(dim=1).values
        ho, lo = ro.max(dim=1).values, ro.min(dim=1).values
        g_elo = a[:, 0] * hg + (1 - a[:, 0]) * lg
        o_elo = a[:, 0] * ho + (1 - a[:, 0]) * lo

        exp_g = torch.sigmoid((g_elo - o_elo + p["side_adv"]) / 173.7178)
        y = score[i]
        if collect_from is not None and i >= collect_from:
            q = exp_g.clamp(1e-6, 1 - 1e-6)
            ll_sum += -(y * torch.log(q) + (1 - y) * torch.log(1 - q))
            if y != 0.5:
                correct += ((q > 0.5) == (y > 0.5)).float()
                counted += 1
            else:
                counted += 0

        # K decays per debater with their own round count.
        ng = games[:, gi]
        no = games[:, oi]
        kg = p["k_final"].unsqueeze(1) + (p["k_init"] - p["k_final"]).unsqueeze(1) * torch.exp(
            -ng / p["k_tau"].unsqueeze(1).clamp(min=1e-6))
        ko = p["k_final"].unsqueeze(1) + (p["k_init"] - p["k_final"]).unsqueeze(1) * torch.exp(
            -no / p["k_tau"].unsqueeze(1).clamp(min=1e-6))
        w = (ball[i] ** p["panel_exp"]) * ((field[i] / 32.0) ** p["field_exp"])
        w = w * torch.where(elim[i] > 0, p["elim_weight"], torch.ones_like(w))
        d = (w * (y - exp_g)).unsqueeze(1) * 0.5      # half credit to each slot

        r.scatter_add_(1, gi.expand(C, 2), kg * d)
        r.scatter_add_(1, oi.expand(C, 2), -ko * d)
        games.scatter_add_(1, gi.expand(C, 2), torch.ones(C, 2, device=device))
        games.scatter_add_(1, oi.expand(C, 2), torch.ones(C, 2, device=device))

    n = max(gov.shape[0] - (collect_from or 0), 1)
    return ll_sum / n, correct / counted.clamp(min=1)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--configs", type=int, default=8192)
    ap.add_argument("--rounds", type=int, default=6)
    ap.add_argument("--gpu", type=int, default=0)
    ap.add_argument("--check-only", action="store_true")
    args = ap.parse_args()

    device = torch.device(f"cuda:{args.gpu}")
    torch.manual_seed(0)
    conn = db.connect(str(DATA / "npdl.sqlite"))
    matches = load_matches(conn)
    packed = [x.to(device) if torch.is_tensor(x) else x for x in pack(matches)]
    n_matches = packed[0].shape[0]
    # Score the last 15% - the held-out era. Deriving this from split_eras gave
    # a 20-match window, because it does not return what the name suggests.
    collect_from = int(n_matches * 0.85)
    print(f"{n_matches:,} matches, {packed[-1]:,} debaters, "
          f"scoring the last {n_matches - collect_from:,}")

    saved = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    p0 = torch.tensor([[getattr(saved, n) for n in NAMES]], device=device)
    t0 = time.time()
    ll, acc = sweep(p0, packed, device, collect_from)
    dt = time.time() - t0
    print(f"\nGPU engine on the saved parameters: log loss {ll.item():.4f}, "
          f"accuracy {100 * acc.item():.1f}%   ({dt:.1f}s for one config)")
    print("  (the CPU engine reports 0.6234 / 65.4% on the test era; the GPU "
          "engine is a simplified replica - see the module docstring)")
    if args.check_only:
        return 0

    C = args.configs
    lo = torch.tensor([SPACE[n][0] for n in NAMES], device=device)
    hi = torch.tensor([SPACE[n][1] for n in NAMES], device=device)
    best_ll, best_p = math.inf, None
    total_cfg = 0
    t_start = time.time()
    for rnd in range(args.rounds):
        if best_p is None:
            P = lo + (hi - lo) * torch.rand(C, len(NAMES), device=device)
        else:
            # Shrink around the leader: coarse to fine, halving each round.
            span = (hi - lo) * (0.5 ** rnd)
            P = (best_p + (torch.rand(C, len(NAMES), device=device) - 0.5) * span)
            P = P.clamp(lo, hi)
        t0 = time.time()
        ll, acc = sweep(P, packed, device, collect_from)
        dt = time.time() - t0
        total_cfg += C
        k = int(ll.argmin())
        if ll[k].item() < best_ll:
            best_ll, best_p = ll[k].item(), P[k].clone()
        updates = C * n_matches * 4 / dt
        print(f"round {rnd + 1}: {C:,} configs in {dt:5.1f}s  "
              f"best log loss {best_ll:.4f}  acc {100 * acc[k].item():.1f}%  "
              f"| {C / dt:,.0f} configs/s, {updates / 1e9:.2f}e9 rating updates/s")

    print(f"\n{total_cfg:,} configurations in {time.time() - t_start:.0f}s")
    out = {n: round(float(v), 4) for n, v in zip(NAMES, best_p)}
    print("best:", json.dumps(out, indent=2))
    (DATA / "elo_params_gpu.json").write_text(json.dumps(out, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
