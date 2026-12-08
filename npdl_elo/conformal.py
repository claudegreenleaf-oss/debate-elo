"""A calibrated lower bound on peak skill, instead of an assumed one.

Why not just use the posterior
------------------------------
The batch model hands back a Laplace posterior (curvature at the mode) and
``peak - 1.645*sd`` is the obvious bound. It is also an *assumed* shape, and an
assumed uncertainty shape has already failed once in this project: PAGE-API.md
records that the shipped ``elo_lcb = elo - C/sqrt(rounds)`` scores an R^2 of
**-27** against the measured split-half error curve, describing the data worse
than a horizontal line would. The lesson is not "pick a better closed form", it
is "measure the width instead of asserting it".

There are two specific reasons to distrust the Laplace width here:

* It is **conditional** - the Hessian holds every other debater's strength fixed,
  so it ignores the correlation between a debater and the small set of opponents
  who define their scale. At the top of this dataset that set really is small:
  elite pairs stay together and meet the same rivals for whole seasons.
* A thin undefeated record has a **monotone**, not quadratic, likelihood, so
  curvature at the mode describes the wrong shape for precisely the records that
  caused the problem - eight of the raw batch top 25 had under twelve rounds.

What is being calibrated
------------------------
There is no observable "true skill" to cover, so the bound is calibrated against
something that *is* observable: an **independent estimate of the same debater from
disjoint rounds**. The guarantee it targets is

    P( peak estimated from other data  >=  L )  >=  1 - alpha

which is also the question a leaderboard reader is actually asking - will this
number survive more evidence, or is it about to fall over.

Exchangeability, stated precisely
---------------------------------
Split conformal needs exchangeable calibration units. The unit here is the
**debater**, not the round: each debater contributes one studentised residual
comparing two independent fits of themselves. Rounds within a career are
emphatically not exchangeable - skill drifts, which is the premise of the
time-dynamic model - but that does not matter, because no individual round is
used as a calibration point.

What does matter is that debaters are not exchangeable with each other either: a
250-round career and a 6-round one have residuals of completely different scale.
That is handled by **Mondrian** conformal - a separate quantile per record-length
bucket - rather than by one marginal quantile, which would give correct average
coverage while systematically under-covering the thin records that are the whole
problem.

The known bias, measured not waved away
---------------------------------------
A peak is a maximum over time nodes, so a half-record's peak is biased LOW
relative to a full record's simply by being a max over fewer points. That shifts
the residual distribution and it is reported by ``calibrate`` as ``median_shift``
so it can be read rather than assumed to be zero.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

# Record-length buckets. Chosen to line up with the reliability curve already
# measured in PAGE-API.md, which peaks around twenty rounds and falls away on
# both sides - so the buckets must be fine enough to separate "thin", "around the
# reliability peak" and "long career", because those behave differently.
BUCKETS: tuple[tuple[int, int], ...] = (
    (1, 4), (5, 9), (10, 19), (20, 39), (40, 10 ** 9),
)
# The top bucket used to split at 80. It was merged after measurement: a
# calibration fit sees only a fraction of the record, so reaching 80 rounds
# *within that fraction* takes a ~240-round career and only nine debaters
# qualified. That bucket fell back to the marginal quantile and covered at 75%
# against a nominal 95%. Merging at 40+ gives it ~160 calibration points and its
# own quantile, which is the difference between a measured bound and a guess.
MIN_BUCKET_N = 30      # below this a bucket cannot support its own quantile
ALPHA = 0.05           # a 5th-percentile lower bound, per the brief


def bucket_of(rounds: int) -> tuple[int, int]:
    for lo, hi in BUCKETS:
        if lo <= rounds <= hi:
            return lo, hi
    return BUCKETS[-1]


@dataclass(frozen=True)
class Conformal:
    """Per-bucket studentised quantiles, plus how they were obtained."""
    quantile: dict[tuple[int, int], float]   # bucket -> q (negative)
    fallback: float                          # marginal q, for a thin bucket
    meta: dict

    def q_for(self, rounds: int) -> float:
        return self.quantile.get(bucket_of(rounds), self.fallback)

    def lcb(self, peak: float, sd: float, rounds: int) -> float:
        """Lower bound in rating points. ``q`` is negative, so this subtracts."""
        return peak + self.q_for(rounds) * sd

    def to_json(self) -> dict:
        return {"quantile": {f"{lo}-{hi}": v for (lo, hi), v in self.quantile.items()},
                "fallback": self.fallback, "meta": self.meta}


def _quantile(vals: list[float], alpha: float) -> float:
    """Conformal (finite-sample) alpha-quantile of the residuals.

    Uses the ceil((n+1)*alpha) order statistic rather than a plain percentile,
    which is what gives split conformal its distribution-free coverage at finite
    n instead of only asymptotically.
    """
    if not vals:
        return float("nan")
    s = sorted(vals)
    n = len(s)
    k = max(1, min(n, math.ceil((n + 1) * alpha)))
    return s[k - 1]


def calibrate(peak_a: dict[int, float], sd_a: dict[int, float],
              rounds_a: dict[int, int], peak_b: dict[int, float],
              alpha: float = ALPHA, min_rounds: int = 1) -> Conformal:
    """Studentised residual quantiles from two independent fits.

    ``*_a`` come from one half of the record, ``peak_b`` from the disjoint other
    half. The residual is ``(peak_b - peak_a) / sd_a``: how far an independent
    estimate lands from this one, in units of this one's claimed uncertainty. If
    the Laplace sd were honest these would be roughly standard normal and the
    5% quantile would come out near -1.645. It is an empirical question whether
    they do, and the answer is reported in ``meta``.
    """
    by_bucket: dict[tuple[int, int], list[float]] = {b: [] for b in BUCKETS}
    everything: list[float] = []
    for pid, pa in peak_a.items():
        pb = peak_b.get(pid)
        s = sd_a.get(pid)
        n = rounds_a.get(pid, 0)
        if pb is None or not s or s <= 0 or n < min_rounds:
            continue
        t = (pb - pa) / s
        by_bucket[bucket_of(n)].append(t)
        everything.append(t)

    fallback = _quantile(everything, alpha)
    q: dict[tuple[int, int], float] = {}
    detail = {}
    for b, vals in by_bucket.items():
        if len(vals) >= MIN_BUCKET_N:
            q[b] = _quantile(vals, alpha)
        else:
            q[b] = fallback
        if vals:
            srt = sorted(vals)
            detail[f"{b[0]}-{b[1]}"] = {
                "n": len(vals),
                "q": q[b],
                "median": srt[len(srt) // 2],
                "sd_of_residual": _sd(vals),
                "own_quantile": len(vals) >= MIN_BUCKET_N,
            }

    return Conformal(
        quantile=q,
        fallback=fallback,
        meta={
            "alpha": alpha,
            "n_calibration": len(everything),
            "marginal_q": fallback,
            "gaussian_reference": -1.6448536269514722,
            "median_shift": sorted(everything)[len(everything) // 2] if everything else None,
            "residual_sd": _sd(everything),
            "buckets": detail,
        },
    )


def _sd(v: list[float]) -> float:
    if len(v) < 2:
        return float("nan")
    m = sum(v) / len(v)
    return math.sqrt(sum((x - m) ** 2 for x in v) / (len(v) - 1))


def coverage(bound: dict[int, float], target: dict[int, float],
             rounds: dict[int, int]) -> dict:
    """Empirical coverage of a bound against an independent estimate.

    Reported overall and per bucket, because a bound can hit 95% on average while
    missing badly on thin records - which is exactly the failure that matters for
    a leaderboard, and exactly what a single marginal quantile permits.
    """
    tot = hit = 0
    per: dict[str, list[int]] = {}
    for pid, L in bound.items():
        t = target.get(pid)
        if t is None:
            continue
        b = bucket_of(rounds.get(pid, 0))
        key = f"{b[0]}-{b[1]}"
        per.setdefault(key, [0, 0])
        per[key][1] += 1
        tot += 1
        if t >= L:
            hit += 1
            per[key][0] += 1
    return {
        "n": tot,
        "coverage": hit / tot if tot else float("nan"),
        "by_bucket": {k: {"n": v[1], "coverage": v[0] / v[1] if v[1] else None}
                      for k, v in sorted(per.items(),
                                         key=lambda kv: int(kv[0].split("-")[0]))},
    }


def save(c: Conformal, path) -> None:
    json.dump(c.to_json(), open(path, "w"), indent=1)


def load(path) -> Conformal:
    raw = json.load(open(path))
    q = {}
    for k, v in raw["quantile"].items():
        lo, hi = k.split("-")
        q[(int(lo), int(hi))] = v
    return Conformal(q, raw["fallback"], raw["meta"])


# --- intervals for the round predictor ---------------------------------------
#
# Everything above calibrates a lower bound on a debater's PEAK SKILL. What
# follows calibrates the other model's other output: the probability
# `npdl_elo/predictor.py` puts on a single round. Two objects, two questions.
#
# `PredictionSet` is split conformal in its textbook form. The calibration unit
# is a round, the nonconformity score is one minus the probability the model
# gave the side that actually won, and the output is a SET of outcomes. At 90%
# it returns {gov} or {opp} when the model is confident enough to stake that
# much on one side and {gov, opp} when it is not. This is the object with the
# finite-sample guarantee: over exchangeable rounds the winner is in the set at
# least 1 - alpha of the time. It is honest and it is usually uninformative,
# which is the correct answer for a contest where 56% of three-judge panels
# split.
#
# `ProbabilityBand` answers the question a reader actually asks of a number on a
# screen - how far off can this 62% be - by measuring, per bucket of the model's
# own output, how far the observed frequency sat from the predicted one on
# held-out rounds. It is a calibration band rather than a conformal set, and it
# is labelled that way rather than borrowed the other one's guarantee.
#
# Both are Mondrian on prior experience, for the same reason the peak bound is:
# a round between two debaters with three rounds behind them and one between two
# with two hundred have residuals of completely different scale, and a single
# pooled quantile would be too wide for one and too narrow for the other.

PRED_BUCKETS: tuple[tuple[int, int], ...] = ((0, 3), (3, 10), (10, 25), (25, 10 ** 9))
PRED_MIN_CELL = 100     # below this a cell falls back to the marginal quantile


def pred_bucket(min_rounds: int) -> tuple[int, int]:
    for lo, hi in PRED_BUCKETS:
        if lo <= min_rounds < hi:
            return lo, hi
    return PRED_BUCKETS[-1]


@dataclass(frozen=True)
class PredictionSet:
    """Split-conformal outcome sets for a single round.

    ``threshold[bucket]`` is the (1 - alpha) empirical quantile of the
    nonconformity score on the calibration rounds in that bucket. A side is in
    the set when the model gave it at least 1 minus that threshold.
    """
    alpha: float
    threshold: dict[tuple[int, int], float]
    fallback: float
    meta: dict

    def outcomes(self, p_gov: float, min_rounds: int) -> list[str]:
        t = self.threshold.get(pred_bucket(min_rounds), self.fallback)
        out = []
        if 1.0 - p_gov <= t:
            out.append("gov")
        if p_gov <= t:
            out.append("opp")
        # An empty set is a legal conformal answer and a useless one on screen,
        # so it degrades to "either" rather than to nothing.
        return out or ["gov", "opp"]

    def to_json(self) -> dict:
        return {"alpha": self.alpha, "fallback": self.fallback, "meta": self.meta,
                "threshold": {f"{lo}-{hi}": v
                              for (lo, hi), v in sorted(self.threshold.items())}}

    @staticmethod
    def from_json(raw: dict) -> "PredictionSet":
        t = {}
        for k, v in raw["threshold"].items():
            lo, hi = k.split("-")
            t[(int(lo), int(hi))] = v
        return PredictionSet(raw["alpha"], t, raw["fallback"], raw["meta"])


@dataclass(frozen=True)
class ProbabilityBand:
    """Half-width of the band around a predicted probability, per cell.

    A cell is (experience bucket, decile of the predicted probability). The
    width is the (1 - alpha) quantile of |observed frequency - mean predicted|
    over a cluster bootstrap on the calibration era, resampling tournaments
    rather than rounds for the same reason the evaluation protocol does.
    """
    alpha: float
    width: dict[str, float]
    fallback: float
    meta: dict

    @staticmethod
    def key(min_rounds: int, p: float) -> str:
        lo, hi = pred_bucket(min_rounds)
        return f"{lo}-{hi}|{min(9, max(0, int(p * 10)))}"

    def interval(self, p_gov: float, min_rounds: int) -> tuple[float, float]:
        w = self.width.get(self.key(min_rounds, p_gov), self.fallback)
        return max(0.0, p_gov - w), min(1.0, p_gov + w)

    def to_json(self) -> dict:
        return {"alpha": self.alpha, "fallback": self.fallback, "meta": self.meta,
                "width": dict(sorted(self.width.items()))}

    @staticmethod
    def from_json(raw: dict) -> "ProbabilityBand":
        return ProbabilityBand(raw["alpha"], dict(raw["width"]), raw["fallback"],
                               raw["meta"])


def calibrate_prediction_set(prob, actual, min_rounds,
                             alpha: float = 0.1) -> PredictionSet:
    """Fit the conformal thresholds on a calibration era.

    Split ballots recorded as a half are dropped: there is no single true winner
    for a set to cover, and scoring them either way would make the guarantee
    describe something other than what it claims.
    """
    per: dict[tuple[int, int], list[float]] = {}
    scores: list[float] = []
    for p, y, n in zip(prob, actual, min_rounds):
        if y == 0.5:
            continue
        s = 1.0 - (p if y > 0.5 else 1.0 - p)
        per.setdefault(pred_bucket(int(n)), []).append(float(s))
        scores.append(float(s))
    if not scores:
        raise ValueError("no decisive rounds to calibrate a prediction set on")
    thresholds = {b: _quantile(v, 1.0 - alpha)
                  for b, v in per.items() if len(v) >= PRED_MIN_CELL}
    return PredictionSet(
        alpha=alpha, threshold=thresholds, fallback=_quantile(scores, 1.0 - alpha),
        meta={"n": len(scores),
              "per_bucket": {f"{lo}-{hi}": len(v)
                             for (lo, hi), v in sorted(per.items())}})


def calibrate_probability_band(prob, actual, min_rounds, tourn, alpha: float = 0.1,
                               n_boot: int = 400, seed: int = 20260917
                               ) -> ProbabilityBand:
    """Bootstrap the gap between predicted and observed, per cell."""
    import random as _random

    cells: dict[str, list[int]] = {}
    for i, (p, n) in enumerate(zip(prob, min_rounds)):
        cells.setdefault(ProbabilityBand.key(int(n), float(p)), []).append(i)

    clusters: dict[int, list[int]] = {}
    for i, t in enumerate(tourn):
        clusters.setdefault(int(t), []).append(i)
    keys = sorted(clusters)

    widths: dict[str, float] = {}
    marginal: list[float] = []
    for cell, idx in sorted(cells.items()):
        if len(idx) < PRED_MIN_CELL:
            continue
        member = set(idx)
        rng = _random.Random(seed)
        gaps = []
        for _ in range(n_boot):
            obs = pred = 0.0
            hit = 0
            for _ in range(len(keys)):
                for i in clusters[keys[rng.randrange(len(keys))]]:
                    if i in member:
                        obs += float(actual[i])
                        pred += float(prob[i])
                        hit += 1
            if hit:
                gaps.append(abs(obs / hit - pred / hit))
        if gaps:
            widths[cell] = _quantile(gaps, 1.0 - alpha)
            marginal.extend(gaps)
    return ProbabilityBand(
        alpha=alpha, width=widths,
        fallback=_quantile(marginal, 1.0 - alpha) if marginal else 0.05,
        meta={"cells": len(widths), "n": len(prob), "n_boot": n_boot})


def prediction_set_coverage(ps: PredictionSet, prob, actual, min_rounds) -> dict:
    """Coverage on held-out rounds, with the mean set size beside it.

    The size matters as much as the coverage: a set that always says "either"
    covers perfectly and says nothing.
    """
    hit = tot = size = 0
    per: dict[str, list[int]] = {}
    for p, y, n in zip(prob, actual, min_rounds):
        if y == 0.5:
            continue
        s = ps.outcomes(float(p), int(n))
        lo, hi = pred_bucket(int(n))
        row = per.setdefault(f"{lo}-{hi}", [0, 0, 0])
        tot += 1
        size += len(s)
        row[1] += 1
        row[2] += len(s)
        if ("gov" if y > 0.5 else "opp") in s:
            hit += 1
            row[0] += 1
    return {"n": tot, "target": 1.0 - ps.alpha,
            "coverage": hit / tot if tot else float("nan"),
            "mean_set_size": size / tot if tot else float("nan"),
            "by_bucket": {k: {"n": v[1], "coverage": v[0] / v[1] if v[1] else None,
                              "mean_set_size": v[2] / v[1] if v[1] else None}
                          for k, v in sorted(per.items(),
                                             key=lambda kv: int(kv[0].split("-")[0]))}}


def probability_band_coverage(band: ProbabilityBand, prob, actual, min_rounds,
                              tourn) -> dict:
    """Share of cells whose held-out observed frequency lands inside the band."""
    cells: dict[str, list[int]] = {}
    for i, (p, n) in enumerate(zip(prob, min_rounds)):
        cells.setdefault(ProbabilityBand.key(int(n), float(p)), []).append(i)
    inside = total = 0
    rows = []
    for cell, idx in sorted(cells.items()):
        if len(idx) < PRED_MIN_CELL:
            continue
        p_mean = sum(float(prob[i]) for i in idx) / len(idx)
        observed = sum(float(actual[i]) for i in idx) / len(idx)
        lo, hi = band.interval(p_mean, int(cell.split("|")[0].split("-")[0]))
        ok = lo <= observed <= hi
        inside += int(ok)
        total += 1
        rows.append({"cell": cell, "n": len(idx), "predicted": p_mean,
                     "observed": observed, "lo": lo, "hi": hi, "inside": ok})
    return {"cells": total, "inside": inside,
            "coverage": inside / total if total else float("nan"),
            "target": 1.0 - band.alpha, "rows": rows}
