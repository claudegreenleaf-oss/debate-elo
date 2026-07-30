"""The RANK model: what the leaderboards are built from.

Three jobs, three models. The README argues two - a rating must be one
interpretable number, a prediction may use anything that correlates - and there
is a third hiding inside the first:

===========  ==================================  ===========================
job          model                               scored by
===========  ==================================  ===========================
PREDICT      experience-gated hybrid             forward-chaining log loss
RATE         online Elo                          current form, shown live
RANK         batch, time-dynamic Bradley-Terry   the leaderboards
===========  ==================================  ===========================

``whr.py`` and ``evaluate_whr`` already existed and WHR scored 0.6417 against
Elo's 0.6304, which is why the batch model was never used for anything. That was
the wrong test. Forward-chaining log loss measures how well a model forecasts the
next round from the past alone; a retrospective estimator's entire purpose is to
use both sides of a round, so it was made to compete with one hand tied and lost
a race it was not running.

Batch is right for RANK for three reasons that forward-chaining cannot see:

*Evidence flows backwards.* Beating someone in October who turns out to be
excellent by March should raise the October rating, and online Elo structurally
cannot do that - it saw the October result when the opponent was still an unknown
and never revisits it.

*There is a real posterior.* An actual interval per debater per date, from the
curvature of the fit, replaces the approximated ``#2-22`` rank bands.

*No recency decay.* Elo is an exponentially weighted filter, which is correct for
"current form" and wrong for an all-time list. PAGE-API.md already records the
consequence: split-half reliability of the published ``elo`` PEAKS around twenty
rounds at 0.62 and falls to 0.43 by fifty-five, because the filter is not
estimating a fixed quantity. An all-time list wants the fixed quantity.

What the headline list ranks
----------------------------
``max_t E[skill(t)]`` - the highest skill the model believes the debater ever
reached. Online Elo systematically UNDER-states a peak because it is always
climbing toward a level already attained; a retrospective fit can put the summit
where the evidence says it was.

On anchoring
------------
Reference anchoring is a real tool here but it is worth being exact about what it
does, because it is easy to oversell. Within ONE joint fit over the whole record
the Bradley-Terry likelihood is translation invariant, so the gauge choice shifts
every strength equally and cannot change any ranking. Anchoring therefore buys
nothing for the all-time list on its own.

It matters when two SEPARATE fits have to be compared - season against season,
region against region - which is exactly the cross-era equating problem. There,
``anchor`` and ``recentre`` turn "assume every season averaged the same" into
"estimate the offset from the debaters the two seasons share". That is
common-person equating, and it is the subject of the drift work, not of this
module.

The other thing anchoring does NOT fix: an undefeated thin record still has an
unbounded point estimate. That is a separation degeneracy, not a translation one,
and the answer to it is the conformal lower bound, not the anchor.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .ratings import BASE_RATING, Match
from .whr import SCALE, WHR, WHRParams, _days


@dataclass
class Career:
    """One debater's fitted trajectory, reduced to what a leaderboard needs."""
    person_id: int
    current: float          # rating at their most recent appearance
    current_sd: float
    peak: float             # max_t E[skill(t)], in rating points
    peak_day: float         # days since 2000-01-01
    peak_sd: float          # Laplace sd at the peak node
    nodes: int              # distinct dates they competed on
    rounds: int             # appearances
    first_day: float
    last_day: float

    @property
    def peak_date(self) -> str:
        import datetime
        d = datetime.date(2000, 1, 1) + datetime.timedelta(days=int(self.peak_day))
        return d.isoformat()


@dataclass
class RankModel:
    """A fitted batch ranking, plus the careers read out of it."""
    model: WHR
    careers: dict[int, Career] = field(default_factory=dict)
    params: WHRParams | None = None

    # --- readouts ----------------------------------------------------------

    def peak_map(self) -> dict[int, float]:
        return {pid: c.peak for pid, c in self.careers.items()}

    def current_map(self) -> dict[int, float]:
        return {pid: c.current for pid, c in self.careers.items()}

    def strength_at(self, pid: int, day: float) -> float | None:
        """Fitted rating for this debater as of ``day``, or None if unknown.

        Used to score a held-out round fairly: both a batch and an online model
        can be asked what they believed about a debater at a particular date, and
        that is the comparison the batch model should be judged on.
        """
        if pid not in self.model.r:
            return None
        return BASE_RATING + SCALE * self.model.strength(pid, at=day)

    def predict_at(self, gov, opp, day: float) -> float | None:
        """P(gov wins) using each side's strength as of ``day``."""
        if any(p not in self.model.r for p in tuple(gov) + tuple(opp)):
            return None
        return self.model.predict(tuple(gov), tuple(opp), at=day)


def fit(matches: list[Match], params: WHRParams, iterations: int = 400,
        rounds_min: int = 1) -> RankModel:
    """Fit the batch model over ``matches`` and read out every career."""
    model = WHR(params)
    model.add(matches)
    model.fit(iterations=iterations)

    appearances: dict[int, int] = {}
    for m in matches:
        for pid in m.gov + m.opp:
            appearances[pid] = appearances.get(pid, 0) + 1

    careers: dict[int, Career] = {}
    for pid, traj in model.r.items():
        n = appearances.get(pid, 0)
        if n < rounds_min or not traj:
            continue
        sd = model.posterior_sd(pid)
        days = model.days[pid]
        i = max(range(len(traj)), key=lambda k: traj[k])
        careers[pid] = Career(
            person_id=pid,
            current=BASE_RATING + SCALE * traj[-1],
            current_sd=sd[-1],
            peak=BASE_RATING + SCALE * traj[i],
            peak_day=days[i],
            peak_sd=sd[i],
            nodes=len(traj),
            rounds=n,
            first_day=days[0],
            last_day=days[-1],
        )
    return RankModel(model=model, careers=careers, params=params)


