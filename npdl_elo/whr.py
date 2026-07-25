"""Whole-History Rating for parliamentary debate.

Elo and Glicko are *incremental*: each result nudges a rating, and an early
result is never revisited. That is a poor fit for debate, where half the field
has fewer than twenty-five rounds and a debater's first tournament is usually
rated against opponents whose own ratings were still guesses at the time.

Whole-History Rating (Coulom, 2008) fits the entire history at once instead.
Every debater has a strength that varies over time, and the whole trajectory is
estimated jointly by maximising

    log P(all results | strengths)  +  log P(strengths)

so evidence flows *backwards* as well as forwards: beating someone in October
who turns out to be excellent by March retroactively raises the October rating.
The prior is a Wiener process - strength drifts as a random walk, at a rate
``w2`` per day - which is what stops the fit from simply overfitting each
result.

Adapting it to this data needs three departures from the textbook version:

*Two-person teams.* WHR is defined for one-on-one games. A team's log-strength
here is the mean of its members', so the derivative with respect to either
partner carries a factor of one half and the update splits between them.

*Ballots, not wins.* A panel gives a 3-0 or a 2-1, which is exactly a sequence
of Bernoulli trials, so a match enters the likelihood as ``w`` wins and ``l``
losses rather than a single binary outcome. Nothing has to be invented to
handle split decisions.

*Side advantage.* Government and opposition do not win equally often, so a
constant sits in the log-odds, the same way home advantage does in the original.

The optimiser is Coulom's: cyclic Newton updates, one debater at a time. Because
the Wiener prior only couples *consecutive* appearances, each debater's Hessian
is tridiagonal and their whole trajectory solves in linear time.
"""
from __future__ import annotations

import logging
import math
from collections import defaultdict
from dataclasses import dataclass
from datetime import date as _date

from .ratings import BASE_RATING, Match

log = logging.getLogger(__name__)

# log-strength -> the familiar 400-point scale
SCALE = 400.0 / math.log(10.0)   # 173.7178
MIN_DT = 1.0                     # days; two same-day tournaments still drift a little


@dataclass(frozen=True)
class WHRParams:
    w2: float = 0.0003        # Wiener drift variance per day, in log-strength units
    side_adv: float = 0.0     # government advantage, in rating points
    prior_var: float = 1.0    # variance of a debater's *initial* strength
    virtual_games: float = 2.0  # drawn ballots vs an average opponent, per appearance
    iterations: int = 60
    tolerance: float = 1e-4
    max_step: float = 0.5     # damping, in log-strength units


def _sigmoid(x: float) -> float:
    if x >= 0:
        z = math.exp(-x)
        return 1.0 / (1.0 + z)
    z = math.exp(x)
    return z / (1.0 + z)


_EPOCH = _date(2000, 1, 1).toordinal()


def _days(date: str) -> float:
    """Days since 2000-01-01, from a 'YYYY-MM-DD...' string."""
    try:
        return float(
            _date(int(date[0:4]), int(date[5:7]), int(date[8:10])).toordinal() - _EPOCH
        )
    except (ValueError, IndexError, TypeError):
        return 0.0


