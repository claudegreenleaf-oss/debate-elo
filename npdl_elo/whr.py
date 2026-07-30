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

    def __init__(self, params: WHRParams = WHRParams(), static: bool = False,
                 anchor: float = 0.0):
        self.params = params
        # Where the two shrinkage terms - the initial-strength prior and the
        # virtual games - pull TOWARD, in log-strength units. Zero is the global
        # mean and is correct for a fit over the whole record, where a uniform
        # shift cannot change any ranking anyway.
        #
        # It matters when fitting a SUBSET whose true level differs from the
        # global mean: fitting one season alone with a target of zero asserts
        # that season averaged the same as every other, which is the very thing
        # cross-era equating is supposed to estimate rather than assume. Setting
        # the anchor to the level already established for that season's common
        # debaters turns the shrinkage into common-person equating instead.
        self.anchor = anchor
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

    def _gradient_hessian(self, pid: int):
        """Gradient and tridiagonal Hessian of the log posterior for one debater.

        Split out of ``_update_player`` so that the Newton step and the posterior
        variance read the same arithmetic rather than two copies of it. The
        surrounding code in this project has been bitten by exactly that -
        RoundRecord exists because a profile page re-deriving the rating
        arithmetic drifted from the engine - so there is one implementation here
        and both callers use it.

        Returns ``(g, h_diag, h_off)`` with the Hessian NEGATIVE definite, which
        is the sign convention ``_solve_tridiagonal`` is called with below.
        """
        p = self.params
        r = self.r[pid]
        n = len(r)
        if n == 0:
            return [], [], []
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
        g[0] -= (r[0] - self.anchor) * inv0
        h_diag[0] -= inv0

        # Virtual games: a couple of drawn ballots against an average opponent,
        # which is what keeps an unbeaten record from running to infinity.
        if p.virtual_games:
            for i in range(n):
                pv = _sigmoid(r[i] - self.anchor)
                g[i] += p.virtual_games * (0.5 - pv)
                h_diag[i] -= p.virtual_games * pv * (1.0 - pv)

        return g, h_diag, h_off

    def _update_player(self, pid: int) -> float:
        """One exact Newton step on this debater's whole trajectory."""
        p = self.params
        r = self.r[pid]
        n = len(r)
        if n == 0:
            return 0.0

        g, h_diag, h_off = self._gradient_hessian(pid)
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

    # --- posterior ---------------------------------------------------------

    def posterior_var(self, pid: int) -> list[float]:
        """Laplace posterior variance at each of this debater's time nodes.

        The Hessian of one debater's trajectory is tridiagonal, so the diagonal
        of its inverse comes out in linear time from the standard pair of
        recursions rather than by inverting anything.

        Two honest limits on what this number means:

        *It is conditional.* Coulom's own uncertainty estimates do the same - the
        Hessian is taken with every OTHER debater's strength held fixed, so the
        correlation between a debater and the opponents who define their scale is
        ignored, and the variance is therefore an under-estimate. That matters
        most for someone whose record is concentrated against a handful of
        opponents, which at the top of this dataset is common: elite pairs stay
        together and meet the same rivals for whole seasons.

        *It is a quadratic approximation at the mode.* A thin, undefeated record
        has a likelihood that is not remotely quadratic - it is monotone - so the
        curvature there describes the wrong shape. This is precisely why the
        ranking bound is calibrated conformally instead of being read off this
        function: an assumed uncertainty shape has already failed once in this
        project, where `elo_lcb = elo - C/sqrt(rounds)` scored an R^2 of -27
        against the measured split-half curve.

        Returned in log-strength units squared. Multiply by SCALE**2 for rating
        points.
        """
        _, h_diag, h_off = self._gradient_hessian(pid)
        n = len(h_diag)
        if n == 0:
            return []
        # -H is positive definite; invert that.
        d = [-x for x in h_diag]
        e = [-x for x in h_off]
        return _tridiagonal_inverse_diagonal(d, e)

    def posterior_sd(self, pid: int) -> list[float]:
        """Posterior standard deviation per time node, in RATING points."""
        return [SCALE * math.sqrt(max(v, 0.0)) for v in self.posterior_var(pid)]

    def peak(self, pid: int) -> tuple[float, float, float]:
        """``(peak rating, day it happened, posterior sd there)``.

        The all-time list ranks the highest strength the model believes a debater
        ever reached, which is where a retrospective fit pays off directly:
        online Elo is always climbing toward a level already attained, so it
        systematically under-states a peak, while a batch fit can put the summit
        where the evidence says it was.
        """
        r = self.r.get(pid)
        if not r:
            return BASE_RATING, 0.0, float("nan")
        sd = self.posterior_sd(pid)
        i = max(range(len(r)), key=lambda k: r[k])
        return BASE_RATING + SCALE * r[i], self.days[pid][i], sd[i]

    def recentre(self, reference: list[int] | None = None) -> float:
        """Shift every trajectory so the reference set averages the base rating.

        A pure gauge fix: the Bradley-Terry likelihood is invariant to adding a
        constant to every strength, so this cannot change any ranking or any
        forecast within one fit. It exists so that two SEPARATE fits - two
        seasons, two regions - can be put on a common scale through the debaters
        they share, which is the one operation that does change cross-fit
        comparisons.

        Returns the shift applied, in log-strength units.
        """
        pool = [p for p in (reference or list(self.r)) if p in self.r]
        if not pool:
            return 0.0
        vals = [v for p in pool for v in self.r[p]]
        shift = sum(vals) / len(vals)
        for traj in self.r.values():
            for i in range(len(traj)):
                traj[i] -= shift
        return shift


