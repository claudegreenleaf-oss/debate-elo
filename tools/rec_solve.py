"""Recover win-loss records from pairings alone, by MAP estimation.

Exact combinatorial recovery fails: only 80.4% of powermatched pairs share a
record, and the excess pull-ups scale with field size rather than bracket parity
(tools/rec_cascade.py), because Tabroom treats a pull-up as a cheap penalty
(1e4*gap^8) next to a side violation (1e8). So bracket membership is a soft
preference, not a partition.

Instead: search over match outcomes for the assignment that best explains the
observed powermatched pairings, and measure how much of the truth that recovers.
"""
import random
import sys

sys.path.insert(0, "tools")
import rec_load  # noqa: E402

POWERED = rec_load.POWERED


class Event:
    """Flattened match list plus the constraints the pairings impose."""

    def __init__(self, rounds):
        self.rounds = rounds
        self.matches = []          # (round_idx, a, b, true_winner_or_None)
        for ri, rd in enumerate(rounds):
            for a, b, win in rd["pairs"]:
                self.matches.append((ri, a, b, win))
        self.byes = [(ri, e) for ri, rd in enumerate(rounds) for e in rd["byes"]]
        # a round's pairing constrains the records produced by all earlier rounds
        self.constrained = [ri for ri, rd in enumerate(rounds)
                            if ri > 0 and rd["type"] in POWERED]
        self.last_constrained = max(self.constrained) if self.constrained else -1
        self.entries = sorted({e for _, a, b, _ in self.matches for e in (a, b)}
                              | {e for _, e in self.byes})
        self.idx = {e: i for i, e in enumerate(self.entries)}

    def usable(self):
        return (len(self.constrained) >= 1 and len(self.entries) >= 8
                and all(m[3] is not None for m in self.matches))

    def records_after(self, x, upto):
        """x[m] = 1 if matches[m][1] (a) won, else 0."""
        w = [0.0] * len(self.entries)
        for m, (ri, a, b, _) in enumerate(self.matches):
            if ri >= upto:
                continue
            w[self.idx[a if x[m] else b]] += 1
        for ri, e in self.byes:
            if ri < upto:
                w[self.idx[e]] += 1
        return w

    def cost(self, x):
        """Penalty for record gaps across observed powermatched pairs."""
        c = 0.0
        for ri in self.constrained:
            w = self.records_after(x, ri)
            for a, b, _ in self.rounds[ri]["pairs"]:
                g = abs(w[self.idx[a]] - w[self.idx[b]])
                c += g * g
        return c

    def truth(self):
        return [1 if win == a else 0 for _, a, b, win in self.matches]


def anneal(ev, anchors, rng, iters=None, restarts=3):
    n = len(ev.matches)
    iters = iters or max(4000, 60 * n)
    best, best_c = None, float("inf")
    for _ in range(restarts):
        x = [anchors.get(m, rng.randint(0, 1)) for m in range(n)]
        c = ev.cost(x)
        T0, T1 = 2.0, 0.02
        for it in range(iters):
            m = rng.randrange(n)
            if m in anchors:
                continue
            x[m] ^= 1
            c2 = ev.cost(x)
            T = T0 * (T1 / T0) ** (it / iters)
            if c2 <= c or rng.random() < pow(2.718281828, -(c2 - c) / T):
                c = c2
            else:
                x[m] ^= 1
            if c == 0:
                break
        if c < best_c:
            best, best_c = list(x), c
    return best, best_c


def score(ev, x, truth):
    """Accuracy on the portion the pairings can constrain."""
    lim = ev.last_constrained
    idxs = [m for m, (ri, *_ ) in enumerate(ev.matches) if ri < lim]
    if not idxs:
        return None
    match_acc = sum(x[m] == truth[m] for m in idxs) / len(idxs)
    wt = ev.records_after(truth, lim)
    wx = ev.records_after(x, lim)
    rec_exact = sum(a == b for a, b in zip(wt, wx)) / len(wt)
    mae = sum(abs(a - b) for a, b in zip(wt, wx)) / len(wt)
    # a global flip is a known symmetry; report the better orientation
    xf = [1 - v for v in x]
    match_acc = max(match_acc, sum(xf[m] == truth[m] for m in idxs) / len(idxs))
    return match_acc, rec_exact, mae, len(idxs), len(wt)
