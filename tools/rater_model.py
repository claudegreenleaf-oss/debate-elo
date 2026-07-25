"""A paired-comparison model that rates the judges as well as the debaters.

Every rating system in this repo treats a ballot as ground truth about who was
better. That is where the ceiling comes from: 56.3% of three-judge panels split,
so the "truth" the model is fitted to disagrees with itself in more than half of
the rounds where we can see it disagree.

This one models the ballot instead of the result. Each ballot is one judge's
decision, and a judge has two parameters of their own:

    bias_j       how far toward government that judge leans, in rating points
    disc_j       how sharply they separate teams - their discrimination. A low
                 value is a judge whose ballots look close to a coin flip
                 regardless of the gap; a high value is a judge who reliably
                 picks the stronger team.

    P(judge j votes government) = sigmoid(disc_j * (r_gov - r_opp + side + bias_j) / S)

That is a Rasch/two-parameter item-response model with the judge as the item,
fitted jointly over debater strengths by gradient descent on the GPU. It is the
one family the earlier bakeoff did not try: Elo, Glicko-2, WHR, Bradley-Terry,
TrueSkill, OpenSkill and mElo all model the competitors only.

Two honest cautions, both handled below:
  - A judge seen a handful of times will happily claim an enormous bias. Both
    judge parameters are shrunk toward the population, hard, and the shrinkage
    strength is chosen on the validation era rather than picked.
  - Fitting judges on the same ballots we score would be circular. Judge
    parameters are fitted on the training era only and frozen; the test era uses
    them as given, exactly as a live model would.

    .venv/bin/python tools/rater_model.py --epochs 60
"""
from __future__ import annotations

import argparse
import collections
import math
import pathlib

import torch

from npdl_elo import db

DATA = pathlib.Path("data")
S = 173.7178          # the Elo logistic scale, kept so ratings stay comparable


def load(conn):
    """Ballot-level rows in chronological order: who judged, who won, who debated."""
    q = """
      SELECT b.ballot_id, b.judge_id, b.won, b.entry_id,
             m.match_id, m.gov_entry, m.opp_entry, m.sort_key
      FROM ballots b JOIN matches m ON m.match_id = b.match_id
      WHERE b.judge_id IS NOT NULL AND b.won IS NOT NULL
      ORDER BY m.sort_key, m.match_id"""
    entry_people = collections.defaultdict(list)
    for r in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        entry_people[r["entry_id"]].append(r["person_id"])

    people, judges = {}, {}
    gov, opp, jid, y = [], [], [], []
    for r in conn.execute(q):
        g = entry_people.get(r["gov_entry"]) or []
        o = entry_people.get(r["opp_entry"]) or []
        if not g or not o:
            continue
        # b.won is from the perspective of b.entry_id, so translate to gov.
        won_gov = r["won"] if r["entry_id"] == r["gov_entry"] else 1 - r["won"]
        if won_gov not in (0, 1):
            continue
        gi = [people.setdefault(p, len(people)) for p in g][:2]
        oi = [people.setdefault(p, len(people)) for p in o][:2]
        gov.append((gi + gi)[:2])
        opp.append((oi + oi)[:2])
        jid.append(judges.setdefault(r["judge_id"], len(judges)))
        y.append(float(won_gov))
    return gov, opp, jid, y, len(people), len(judges)


def fit(dev, gov, opp, jid, y, n_people, n_judges, tr, va,
        lam_bias, lam_disc, epochs, lr):
    """Joint MAP fit of debater strengths and judge parameters on the train era."""
    r = torch.zeros(n_people, device=dev, requires_grad=True)
    bias = torch.zeros(n_judges, device=dev, requires_grad=True)
    # disc is parameterised in log space so it cannot go negative - a judge who
    # systematically picks the weaker team is not a thing we want to fit.
    logdisc = torch.zeros(n_judges, device=dev, requires_grad=True)
    side = torch.zeros(1, device=dev, requires_grad=True)
    opt = torch.optim.Adam([r, bias, logdisc, side], lr=lr)

    g_tr, o_tr, j_tr, y_tr = (t[tr] for t in (gov, opp, jid, y))
    for ep in range(epochs):
        opt.zero_grad()
        diff = r[g_tr].mean(1) - r[o_tr].mean(1) + side
        z = torch.exp(logdisc[j_tr]) * (diff + bias[j_tr]) / S
        loss = torch.nn.functional.binary_cross_entropy_with_logits(z, y_tr)
        # Shrink judges toward the population, and debaters toward the mean.
        loss = (loss + lam_bias * (bias ** 2).mean()
                     + lam_disc * (logdisc ** 2).mean()
                     + 1e-6 * (r ** 2).mean())
        loss.backward()
        opt.step()
    return r.detach(), bias.detach(), logdisc.detach(), side.detach()