def _tridiagonal_inverse_diagonal(d: list[float], e: list[float]) -> list[float]:
    """Diagonal of the inverse of a symmetric positive-definite tridiagonal.

    ``d`` is the main diagonal, ``e`` the off-diagonal. Uses the standard
    forward/backward continuant recursions: with ``theta`` the leading principal
    minors and ``phi`` the trailing ones,

        inv[i,i] = theta[i-1] * phi[i+1] / theta[n-1]

    which is O(n) rather than the O(n^3) of forming the inverse. Scaled at each
    step to keep the minors from overflowing on the long trajectories in this
    dataset - a 250-round career has 250 nodes and the raw continuants of a
    matrix with entries of order 10 would run past a float.
    """
    n = len(d)
    if n == 0:
        return []
    if n == 1:
        return [1.0 / d[0] if d[0] else float("inf")]

    # theta[i] = det of the leading (i+1)x(i+1) block, carried as a log-magnitude
    # so the recursion cannot overflow. Every minor of a positive-definite matrix
    # is positive, so the sign never has to be tracked.
    log_theta = [0.0] * n
    log_theta[0] = math.log(d[0]) if d[0] > 0 else float("-inf")
    prev2 = 0.0            # log det of the empty block = log 1
    for i in range(1, n):
        # theta_i = d_i*theta_{i-1} - e_{i-1}^2 * theta_{i-2}
        a = math.log(d[i]) + log_theta[i - 1] if d[i] > 0 else float("-inf")
        b = 2 * math.log(abs(e[i - 1])) + prev2 if e[i - 1] else float("-inf")
        log_theta[i] = _log_sub(a, b)
        prev2 = log_theta[i - 1]

    log_phi = [0.0] * (n + 1)
    log_phi[n] = 0.0
    log_phi[n - 1] = math.log(d[n - 1]) if d[n - 1] > 0 else float("-inf")
    for i in range(n - 2, -1, -1):
        a = math.log(d[i]) + log_phi[i + 1] if d[i] > 0 else float("-inf")
        b = 2 * math.log(abs(e[i])) + log_phi[i + 2] if e[i] else float("-inf")
        log_phi[i] = _log_sub(a, b)

    total = log_theta[n - 1]
    out = []
    for i in range(n):
        lt = log_theta[i - 1] if i > 0 else 0.0
        val = lt + log_phi[i + 1] - total
        out.append(math.exp(val) if val > -700 else 0.0)
    return out


def _log_sub(a: float, b: float) -> float:
    """log(exp(a) - exp(b)), for a > b, without leaving log space."""
    if b == float("-inf"):
        return a
    if a == float("-inf"):
        return float("-inf")
    if a <= b:
        # Only reachable through round-off on a genuinely positive-definite
        # matrix; clamp rather than take the log of a negative.
        return float("-inf")
    return a + math.log1p(-math.exp(b - a))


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