# --- fair comparison against an online rating -------------------------------

def elo_asof(matches: list[Match], params, ctx: dict) -> dict[tuple[int, int], float]:
    """(match_id, person_id) -> the Elo rating that debater carried into it.

    The counterpart of ``RankModel.strength_at`` for the online engine: it lets
    the two models be asked the same question about the same round. Built from
    the engine's own RoundRecord rather than a second copy of the arithmetic, so
    the numbers are the ones the site publishes.
    """
    from .ratings import run_elo
    state, _ = run_elo(matches, params, record_rounds=True, **ctx)
    return {(r.match_id, r.person_id): r.shown_before for r in state.rounds}


def elo_trajectory(matches: list[Match], params, ctx: dict
                   ) -> dict[int, list[tuple[str, float]]]:
    """person_id -> [(date, rating carried into that round), ...] chronological.

    Needed to ask the online engine what it believed on a date it has no round
    for, which is the situation a held-out round creates.
    """
    from .ratings import run_elo
    state, _ = run_elo(matches, params, record_rounds=True, **ctx)
    date_of = {m.match_id: m.date for m in matches}
    out: dict[int, list[tuple[str, float]]] = {}
    for r in state.rounds:
        out.setdefault(r.person_id, []).append(
            (date_of.get(r.match_id, ""), r.shown_before))
    for v in out.values():
        v.sort()
    return out


def elo_at(traj: dict[int, list[tuple[str, float]]], pid: int, date: str
           ) -> float | None:
    """What the online engine believed about ``pid`` on ``date``.

    Carries the last rating at or before the date, which is what the engine
    itself would have shown - it holds a rating flat between rounds.
    """
    v = traj.get(pid)
    if not v:
        return None
    lo, hi = 0, len(v)
    while lo < hi:
        mid = (lo + hi) // 2
        if v[mid][0] <= date:
            lo = mid + 1
        else:
            hi = mid
    if lo == 0:
        return None
    return v[lo - 1][1]


def team_expected(gov_ratings: list[float], opp_ratings: list[float],
                  side_adv: float = 0.0) -> float:
    """P(gov wins) from two teams' mean ratings, on the 400-point scale."""
    g = sum(gov_ratings) / len(gov_ratings)
    o = sum(opp_ratings) / len(opp_ratings)
    return 1.0 / (1.0 + 10.0 ** (-(g - o + side_adv) / 400.0))


# --- what the page gets -----------------------------------------------------

# The ranking discount. FLAT, not the conformal per-bucket shape: the conformal
# quantile grows with record length (-0.82 at 1-4 rounds, -2.71 at 40+, because a
# long record's Laplace posterior is the over-confident one), so a per-bucket
# discount penalises long records harder than thin ones - right for coverage,
# backwards for keeping a 4-round record out of a top 50. Measured, flat at 1.645
# leaves zero sub-12-round records in the all-time top 50 where the per-bucket
# shape left fourteen in the 2025-26 one.
RANK_LAMBDA = 1.645


def publish_fields(matches, whr_params: WHRParams, cal=None,
                   era_drift: dict | None = None,
                   lam: float = RANK_LAMBDA) -> dict[int, dict]:
    """Per-debater RANK fields for the bundle.

    Four distinct numbers, and conflating any two of them would be a bug the page
    would faithfully render:

    ``peak_posterior``  max_t E[skill(t)] from the batch fit. Unlike the online
                        ``peak_elo`` this is not a running maximum over noisy
                        estimates, so it does not accumulate selection bias.
    ``peak_sd``         Laplace posterior sd at the peak node. Honest as a
                        curvature, NOT as a 95% width - measured coverage of
                        ``peak - 1.645*sd`` is 86.8% for long records and 99.8%
                        for thin ones.
    ``peak_lcb``        the CONFORMAL 5th-percentile bound. This is the one that
                        may be described to a reader as a lower bound, because its
                        coverage was measured (93.2-96.9% across every bucket).
    ``rank_stat``       the ordering statistic, ``peak - lam*sd``. A DISCOUNT, not
                        a bound. Never label it with a confidence.
    ``drift_band``      era-linkage uncertainty for the season the peak fell in,
                        from a cluster bootstrap. DISPLAY ONLY - it is deliberately
                        absent from ``rank_stat``, because folding it in would sink
                        every pre-2020 debater for being old and make the list
                        silently recency-biased.
    """
    rm = fit(matches, whr_params)
    era_drift = era_drift or {}
    out: dict[int, dict] = {}
    for pid, c in rm.careers.items():
        season = c.peak_date[:4]
        out[pid] = {
            "peak_posterior": round(c.peak, 1),
            "peak_sd": round(c.peak_sd, 1),
            "peak_date": c.peak_date,
            "peak_lcb": (round(cal.lcb(c.peak, c.peak_sd, c.rounds), 1)
                         if cal is not None else None),
            "rank_stat": round(c.peak - lam * c.peak_sd, 1),
            "drift_band": era_drift.get(season),
            "rank_nodes": c.nodes,
        }
    return out
