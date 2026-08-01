"""Elo hyperparameter search: CUDA graphs, wide configs, all three GPUs.

The first version ran 545 configs/s and was kernel-launch bound - roughly twenty
tiny kernels per sequential step, 50,357 steps, each launch costing more than
the arithmetic inside it. Two changes fix that:

  CUDA GRAPHS   A chunk of UNROLL consecutive matches is captured once as a
                single graph and then replayed. The captured kernels read their
                match indices from a base offset that lives in GPU memory, so
                the same graph serves every chunk - only the offset changes.
                That turns ~20 launches per match into one replay per chunk.
  BRANCHLESS    The season-carry step used a Python `if`, which a graph cannot
                capture. It is now a per-match multiplier that is 1.0 everywhere
                except at a season boundary, so every step is identical work.

Bounds are much wider than the first search, which pinned four parameters
against its own limits - k_init at 90, elim_weight at 0.5, season_carry at 1.0.
A parameter resting on a bound means the bound was the constraint, not the data.

    .venv/bin/python tools/gpu_tune2.py --gpu 0 --configs 32768 --rounds 10
    .venv/bin/python tools/gpu_tune2.py --all-gpus          # one process each
"""
from __future__ import annotations

import argparse
import json
import math
import os
import pathlib
import subprocess
import sys
import time

import torch

from npdl_elo import config, db
from npdl_elo.ratings import BASE_RATING, EloParams, load_matches

DATA = pathlib.Path("data")

# Deliberately generous. Four parameters pinned against the old limits, so the
# ranges that produced them were the binding constraint rather than the data.
SPACE = {
    "k_init":        (5.0, 260.0),
    "k_final":       (1.0, 120.0),
    "k_tau":         (1.0, 600.0),
    "side_adv":      (-120.0, 120.0),
    "panel_exp":     (-0.5, 2.0),
    "elim_weight":   (0.05, 6.0),
    "partner_alpha": (-0.5, 1.5),
    "season_carry":  (0.0, 1.15),
    "field_exp":     (-0.5, 1.5),
}
NAMES = list(SPACE)


def pack(matches):
    people: dict[int, int] = {}

    def idx(p):
        if p not in people:
            people[p] = len(people)
        return people[p]

    gov, opp, score, weight_elim, ball, field, carry_flag = [], [], [], [], [], [], []
    gmask, omask = [], []
    prev_season = None
    for m in matches:
        g = [idx(p) for p in m.gov][:2]
        o = [idx(p) for p in m.opp][:2]
        if not g or not o:
            continue
        # A one-person entry is padded by repeating the debater, which gives the
        # right TEAM STRENGTH (the mean of a rating with itself is that rating)
        # but the wrong UPDATE: scatter_add would then apply the delta to that
        # person twice and count them two games per round, so their K decayed at
        # double rate. The mask below is what stops the second slot writing.
        gov.append((g + g)[:2]); opp.append((o + o)[:2])
        gmask.append([1.0, 1.0 if len(g) > 1 else 0.0])
        omask.append([1.0, 1.0 if len(o) > 1 else 0.0])
        score.append(m.gov_score)
        weight_elim.append(1.0 if m.is_elim else 0.0)
        ball.append(float(m.n_ballots or 1)); field.append(float(m.field_size or 32))
        carry_flag.append(1.0 if (prev_season is not None and m.season != prev_season) else 0.0)
        prev_season = m.season
    t = lambda v, d=torch.float32: torch.tensor(v, dtype=d)
    return (t(gov, torch.long), t(opp, torch.long), t(score), t(weight_elim),
            t(ball), t(field), t(carry_flag), t(gmask), t(omask), len(people))


