"""Rater-aware rating, done properly this time.

The first attempt scored 53.3% and was reported as a failure of the idea. It was
not - it was four failures of mine, all fixed here:

  1. UNDERFIT. 400 full-batch Adam steps for 12,270 free strengths. The tell was
     that deleting the judge parameters changed nothing, so the strengths had
     never learned either. Now: minibatch Adam, early-stopped on a validation
     era, typically a few hundred passes over the data.
  2. COLD START. Strengths began at zero and had to rediscover Elo from nothing.
     Now they start AT the Elo rating, so the fit only has to learn what Elo
     cannot express - the judges.
  3. RUNAWAY DISCRIMINATION. exp() let a judge reach 48.97. Now discrimination
     is bounded into [0.25, 4] by construction rather than by penalty.
  4. UNFAIR SCORING. Ballot accuracy was compared against Elo's round accuracy.
     A panel that splits contributes ballots that are unpredictable BY
     DEFINITION, so ballot-level accuracy has a lower ceiling than round-level
     and the two numbers were never comparable. Everything is now scored on
     rounds: individual judge probabilities are combined into P(majority) and
     compared against the round result, exactly as Elo is judged.

The model itself is unchanged, a two-parameter item-response model with the
judge as the item:

    P(judge j votes government) = sigmoid(disc_j * (r_gov - r_opp + side + bias_j) / S)

    .venv/bin/python tools/rater2.py --gpu 1
"""
from __future__ import annotations

import argparse
import collections
import itertools
import math
import pathlib

import torch

from npdl_elo import db

DATA = pathlib.Path("data")
S = 173.7178


def load(conn):
    entry_people = collections.defaultdict(list)
    for r in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        entry_people[r["entry_id"]].append(r["person_id"])
    elo = {r["person_id"]: r["elo"]
           for r in conn.execute("SELECT person_id, elo FROM debater_ratings")}

    q = """SELECT b.judge_id, b.won, b.entry_id, m.match_id, m.gov_entry,
                  m.opp_entry, m.gov_score
           FROM ballots b JOIN matches m ON m.match_id = b.match_id
           WHERE b.judge_id IS NOT NULL AND b.won IS NOT NULL
           ORDER BY m.sort_key, m.match_id"""
    people, judges, matches = {}, {}, {}
    gov, opp, jid, y, mid, mres = [], [], [], [], [], []
    for r in conn.execute(q):
        g, o = entry_people.get(r["gov_entry"]) or [], entry_people.get(r["opp_entry"]) or []
        if not g or not o:
            continue
        won_gov = r["won"] if r["entry_id"] == r["gov_entry"] else 1 - r["won"]
        if won_gov not in (0, 1):
            continue
        gi = [people.setdefault(p, len(people)) for p in g][:2]
        oi = [people.setdefault(p, len(people)) for p in o][:2]
        if r["match_id"] not in matches:
            matches[r["match_id"]] = len(matches)
            mres.append(float(r["gov_score"]))
        gov.append((gi + gi)[:2]); opp.append((oi + oi)[:2])
        jid.append(judges.setdefault(r["judge_id"], len(judges)))
        y.append(float(won_gov)); mid.append(matches[r["match_id"]])
    init = [0.0] * len(people)
    for p, i in people.items():
        init[i] = elo.get(p, 1500.0) - 1500.0
    return gov, opp, jid, y, mid, mres, init, len(judges)


def round_scores(p_ballot, mid, mres, keep_rounds):
    """Combine per-ballot probabilities into P(government takes the round).

    Ballots on one panel are treated as conditionally independent given the
    strengths, which is what the model says. For a panel of k, that is the
    probability of winning a majority - computed exactly by convolving the
    per-judge Bernoullis rather than approximated.
    """
    by_round = collections.defaultdict(list)
    for p, m in zip(p_ballot.tolist(), mid.tolist()):
        by_round[m].append(p)
    out_p, out_y = [], []
    for m, ps in by_round.items():
        if m not in keep_rounds:
            continue
        dist = [1.0]
        for p in ps:                                   # convolve Bernoullis
            nxt = [0.0] * (len(dist) + 1)
            for i, w in enumerate(dist):
                nxt[i] += w * (1 - p)
                nxt[i + 1] += w * p
            dist = nxt
        need = len(ps) / 2.0
        out_p.append(sum(w for k, w in enumerate(dist) if k > need)
                     + 0.5 * sum(w for k, w in enumerate(dist) if k == need))
        out_y.append(mres[m])
    return torch.tensor(out_p), torch.tensor(out_y)


