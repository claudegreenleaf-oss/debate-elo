"""MAP record recovery: Elo prior x pairing likelihood.

    cost(x) = beta * sum_over_powermatched_pairs (record gap)^2
              - sum_over_matches log P_elo(outcome)

Elo probabilities are `Pred.expected` from ratings.run_elo -- the model's belief
*before* that match, forward-chained, so it never sees the result it is used to
recover. beta=0 is Elo alone; beta=inf is pairings alone.

Flipping one match shifts two teams' records in every later round, so the search
keeps per-round record vectors and updates only the affected pair terms: O(rounds)
per move instead of O(entries*rounds).
"""
import json
import math
import random
import sqlite3
import sys

sys.path.insert(0, "tools")
sys.path.insert(0, ".")
import rec_load  # noqa: E402
import rec_solve  # noqa: E402


def elo_predictions(db="data/npdl.sqlite", params_path="data/elo_params.json"):
    """(round_id, frozenset{entry_a, entry_b}) -> P(entry_a wins), time-of-match."""
    from npdl_elo import ratings

    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row          # load_matches indexes rows by name
    matches = ratings.load_matches(con)
    with open(params_path) as fh:
        raw = json.load(fh)
    fields = {f for f in ratings.EloParams.__dataclass_fields__}
    params = ratings.EloParams(**{k: v for k, v in raw.items() if k in fields})
    schools = ratings.load_schools(con)
    try:
        speaks = ratings.load_speaks(con)
    except Exception:
        speaks = None
    _, preds = ratings.run_elo(matches, params, schools=schools, speaks=speaks)

    ent = {}
    for mid, rid, gov, opp in con.execute(
        "select match_id, round_id, gov_entry, opp_entry from matches"
    ):
        ent[int(mid)] = (int(rid), int(gov), int(opp))

    out = {}
    for p in preds:
        row = ent.get(int(p.match.match_id))
        if not row:
            continue
        rid, gov, opp = row
        out[(rid, frozenset((gov, opp)))] = (gov, float(p.expected))
    return out


class Problem:
    """One event, with per-match Elo log-odds and the pairing constraints."""

    def __init__(self, ev, elo, floor=1e-3):
        self.ev = ev
        self.n = len(ev.matches)
        # logit prior: + favours entry `a` (matches[m][1]) winning
        self.prior = [0.0] * self.n
        self.covered = [False] * self.n
        for m, (ri, a, b, _) in enumerate(ev.matches):
            rid = ev.rounds[ri]["id"]
            hit = elo.get((rid, frozenset((a, b))))
            if hit is None:
                continue
            gov, p_gov = hit
            p_a = p_gov if gov == a else 1.0 - p_gov
            p_a = min(max(p_a, floor), 1 - floor)
            self.prior[m] = math.log(p_a / (1 - p_a))
            self.covered[m] = True
        # per constrained round: the pairs, and which matches precede it
        self.cr = ev.constrained
        self.pair_of = []      # [round] -> {entry_index: (partner_index, pair_id)}
        for ri in self.cr:
            d = {}
            for pid, (a, b, _) in enumerate(ev.rounds[ri]["pairs"]):
                ia, ib = ev.idx[a], ev.idx[b]
                d[ia] = (ib, pid)
                d[ib] = (ia, pid)
            self.pair_of.append(d)

    def init_state(self, x):
        ev = self.ev
        self.w = [ev.records_after(x, ri) for ri in self.cr]
        self.gap = []
        for k, ri in enumerate(self.cr):
            w = self.w[k]
            g = [(w[ev.idx[a]] - w[ev.idx[b]]) ** 2
                 for a, b, _ in ev.rounds[ri]["pairs"]]
            self.gap.append(g)

    def pair_cost(self):
        return sum(sum(g) for g in self.gap)

    def delta(self, x, m, beta):
        """Change in cost from flipping match m, and the gap updates to apply."""
        ev = self.ev
        ri0, a, b, _ = ev.matches[m]
        ia, ib = ev.idx[a], ev.idx[b]
        # x[m]==1 means a won; flipping moves one win from a to b (or back)
        da, db = (-1, +1) if x[m] else (+1, -1)
        updates = []
        dpair = 0.0
        for k, ri in enumerate(self.cr):
            if ri <= ri0:
                continue
            w = self.w[k]
            po = self.pair_of[k]
            touched = set()
            for idx in (ia, ib):
                if idx in po:
                    touched.add(po[idx][1])
            for pid in touched:
                aa, bb, _ = ev.rounds[ri]["pairs"][pid]
                iaa, ibb = ev.idx[aa], ev.idx[bb]
                wa = w[iaa] + (da if iaa == ia else db if iaa == ib else 0)
                wb = w[ibb] + (da if ibb == ia else db if ibb == ib else 0)
                ng = (wa - wb) ** 2
                dpair += ng - self.gap[k][pid]
                updates.append((k, pid, ng))
        dprior = (self.prior[m] if x[m] else -self.prior[m])
        # flipping away from `a` removes +prior[m]; cost = -loglik so sign flips
        return beta * dpair + dprior, updates, (ia, ib, da, db)

    def apply(self, updates, moved):
        ia, ib, da, db = moved
        for k, pid, ng in updates:
            self.gap[k][pid] = ng
        for k, ri in enumerate(self.cr):
            if ri <= self.cur_round:
                continue
            self.w[k][ia] += da
            self.w[k][ib] += db

    def cost(self, x, beta):
        c = beta * self.pair_cost()
        for m in range(self.n):
            c += -(self.prior[m] if x[m] else -self.prior[m])
        return c


def solve(prob, beta, rng, iters=None, restarts=4, anchors=None):
    anchors = anchors or {}
    n = prob.n
    free = [m for m in range(n) if m not in anchors]
    if not free:
        return [anchors.get(m, 0) for m in range(n)]
    iters = iters or max(20000, 400 * n)
    best, best_c = None, float("inf")
    for r in range(restarts):
        if r == 0:
            x = [anchors.get(m, 1 if prob.prior[m] >= 0 else 0) for m in range(n)]
        else:
            x = [anchors.get(m, rng.randint(0, 1)) for m in range(n)]
        prob.init_state(x)
        c = prob.cost(x, beta)
        T0, T1 = 4.0, 0.02
        for it in range(iters):
            m = rng.choice(free)
            prob.cur_round = prob.ev.matches[m][0]
            d, updates, moved = prob.delta(x, m, beta)
            if d <= 0 or rng.random() < math.exp(-d / (T0 * (T1 / T0) ** (it / iters))):
                prob.apply(updates, moved)
                x[m] ^= 1
                c += d
        if c < best_c:
            best, best_c = list(x), c
    return best