class WHR:
    """A fitted whole-history rating over a set of matches."""

    def __init__(self, params: WHRParams = WHRParams(), static: bool = False):
        self.params = params
        # ``static`` collapses every appearance onto one node, which turns the
        # model into plain regularised Bradley-Terry: one strength per debater,
        # no time variation. Useful as the control that shows how much the
        # whole-history machinery is actually buying.
        self.static = static
        # player -> sorted list of day-stamps at which they competed
        self.days: dict[int, list[float]] = {}
        self.index: dict[int, dict[float, int]] = {}
        self.r: dict[int, list[float]] = {}
        # player -> list of (time_index, match_ref, is_gov)
        self.appearances: dict[int, list[tuple[int, int, bool]]] = defaultdict(list)
        self.matches: list[tuple] = []   # (gov, gi, opp, oi, w, l)

    # --- building ----------------------------------------------------------

    def add(self, matches: list[Match]) -> None:
        """Register matches, extending each debater's timeline."""
        stamps: dict[int, set[float]] = defaultdict(set)
        for m in matches:
            t = 0.0 if self.static else _days(m.date)
            for pid in m.gov + m.opp:
                stamps[pid].add(t)

        for pid, ts in stamps.items():
            merged = sorted(set(self.days.get(pid, [])) | ts)
            old_r = dict(zip(self.days.get(pid, []), self.r.get(pid, [])))
            self.days[pid] = merged
            self.index[pid] = {t: i for i, t in enumerate(merged)}
            # Warm-start: keep what is already known, interpolate the rest.
            self.r[pid] = [old_r.get(t, self._nearest(old_r, t)) for t in merged]

        for m in matches:
            t = 0.0 if self.static else _days(m.date)
            gi = [self.index[p][t] for p in m.gov]
            oi = [self.index[p][t] for p in m.opp]
            w = m.gov_ballots if hasattr(m, "gov_ballots") else m.gov_score * m.n_ballots
            total = m.n_ballots
            ref = len(self.matches)
            self.matches.append((m.gov, gi, m.opp, oi, w, total - w))
            for pid, i in zip(m.gov, gi):
                self.appearances[pid].append((i, ref, True))
            for pid, i in zip(m.opp, oi):
                self.appearances[pid].append((i, ref, False))

    @staticmethod
    def _nearest(known: dict[float, float], t: float) -> float:
        if not known:
            return 0.0
        best = min(known, key=lambda k: abs(k - t))
        return known[best]

    # --- fitting -----------------------------------------------------------

    def _team_strength(self, pids, idxs) -> float:
        return sum(self.r[p][i] for p, i in zip(pids, idxs)) / len(pids)

    def _update_player(self, pid: int) -> float:
        """One exact Newton step on this debater's whole trajectory."""
        p = self.params
        r = self.r[pid]
        n = len(r)
        if n == 0:
            return 0.0
        side = p.side_adv / SCALE

        g = [0.0] * n
        h_diag = [0.0] * n
        h_off = [0.0] * (n - 1)

        for i, ref, is_gov in self.appearances[pid]:
            gov, gi, opp, oi, w, l = self.matches[ref]
            total = w + l
            if total <= 0:
                continue
            d = self._team_strength(gov, gi) - self._team_strength(opp, oi) + side
            pw = _sigmoid(d)
            # dD/dr for a member of a two-person team is 1/len(team)
            share = (1.0 / len(gov)) if is_gov else (-1.0 / len(opp))
            g[i] += share * (w - total * pw)
            h_diag[i] -= (share * share) * total * pw * (1.0 - pw)

        # Wiener prior between consecutive appearances
        days = self.days[pid]
        for i in range(n - 1):
            var = p.w2 * max(days[i + 1] - days[i], MIN_DT)
            if var <= 0:
                continue
            inv = 1.0 / var
            diff = r[i + 1] - r[i]
            g[i] += diff * inv
            g[i + 1] -= diff * inv
            h_diag[i] -= inv
            h_diag[i + 1] -= inv
            h_off[i] += inv

        # Prior on the *initial* strength only. Anchoring every appearance would
        # punish a debater simply for competing often, pulling anyone with a
        # long record back toward the mean once per tournament they attended.
        # The Wiener term above already carries the prior forward in time.
        inv0 = 1.0 / p.prior_var
        g[0] -= r[0] * inv0
        h_diag[0] -= inv0

        # Virtual games: a couple of drawn ballots against an average opponent,
        # which is what keeps an unbeaten record from running to infinity.
        if p.virtual_games:
            for i in range(n):
                pv = _sigmoid(r[i])
                g[i] += p.virtual_games * (0.5 - pv)
                h_diag[i] -= p.virtual_games * pv * (1.0 - pv)

        delta = _solve_tridiagonal(h_diag, h_off, [-x for x in g])
        moved = 0.0
        for i in range(n):
            step = delta[i]
            if step > p.max_step:
                step = p.max_step
            elif step < -p.max_step:
                step = -p.max_step
            r[i] += step
            moved = max(moved, abs(step))
        return moved

    def fit(self, iterations: int | None = None, quiet: bool = True) -> int:
        iterations = iterations or self.params.iterations
        players = sorted(self.appearances)
        for it in range(iterations):
            worst = 0.0
            for pid in players:
                worst = max(worst, self._update_player(pid))
            if not quiet and (it % 10 == 0 or worst < self.params.tolerance):
                log.info("  whr iter %d, max step %.5f", it, worst)
            if worst < self.params.tolerance:
                return it + 1
        return iterations

    # --- reading out -------------------------------------------------------

    def strength(self, pid: int, at: float | None = None) -> float:
        """Log-strength, defaulting to the most recent estimate."""
        r = self.r.get(pid)
        if not r:
            return 0.0
        if at is None:
            return r[-1]
        days = self.days[pid]
        # The Wiener mean is flat between observations, so carry the last one.
        best = 0
        for i, t in enumerate(days):
            if t <= at:
                best = i
            else:
                break
        return r[best]

    def rating(self, pid: int, at: float | None = None) -> float:
        return BASE_RATING + SCALE * self.strength(pid, at)

    def predict(self, gov: tuple[int, ...], opp: tuple[int, ...],
                at: float | None = None) -> float:
        side = self.params.side_adv / SCALE
        g = sum(self.strength(p, at) for p in gov) / len(gov)
        o = sum(self.strength(p, at) for p in opp) / len(opp)
        return _sigmoid(g - o + side)

    def ratings(self) -> dict[int, float]:
        return {pid: self.rating(pid) for pid in self.r}


def _solve_tridiagonal(diag: list[float], off: list[float], rhs: list[float]) -> list[float]:
    """Thomas algorithm for a symmetric tridiagonal system."""
    n = len(diag)
    if n == 0:
        return []
    if n == 1:
        return [rhs[0] / diag[0]] if diag[0] else [0.0]
    c = [0.0] * n
    d = [0.0] * n
    beta = diag[0]
    if beta == 0:
        return [0.0] * n
    c[0] = off[0] / beta
    d[0] = rhs[0] / beta
    for i in range(1, n):
        beta = diag[i] - off[i - 1] * c[i - 1]
        if beta == 0:
            return [0.0] * n
        if i < n - 1:
            c[i] = off[i] / beta
        d[i] = (rhs[i] - off[i - 1] * d[i - 1]) / beta
    x = [0.0] * n
    x[n - 1] = d[n - 1]
    for i in range(n - 2, -1, -1):
        x[i] = d[i] - c[i] * x[i + 1]
    return x