class Engine:
    """Holds the state and a captured graph for one chunk of matches."""

    def __init__(self, packed, C, dev, unroll, collect_from):
        (self.gov, self.opp, self.score, self.elim, self.ball, self.field,
         self.carry, self.gmask, self.omask, self.n_people) = packed
        self.C, self.dev, self.unroll = C, dev, unroll
        self.n = self.gov.shape[0]
        self.collect_from = collect_from
        self.base = torch.zeros(1, dtype=torch.long, device=dev)
        self.r = torch.empty(C, self.n_people, device=dev)
        self.games = torch.empty(C, self.n_people, device=dev)
        self.ll = torch.empty(C, device=dev)
        self.hit = torch.empty(C, device=dev)
        self.cnt = torch.empty(C, device=dev)
        self.p = None
        self.graph = None
        self.ones = torch.ones(C, 2, device=dev)
        # Season boundaries, so the carry happens between segments not inside them.
        bounds = [0] + [i for i, f in enumerate(self.carry.tolist()) if f > 0] + [self.n]
        self.segments = list(zip(bounds[:-1], bounds[1:]))

    def reset(self, P):
        # COPY into fixed buffers; never rebind. A CUDA graph captures the
        # ADDRESSES of the tensors it reads, so rebinding self.p to fresh
        # tensors left every replay reading the parameters that happened to be
        # bound at capture time. Every sweep silently re-scored one identical
        # configuration, which is why the search reported nonsense while the
        # single-config verify was fine - verify captures after reset.
        if self.p is None:
            self.p = {n: torch.empty(self.C, device=self.dev) for n in NAMES}
        for i, n in enumerate(NAMES):
            self.p[n].copy_(P[:, i])
        self.r.fill_(BASE_RATING); self.games.zero_()
        self.ll.zero_(); self.hit.zero_(); self.cnt.zero_()

    def _step(self, k, scoring):
        i = self.base + k
        gi = self.gov.index_select(0, i).squeeze(0)
        oi = self.opp.index_select(0, i).squeeze(0)
        y = self.score.index_select(0, i)
        p, C = self.p, self.C

        rg = self.r[:, gi]; ro = self.r[:, oi]
        a = p["partner_alpha"]
        g_elo = a * rg.max(1).values + (1 - a) * rg.min(1).values
        o_elo = a * ro.max(1).values + (1 - a) * ro.min(1).values
        exp_g = torch.sigmoid((g_elo - o_elo + p["side_adv"]) / 173.7178)

        if scoring:
            q = exp_g.clamp(1e-6, 1 - 1e-6)
            self.ll += -(y * torch.log(q) + (1 - y) * torch.log(1 - q))
            dec = (y - 0.5).abs() > 0.24
            self.hit += (((q > 0.5) == (y > 0.5)).float()) * dec
            self.cnt += dec.expand(C)

        ng = self.games[:, gi]; no = self.games[:, oi]
        kt = p["k_tau"].clamp(min=1e-6).unsqueeze(1)
        kd = (p["k_init"] - p["k_final"]).unsqueeze(1)
        kg = p["k_final"].unsqueeze(1) + kd * torch.exp(-ng / kt)
        ko = p["k_final"].unsqueeze(1) + kd * torch.exp(-no / kt)
        w = (self.ball.index_select(0, i).clamp(min=1e-6) ** p["panel_exp"]) * \
            ((self.field.index_select(0, i) / 32.0).clamp(min=1e-6) ** p["field_exp"])
        ew = self.elim.index_select(0, i)
        w = w * ((1 - ew) + ew * p["elim_weight"])
        # Bound the UPDATE, not the rating matrix. Clamping the matrix is a
        # [configs x people] op on every one of 50,357 steps - the same mistake
        # the season carry made, and it cost the same factor. Bounding the delta
        # is O(configs) and does the same job: a divergent configuration stays
        # merely bad instead of turning the whole sweep into NaN.
        d = torch.nan_to_num(w * (y - exp_g), nan=0.0, posinf=0.0, neginf=0.0)
        # NOT halved. The CPU engine moves BOTH partners by the same full
        # delta - "both partners move by the same delta after a round" - so
        # halving it here made the GPU engine a different rating system, which
        # is what its own verify was reporting as a 0.0079 log-loss gap. On one
        # 2v2 round at K=56 the CPU moves each debater 28.81 and this moved
        # them 14.0, exactly half.
        d = d.clamp(-400.0, 400.0).unsqueeze(1)

        gm = self.gmask.index_select(0, i)       # [1,2]: zeroes the padded slot
        om = self.omask.index_select(0, i)
        self.r.scatter_add_(1, gi.expand(C, 2), (kg * d).clamp(-400.0, 400.0) * gm)
        self.r.scatter_add_(1, oi.expand(C, 2), (-ko * d).clamp(-400.0, 400.0) * om)
        self.games.scatter_add_(1, gi.expand(C, 2), self.ones * gm)
        self.games.scatter_add_(1, oi.expand(C, 2), self.ones * om)

    def capture(self):
        """Two graphs: one for the unscored prefix, one for the scored tail."""
        self.graph = {}
        for scoring in (False, True):
            torch.cuda.synchronize()
            s = torch.cuda.Stream()
            s.wait_stream(torch.cuda.current_stream())
            with torch.cuda.stream(s):           # warm-up outside the capture
                for k in range(self.unroll):
                    self._step(k, scoring)
            torch.cuda.current_stream().wait_stream(s)
            g = torch.cuda.CUDAGraph()
            with torch.cuda.graph(g):
                for k in range(self.unroll):
                    self._step(k, scoring)
            self.graph[scoring] = g

    def sweep(self, P):
        """Replay whole-season segments, carrying ratings between them.

        The carry is a full [configs x people] reduction. Making it branchless
        so it could live inside the graph meant running it 50,357 times instead
        of 8, and cost a factor of twenty. It belongs between segments.
        """
        self.reset(P)
        u = self.unroll
        carry = self.p["season_carry"].unsqueeze(1)   # stable buffer
        for seg_i, (lo, hi) in enumerate(self.segments):
            if seg_i:
                mean = self.r.mean(dim=1, keepdim=True)
                self.r.copy_(mean + (self.r - mean) * carry)
            start = lo
            while start + u <= hi:
                self.base.fill_(start)
                self.graph[start + u > self.collect_from].replay()
                start += u
            for k in range(start, hi):          # ragged tail, eagerly
                self.base.fill_(k)
                self._step(0, k >= self.collect_from)
        torch.cuda.synchronize()
        return self.ll / max(self.n - self.collect_from, 1), self.hit / self.cnt.clamp(min=1)


