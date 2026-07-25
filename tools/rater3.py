"""Does modelling the judge improve on Elo? Asked without leaking this time.

rater2.py initialised debater strengths from the FINAL Elo ratings, which are
computed over every match including the ones being scored. Its Elo baseline hit
75.5% - above the ~71.2% noise ceiling, which is the signature of leakage, and
the reason its numbers were unusable.

The fix is to take the strength estimate from where it is already causal. The
Elo engine emits, for every match, the probability it believed BEFORE that match
was played (Pred.expected). Feeding that in gives a strength difference that
cannot know the result:

    P(judge j votes government) = sigmoid(disc_j * (logit(p_elo) + bias_j / S))

disc_j and bias_j are fitted on the training era only and frozen. The Elo
numbers this is compared against are the same forward-chained ones that produce
the published 65.4%, so for once the two sides are measuring the same thing.

    .venv/bin/python tools/rater3.py --gpu 1
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import pathlib

import torch

from npdl_elo import db
from npdl_elo.ratings import EloParams, load_matches, load_schools, run_elo

DATA = pathlib.Path("data")
S = 173.7178
EPS = 1e-6


def metrics(p, y):
    p = p.clamp(EPS, 1 - EPS)
    ll = -(y * torch.log(p) + (1 - y) * torch.log(1 - p)).mean().item()
    dec = (y == 0) | (y == 1)
    acc = ((p > 0.5) == (y > 0.5))[dec].float().mean().item() if dec.any() else float("nan")
    return ll, acc, int(dec.sum())


def to_rounds(p_ballot, mid, mres, order):
    """P(government takes the round) from independent per-judge probabilities."""
    by = collections.defaultdict(list)
    for p, m in zip(p_ballot.tolist(), mid.tolist()):
        by[m].append(p)
    ps, ys = [], []
    for m in order:
        v = by.get(m)
        if not v:
            continue
        dist = [1.0]
        for q in v:
            nxt = [0.0] * (len(dist) + 1)
            for i, w in enumerate(dist):
                nxt[i] += w * (1 - q)
                nxt[i + 1] += w * q
            dist = nxt
        need = len(v) / 2.0
        ps.append(sum(w for k, w in enumerate(dist) if k > need)
                  + 0.5 * sum(w for k, w in enumerate(dist) if k == need))
        ys.append(mres[m])
    return torch.tensor(ps), torch.tensor(ys)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu", type=int, default=1)
    ap.add_argument("--epochs", type=int, default=400)
    ap.add_argument("--batch", type=int, default=8192)
    args = ap.parse_args()
    dev = torch.device(f"cuda:{args.gpu}" if torch.cuda.is_available() else "cpu")

    conn = db.connect(str(DATA / "npdl.sqlite"))
    matches = load_matches(conn)
    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    _, preds = run_elo(matches, params, schools=load_schools(conn))
    # Elo's belief BEFORE each match - causal by construction.
    p_elo = {id(pr.match): pr.expected for pr in preds}
    seen_of = {id(pr.match): pr.min_games for pr in preds}
    print(f"{len(preds):,} causal Elo predictions")

    entry_people = collections.defaultdict(list)
    for r in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        entry_people[r["entry_id"]].append(r["person_id"])
    # Match carries person ids, not entry ids, so the government entry comes
    # from the matches table and the ballot is translated to a gov-perspective
    # result here rather than assumed.
    gov_entry = {r["match_id"]: r["gov_entry"]
                 for r in conn.execute("SELECT match_id, gov_entry FROM matches")}
    ballots = collections.defaultdict(list)
    for r in conn.execute("SELECT match_id, judge_id, won, entry_id FROM ballots"
                          " WHERE judge_id IS NOT NULL AND won IS NOT NULL"):
        ballots[r["match_id"]].append((r["judge_id"], r["won"], r["entry_id"]))

    judges: dict[int, int] = {}
    mid_of: dict[int, int] = {}
    lg, jj, yy, mm, mres, morder, mseen = [], [], [], [], {}, [], []
    for m in matches:
        pe = p_elo.get(id(m))
        if pe is None:
            continue
        rows = ballots.get(m.match_id) or []
        if not rows:
            continue
        k = mid_of.setdefault(m.match_id, len(mid_of))
        if k == len(morder):
            morder.append(k); mres[k] = float(m.gov_score); mseen.append(seen_of[id(m)])
        lo = math.log(min(max(pe, EPS), 1 - EPS) / (1 - min(max(pe, EPS), 1 - EPS)))
        for jid_, won, entry in rows:
            won_gov = won if entry == gov_entry.get(m.match_id) else 1 - won
            if won_gov not in (0, 1):
                continue
            lg.append(lo); jj.append(judges.setdefault(jid_, len(judges)))
            yy.append(float(won_gov)); mm.append(k)
    n = len(yy)
    print(f"{n:,} ballots over {len(morder):,} rounds, {len(judges):,} judges")

    T = lambda v, d=torch.float32: torch.tensor(v, dtype=d, device=dev)
    lg, jj, yy, mm = T(lg), T(jj, torch.long), T(yy), T(mm, torch.long)
    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)
    va_r = sorted(set(mm[va].tolist())); te_r = sorted(set(mm[te].tolist()))

    # Elo alone on the same rounds - the honest number to beat.
    with torch.no_grad():
        base = torch.sigmoid(lg)
    for name, sl, order in (("validation", va, va_r), ("test", te, te_r)):
        p, y = to_rounds(base[sl].cpu(), mm[sl].cpu(), mres, order)
        ll, acc, k = metrics(p, y)
        print(f"  Elo alone, {name:10} n={k:,}  log loss {ll:.4f}  acc {100*acc:.1f}%")

    best = None
    for lam in (0.01, 0.05, 0.2, 1.0):
        torch.manual_seed(0)
        bias = torch.zeros(len(judges), device=dev, requires_grad=True)
        u = torch.zeros(len(judges), device=dev, requires_grad=True)
        gain = torch.ones(1, device=dev, requires_grad=True)
        opt = torch.optim.Adam([bias, u, gain], lr=0.02)
        best_va, stall, snap = math.inf, 0, None
        for ep in range(args.epochs):
            perm = torch.randperm(a, device=dev)
            for s in range(0, a, args.batch):
                idx = perm[s:s + args.batch]
                opt.zero_grad()
                disc = 0.25 + 3.75 * torch.sigmoid(u[jj[idx]])
                z = disc * (gain * lg[idx] + bias[jj[idx]] / S)
                loss = torch.nn.functional.binary_cross_entropy_with_logits(z, yy[idx])
                loss = loss + lam * ((bias / S) ** 2).mean() + lam * (u ** 2).mean()
                loss.backward(); opt.step()
            if ep % 4 == 3:
                with torch.no_grad():
                    d = 0.25 + 3.75 * torch.sigmoid(u[jj[va]])
                    z = d * (gain * lg[va] + bias[jj[va]] / S)
                    p, y = to_rounds(torch.sigmoid(z).cpu(), mm[va].cpu(), mres, va_r)
                    ll, _, _ = metrics(p, y)
                if ll < best_va - 1e-5:
                    best_va, stall = ll, 0
                    snap = (bias.detach().clone(), u.detach().clone(), gain.detach().clone())
                else:
                    stall += 1
                    if stall >= 5:
                        break
        print(f"  lam {lam:<5} validation round log loss {best_va:.4f}  ({ep+1} epochs)")
        if best is None or best_va < best[0]:
            best = (best_va, lam, snap)

    _, lam, (bias, u, gain) = best
    disc = 0.25 + 3.75 * torch.sigmoid(u)
    print(f"\nchosen lam {lam},  global gain on the Elo logit {gain.item():.3f}")
    with torch.no_grad():
        z = disc[jj[te]] * (gain * lg[te] + bias[jj[te]] / S)
        p, y = to_rounds(torch.sigmoid(z).cpu(), mm[te].cpu(), mres, te_r)
        ll, acc, k = metrics(p, y)
        print(f"  rater model, test n={k:,}  log loss {ll:.4f}  acc {100*acc:.1f}%")
        z0 = gain * lg[te]
        p0, y0 = to_rounds(torch.sigmoid(z0).cpu(), mm[te].cpu(), mres, te_r)
        ll0, acc0, _ = metrics(p0, y0)
        print(f"  same gain, judges ignored     log loss {ll0:.4f}  acc {100*acc0:.1f}%")

    seen = torch.zeros(len(judges), device=dev)
    seen.scatter_add_(0, jj[tr], torch.ones(a, device=dev))
    busy = seen >= 20
    print(f"\n{int(busy.sum()):,} judges with >=20 training ballots")
    print(f"  side bias      : sd {bias[busy].std():.1f} rating points, "
          f"range {bias[busy].min():+.0f} to {bias[busy].max():+.0f}")
    print(f"  discrimination : mean {disc[busy].mean():.2f}, sd {disc[busy].std():.2f}, "
          f"range {disc[busy].min():.2f} to {disc[busy].max():.2f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
