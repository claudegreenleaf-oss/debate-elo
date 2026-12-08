"""Development curves (roadmap 2.5): where a career "should" be after r rounds.

A rating on its own answers "how good is this debater". It does not answer
"is forty rounds in at 1620 good or bad" - that needs the distribution of
where OTHER careers stood at the same round count, which this builds once so
a trajectory chart can draw the band behind a debater's own line instead of
leaving them to guess against nothing.

Grouped by debut season, because the pool of debaters who started in 2015 is
not the pool who started in 2023 - the format, the population, and the level
of competition all drift, and pooling them would compare a 2015 varsity
regular's forty-round mark against a mix of eras that never actually competed
against each other. A season with too few careers to say anything at a given
round count falls back to the pooled curve for that one point rather than
shipping a five-person percentile band, which is not a distribution, it is a
list.
"""
from __future__ import annotations

PERCENTILES = (10, 25, 50, 75, 90)
MAX_ROUNDS = 300
MIN_CAREERS = 30


def _percentile(sorted_vals: list[float], p: float) -> float:
    """Linear-interpolation percentile (numpy's default 'linear' method).

    Consecutive calls with increasing p on the same sorted list can only stay
    level or rise, because interpolating further along an already-sorted list
    never decreases - which is the monotonicity the roadmap item's test
    checks for the five points shipped together.
    """
    n = len(sorted_vals)
    if n == 1:
        return sorted_vals[0]
    idx = (p / 100.0) * (n - 1)
    lo = int(idx)
    hi = min(lo + 1, n - 1)
    frac = idx - lo
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * frac


def _curve_for(trajectories: list[list[float]]) -> dict[int, list[float]]:
    """One trajectory per career: trajectories[i][r-1] is the rating after
    that career's r-th round. Returns {r: [p10, p25, p50, p75, p90]} for every
    r with at least MIN_CAREERS careers that reached it; sparser r values
    (long careers are rarer) are simply absent rather than backed by too few
    people to mean anything.
    """
    out: dict[int, list[float]] = {}
    for r in range(1, MAX_ROUNDS + 1):
        vals = sorted(t[r - 1] for t in trajectories if len(t) >= r)
        if len(vals) < MIN_CAREERS:
            continue
        out[r] = [round(_percentile(vals, p), 1) for p in PERCENTILES]
    return out


def build_curves(trajectories_by_debut_season: dict[int, list[list[float]]]) -> dict:
    """{"pooled": {r: [...]}, "by_season": {season: {r: [...]}}}.

    `by_season` omits any season whose curve came back empty - every one of
    its round counts was too thin on its own - so the client's fallback to
    `pooled` has one rule ("season key missing, or this r missing from it")
    rather than two.
    """
    pooled: list[list[float]] = []
    for rows in trajectories_by_debut_season.values():
        pooled.extend(rows)
    by_season = {}
    for season, rows in trajectories_by_debut_season.items():
        curve = _curve_for(rows)
        if curve:
            by_season[season] = curve
    return {"pooled": _curve_for(pooled), "by_season": by_season}


def _nearest_point(curve: dict[int, list[float]], r: int) -> list[float] | None:
    """The curve's own value at r, or the closest SHORTER round count it has.

    A round count longer than anything in the curve (a 300+ round career, or
    one further along than MIN_CAREERS could support at their exact r) reads
    off the longest point the curve actually has, rather than nothing.
    """
    if not curve:
        return None
    r = min(r, max(curve))
    while r >= 1 and r not in curve:
        r -= 1
    return curve.get(r)


def percentile_of(rating: float, points: list[float]) -> float:
    """Where `rating` falls against the five PERCENTILES points, 0-100.

    This is a coarse read against five named points by the same linear
    interpolation used to build them, not a re-derived exact percentile - it
    exists so a profile can say "about the 80th percentile for 40 rounds in"
    next to the trajectory chart. Below the 10th or above the 90th point it
    clamps to that end rather than extrapolating past the data it has.
    """
    if not points:
        return 50.0
    if rating <= points[0]:
        return float(PERCENTILES[0])
    if rating >= points[-1]:
        return float(PERCENTILES[-1])
    for i in range(len(points) - 1):
        lo_v, hi_v = points[i], points[i + 1]
        if lo_v <= rating <= hi_v:
            lo_p, hi_p = PERCENTILES[i], PERCENTILES[i + 1]
            if hi_v == lo_v:
                return float(lo_p)
            frac = (rating - lo_v) / (hi_v - lo_v)
            return round(lo_p + (hi_p - lo_p) * frac, 1)
    return 50.0  # unreachable: the loop above covers [points[0], points[-1]]


def debater_percentile(rating: float, rounds: int, debut_season: int | None,
                       curves: dict) -> float | None:
    """A debater's percentile at their own current round count.

    Prefers their debut season's own curve; falls back to the pooled one for
    any round count the season curve does not cover (including seasons with
    no curve of their own at all).
    """
    if rounds < 1:
        return None
    by_season = curves.get("by_season", {})
    pts = _nearest_point(by_season.get(debut_season, {}), rounds)
    if pts is None:
        pts = _nearest_point(curves.get("pooled", {}), rounds)
    if pts is None:
        return None
    return percentile_of(rating, pts)