def verify(args) -> int:
    """Score one known configuration on both engines and insist they agree.

    Without this the search is fast at something that is not the rating system.
    The CPU engine implements parameters the GPU one does not, so those are held
    at their disabling defaults on both sides - otherwise the two are not being
    asked the same question.
    """
    from npdl_elo.ratings import load_schools, run_elo

    dev = torch.device(f"cuda:{args.gpu}")
    torch.cuda.set_device(dev)
    conn = db.connect()
    matches = load_matches(conn)
    saved = EloParams(**json.loads(config.data_file("elo_params.json").read_text()))
    # Only what the GPU engine models; everything else at its default, which
    # switches that feature off.
    shared = EloParams(**{k: getattr(saved, k) for k in NAMES})
    print("verifying with:", {k: round(getattr(shared, k), 4) for k in NAMES})

    _, preds = run_elo(matches, shared, schools=load_schools(conn))
    cut = int(len(preds) * 0.85)
    tail = preds[cut:]
    ll = -sum(math.log(max(min(p.expected, 1 - 1e-6), 1e-6)) * p.actual
              + math.log(max(min(1 - p.expected, 1 - 1e-6), 1e-6)) * (1 - p.actual)
              for p in tail) / len(tail)
    dec = [p for p in tail if abs(p.actual - 0.5) > 0.24]
    acc = sum((p.expected > 0.5) == (p.actual > 0.5) for p in dec) / len(dec)
    print(f"  CPU engine : log loss {ll:.6f}  acc {100 * acc:.2f}%  n={len(tail):,}")

    packed = [x.to(dev) if torch.is_tensor(x) else x for x in pack(matches)]
    n = packed[0].shape[0]
    eng = Engine(packed, 1, dev, args.unroll, int(n * 0.85))
    P = torch.tensor([[getattr(shared, k) for k in NAMES]], device=dev)
    eng.reset(P)
    eng.capture()
    g_ll, g_acc = eng.sweep(P)
    print(f"  GPU engine : log loss {g_ll.item():.6f}  acc {100 * g_acc.item():.2f}%  n={n - int(n * 0.85):,}")

    d = abs(g_ll.item() - ll)
    print(f"  difference : {d:.6f} log loss, {abs(g_acc.item() - acc) * 100:.2f}pp accuracy")
    if d > 0.002:
        print("  MISMATCH - the GPU engine is not the rating system. Do not search with it.")
        return 1
    print("  agree")
    return 0