def score(r, bias, logdisc, side, gov, opp, jid, y, sl, use_judge=True):
    with torch.no_grad():
        g, o, j, yy = (t[sl] for t in (gov, opp, jid, y))
        diff = r[g].mean(1) - r[o].mean(1) + side
        z = (torch.exp(logdisc[j]) * (diff + bias[j]) / S) if use_judge else (diff / S)
        p = torch.sigmoid(z).clamp(1e-6, 1 - 1e-6)
        ll = -(yy * torch.log(p) + (1 - yy) * torch.log(1 - p)).mean()
        acc = ((p > 0.5) == (yy > 0.5)).float().mean()
        return ll.item(), acc.item(), int(yy.numel())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--epochs", type=int, default=400)
    ap.add_argument("--lr", type=float, default=0.05)
    ap.add_argument("--gpu", type=int, default=1)
    args = ap.parse_args()
    dev = torch.device(f"cuda:{args.gpu}" if torch.cuda.is_available() else "cpu")

    conn = db.connect(str(DATA / "npdl.sqlite"))
    gov, opp, jid, y, n_people, n_judges = load(conn)
    n = len(y)
    print(f"{n:,} ballots, {n_people:,} debaters, {n_judges:,} judges")
    counts = collections.Counter(jid)
    print(f"judges with >=10 ballots: {sum(1 for v in counts.values() if v >= 10):,}"
          f"   median ballots per judge: {sorted(counts.values())[len(counts)//2]}")

    T = lambda v, d=torch.long: torch.tensor(v, dtype=d, device=dev)
    gov, opp, jid, y = T(gov), T(opp), T(jid), T(y, torch.float32)
    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)

    best = None
    for lam_bias in (0.003, 0.01, 0.03, 0.1):
        for lam_disc in (0.01, 0.1, 0.5):
            p = fit(dev, gov, opp, jid, y, n_people, n_judges, tr, va,
                    lam_bias, lam_disc, args.epochs, args.lr)
            ll, acc, _ = score(*p, gov, opp, jid, y, va)
            print(f"  lam_bias {lam_bias:<6} lam_disc {lam_disc:<5} "
                  f"val log loss {ll:.4f}  acc {100*acc:.1f}%")
            if best is None or ll < best[0]:
                best = (ll, lam_bias, lam_disc, p)

    ll, lam_bias, lam_disc, p = best
    print(f"\nchosen on validation: lam_bias {lam_bias}, lam_disc {lam_disc}")
    r, bias, logdisc, side = p
    for label, use in (("with judge parameters", True),
                       ("same fit, judges ignored", False)):
        ll, acc, k = score(r, bias, logdisc, side, gov, opp, jid, y, te, use)
        print(f"  test {label:26} n={k:,}  log loss {ll:.4f}  acc {100*acc:.1f}%")

    disc = torch.exp(logdisc)
    seen = torch.zeros(n_judges, device=dev)
    seen.scatter_add_(0, jid[tr], torch.ones(a, device=dev))
    busy = seen >= 20
    print(f"\njudges with >=20 training ballots: {int(busy.sum()):,}")
    print(f"  side bias  (rating points): mean {bias[busy].mean():+.1f}, "
          f"sd {bias[busy].std():.1f}, range {bias[busy].min():+.0f} to {bias[busy].max():+.0f}")
    print(f"  discrimination            : mean {disc[busy].mean():.2f}, "
          f"sd {disc[busy].std():.2f}, range {disc[busy].min():.2f} to {disc[busy].max():.2f}")
    print(f"  side advantage overall    : {side.item():+.1f} rating points")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