def metrics(p, y):
    p = p.clamp(1e-6, 1 - 1e-6)
    ll = -(y * torch.log(p) + (1 - y) * torch.log(1 - p)).mean().item()
    dec = (y == 0) | (y == 1)
    acc = ((p > 0.5) == (y > 0.5))[dec].float().mean().item() if dec.any() else float("nan")
    return ll, acc, int(dec.sum())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--gpu", type=int, default=1)
    ap.add_argument("--epochs", type=int, default=300)
    ap.add_argument("--batch", type=int, default=16384)
    args = ap.parse_args()
    dev = torch.device(f"cuda:{args.gpu}" if torch.cuda.is_available() else "cpu")

    conn = db.connect(str(DATA / "npdl.sqlite"))
    gov, opp, jid, y, mid, mres, init, n_judges = load(conn)
    n = len(y)
    T = lambda v, d=torch.long: torch.tensor(v, dtype=d, device=dev)
    gov, opp, jid, y, mid = T(gov), T(opp), T(jid), T(y, torch.float32), T(mid)
    init_t = T(init, torch.float32)
    print(f"{n:,} ballots, {len(init):,} debaters, {n_judges:,} judges, "
          f"{len(mres):,} rounds")

    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)
    va_rounds = set(mid[va].tolist()); te_rounds = set(mid[te].tolist())
    mres_t = mres

    # Elo alone, scored on exactly the same rounds - the number to beat.
    with torch.no_grad():
        base = torch.sigmoid((init_t[gov].mean(1) - init_t[opp].mean(1)) / S)
    for name, sl, keep in (("validation", va, va_rounds), ("test", te, te_rounds)):
        p, yy = round_scores(base[sl].cpu(), mid[sl].cpu(), mres_t, keep)
        ll, acc, k = metrics(p, yy)
        print(f"  Elo alone, {name:10} rounds n={k:,}  log loss {ll:.4f}  acc {100*acc:.1f}%")

    best = None
    for lam in (0.01, 0.05, 0.2):
        torch.manual_seed(0)
        # Start AT Elo; the fit only has to learn what Elo cannot express.
        r = (init_t.clone()).requires_grad_(True)
        bias = torch.zeros(n_judges, device=dev, requires_grad=True)
        u = torch.zeros(n_judges, device=dev, requires_grad=True)
        side = torch.zeros(1, device=dev, requires_grad=True)
        opt = torch.optim.Adam([{"params": [r], "lr": 2.0},
                                {"params": [bias], "lr": 2.0},
                                {"params": [u, side], "lr": 0.02}])
        g_tr, o_tr, j_tr, y_tr = gov[tr], opp[tr], jid[tr], y[tr]
        best_va, stall, snap = math.inf, 0, None
        for ep in range(args.epochs):
            perm = torch.randperm(a, device=dev)
            for s in range(0, a, args.batch):
                k = perm[s:s + args.batch]
                opt.zero_grad()
                # Bounded by construction: exp() previously let a judge reach 49.
                disc = 0.25 + 3.75 * torch.sigmoid(u[j_tr[k]])
                z = disc * (r[g_tr[k]].mean(1) - r[o_tr[k]].mean(1) + side + bias[j_tr[k]]) / S
                loss = torch.nn.functional.binary_cross_entropy_with_logits(z, y_tr[k])
                loss = loss + lam * (bias ** 2).mean() / S + lam * (u ** 2).mean()
                loss.backward()
                opt.step()
            if ep % 5 == 4 or ep == args.epochs - 1:
                with torch.no_grad():
                    d = 0.25 + 3.75 * torch.sigmoid(u[jid[va]])
                    zz = d * (r[gov[va]].mean(1) - r[opp[va]].mean(1) + side + bias[jid[va]]) / S
                    p, yy = round_scores(torch.sigmoid(zz).cpu(), mid[va].cpu(), mres_t, va_rounds)
                    ll, acc, _ = metrics(p, yy)
                if ll < best_va - 1e-5:
                    best_va, stall = ll, 0
                    snap = (r.detach().clone(), bias.detach().clone(),
                            u.detach().clone(), side.detach().clone())
                else:
                    stall += 1
                    if stall >= 6:
                        break
        print(f"  lam {lam:<5} best validation round log loss {best_va:.4f} "
              f"({ep + 1} epochs)")
        if best is None or best_va < best[0]:
            best = (best_va, lam, snap)

    _, lam, (r, bias, u, side) = best
    disc = 0.25 + 3.75 * torch.sigmoid(u)
    print(f"\nchosen lam {lam}")
    with torch.no_grad():
        d = disc[jid[te]]
        zz = d * (r[gov[te]].mean(1) - r[opp[te]].mean(1) + side + bias[jid[te]]) / S
        p, yy = round_scores(torch.sigmoid(zz).cpu(), mid[te].cpu(), mres_t, te_rounds)
        ll, acc, k = metrics(p, yy)
        print(f"  rater model, test rounds n={k:,}  log loss {ll:.4f}  acc {100*acc:.1f}%")
        zz0 = (r[gov[te]].mean(1) - r[opp[te]].mean(1) + side) / S
        p0, yy0 = round_scores(torch.sigmoid(zz0).cpu(), mid[te].cpu(), mres_t, te_rounds)
        ll0, acc0, _ = metrics(p0, yy0)
        print(f"  same strengths, judges ignored     log loss {ll0:.4f}  acc {100*acc0:.1f}%")

    seen = torch.zeros(n_judges, device=dev)
    seen.scatter_add_(0, jid[tr], torch.ones(a, device=dev))
    busy = seen >= 20
    print(f"\n{int(busy.sum()):,} judges with >=20 training ballots")
    print(f"  side bias      : sd {bias[busy].std():.1f} rating points, "
          f"range {bias[busy].min():+.0f} to {bias[busy].max():+.0f}")
    print(f"  discrimination : mean {disc[busy].mean():.2f}, sd {disc[busy].std():.2f}, "
          f"range {disc[busy].min():.2f} to {disc[busy].max():.2f}")
    print(f"  global side advantage: {side.item():+.1f} rating points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