def run_one(args) -> int:
    dev = torch.device(f"cuda:{args.gpu}")
    torch.cuda.set_device(dev)
    torch.manual_seed(args.seed)
    conn = db.connect()
    packed = [x.to(dev) if torch.is_tensor(x) else x for x in pack(load_matches(conn))]
    n = packed[0].shape[0]
    collect_from = int(n * 0.85)
    eng = Engine(packed, args.configs, dev, args.unroll, collect_from)
    print(f"[gpu{args.gpu}] {n:,} matches, {packed[-1]:,} debaters, "
          f"{args.configs:,} configs, unroll {args.unroll}", flush=True)

    saved = EloParams(**json.loads(config.data_file("elo_params.json").read_text()))
    lo = torch.tensor([SPACE[k][0] for k in NAMES], device=dev)
    hi = torch.tensor([SPACE[k][1] for k in NAMES], device=dev)
    eng.reset(lo.unsqueeze(0).repeat(args.configs, 1))
    t0 = time.time(); eng.capture()
    print(f"[gpu{args.gpu}] graphs captured in {time.time()-t0:.1f}s", flush=True)

    best_ll, best_p, total = math.inf, None, 0
    t_start = time.time()
    for rnd in range(args.rounds):
        if best_p is None:
            P = lo + (hi - lo) * torch.rand(args.configs, len(NAMES), device=dev)
            # Widening the bounds by an order of magnitude made uniform sampling
            # useless: 24,576 draws over nine dimensions found log loss 2.53
            # where the narrow search found 0.6345, and then refined around the
            # rubbish. Seed row 0 with the current best-known configuration so
            # the refinement always has somewhere sane to start from.
            P[0] = torch.tensor([getattr(saved, k) for k in NAMES], device=dev)
        else:
            span = (hi - lo) * (0.6 ** rnd)
            P = (best_p + (torch.rand(args.configs, len(NAMES), device=dev) - 0.5) * span).clamp(lo, hi)
        t0 = time.time()
        ll, acc = eng.sweep(P)
        dt = time.time() - t0
        total += args.configs
        ll = torch.nan_to_num(ll, nan=float("inf"), posinf=float("inf"))
        k = int(ll.argmin())
        if math.isfinite(ll[k].item()) and ll[k].item() < best_ll:
            best_ll, best_p = ll[k].item(), P[k].clone()
        print(f"[gpu{args.gpu}] round {rnd+1}: {args.configs:,} in {dt:5.1f}s  "
              f"best {best_ll:.4f}  acc {100*acc[k].item():.1f}%  | "
              f"{args.configs/dt:,.0f} cfg/s, "
              f"{args.configs*n*4/dt/1e9:.2f}e9 updates/s", flush=True)

    if best_p is None:
        print(f"[gpu{args.gpu}] no configuration produced a finite score", flush=True)
        return 1
    out = {"gpu": args.gpu, "log_loss": best_ll, "configs": total,
           "seconds": round(time.time() - t_start, 1),
           "params": {k: round(float(v), 4) for k, v in zip(NAMES, best_p)}}
    pathlib.Path(f"/tmp/gpu_tune_{args.label if args.label is not None else args.gpu}.json").write_text(json.dumps(out, indent=2))
    print(f"[gpu{args.gpu}] done: {json.dumps(out)}", flush=True)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--format", dest="fmt", default=config.DEFAULT_FORMAT,
                    choices=sorted(config.FORMATS),
                    help="which format to tune (default: %(default)s)")
    ap.add_argument("--gpu", type=int, default=0)
    ap.add_argument("--configs", type=int, default=32768)
    ap.add_argument("--rounds", type=int, default=10)
    ap.add_argument("--unroll", type=int, default=64)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--all-gpus", action="store_true")
    ap.add_argument("--label", type=int, default=None)
    ap.add_argument("--verify", action="store_true")
    args = ap.parse_args()
    # Redirect the database, the parameter file and the output to this
    # format before anything opens them.
    config.set_format(args.fmt)

    if args.verify:
        return verify(args)
    if not args.all_gpus:
        return run_one(args)

    # Stale results from a previous run were being read back and reported as
    # this run's, because the children failed and the merge found the old files.
    n_gpu = torch.cuda.device_count()
    for g in range(n_gpu):
        pathlib.Path(f"/tmp/gpu_tune_{g}.json").unlink(missing_ok=True)
    procs = []
    for g in range(n_gpu):
        cmd = [sys.executable, __file__, "--format", args.fmt,
               "--gpu", "0", "--configs", str(args.configs),
               "--rounds", str(args.rounds), "--unroll", str(args.unroll),
               "--seed", str(1000 + g), "--label", str(g)]
        # The box exports CUDA_VISIBLE_DEVICES='' for non-interactive shells, so
        # every child saw no usable device. Each gets exactly one card, and
        # addresses it as cuda:0 within its own view.
        env = dict(os.environ, CUDA_VISIBLE_DEVICES=str(g))
        procs.append(subprocess.Popen(cmd, env=env))
    for p in procs:
        p.wait()
    best = None
    for g in range(n_gpu):
        f = pathlib.Path(f"/tmp/gpu_tune_{g}.json")
        if f.exists():
            r = json.loads(f.read_text())
            if best is None or r["log_loss"] < best["log_loss"]:
                best = r
    if best is None:
        print("every GPU process failed; no result")
        return 1
    if best:
        files = [pathlib.Path(f"/tmp/gpu_tune_{g}.json") for g in range(n_gpu)]
        live = [f for f in files if f.exists()]
        total = sum(json.loads(f.read_text())["configs"] for f in live)
        print(f"\n{total:,} configurations across {len(live)} of {n_gpu} GPUs")
        print(json.dumps(best, indent=2))
        config.data_file("elo_params_gpu.json").write_text(json.dumps(best["params"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
