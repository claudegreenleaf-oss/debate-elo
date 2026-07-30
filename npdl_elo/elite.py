"""The elite-weighted arbiter: what "better at the top" is scored against.

Global log loss is the wrong tuning target for the complaint this exists to
answer. The complaint is about roughly the top hundred debaters, and 12,388
debaters' rounds drown them out: three mechanisms built precisely to fix
partner-carrying distortion (``partner_alpha``, ``mismatch_damp``,
``partner_split``) were all switched off because none moved a global number, which
is the expected result rather than a refutation of the mechanisms.

So the tuning target becomes

    L = sum_i w_i * logloss(round_i) / sum_i w_i

with ``w_i`` rising steeply in how elite the round's participants are. Every
round still contributes - ``w_i >= 1`` everywhere - so no calibration information
is thrown away, and because the weight is a smooth function of rating there is no
cliff at a rank boundary for a variant to game.

Global log loss does not disappear; it becomes a hard CONSTRAINT. That lesson is
already on the record in docs/product-measurement/SUMMARY.md section 5, where
sweeping a concentration parameter raised a set-membership metric monotonically
while log loss was minimised elsewhere - a naive maximiser of the headline metric
walks straight past the calibration optimum into overconfidence. Same trap here.

Where the weights come from
---------------------------
Eliteness is computed ONCE, from the shipped rating, over train-era rounds only,
and frozen to ``data/elite_weights.json`` as a per-match number. Every variant is
scored against that identical frozen weighting. If the weights came from the
rating under test, each variant would be judged on a different set of rounds and
no two results would be comparable - so the frozen artefact stores the round
weights themselves, not a recipe for recomputing them.

Two consequences worth being honest about:

*The arbiter is defined by the suspect.* The elite set comes from the rating
being complained about, so the arbiter can reward a variant for re-ordering the
region the current rating calls elite, and cannot reward one for discovering an
elite the current rating buried at rank 800. That is mitigated, not solved, by
making the ramp generous: at the shipped softness the weight is still 14x at
train-era rank 300 and 2.8x at rank 1000, so promoting someone from the high
hundreds does earn credit. It is a real ceiling on what this instrument can see.

*The weights use knowledge of who turned out to be elite; the forecasts do not.*
A 2019 round is weighted by a rating fitted through 2024. That is selection, not
leakage: each round's forecast still sees only rounds before it, the weight is
identical across every variant, and the whole point is to ask "how well does this
model do on the rounds involving people who really were the best". It is the same
move as evaluating a diagnostic on a cohort defined by later-confirmed outcome.

Which rounds get scored
-----------------------
The arbiter runs over the FULL forward-chained stream, not the held-out test era.
Measured on this dataset, the test era contains 179 rounds touching a frozen
top-100 debater (1.9% of it) because the 2024 elite have graduated by 2026, and
179 rounds cannot separate variants inside 0.14 nats of total headroom. The full
stream has 7,382 such rounds and an effective sample size of ~14,500. Every
forecast in it is still genuinely out-of-sample - ``run_elo`` predicts each round
before updating on it, whatever era it is in.

The global log-loss CONSTRAINT is scored on the established surface instead
(forward-chaining, test era, ``min_games=3``), because that is the number the
published 0.6219 and 0.6304 refer to and the constraint has to be comparable to
them.
"""
from __future__ import annotations

import json
import math
from dataclasses import dataclass

EPS = 1e-12

# --- the weight shape --------------------------------------------------------
# Chosen against the measured train-era rating distribution, not by feel:
#
#     rank    1  2209      rank  150  1806
#     rank   10  2029      rank  200  1773
#     rank   25  1970      rank  300  1732
#     rank   50  1902      rank  400  1702
#     rank  100  1844      rank 1000  1604      median (>=10 rounds) 1521
#
# SOFTNESS is about half the rank-100-to-rank-300 gap of 112 points, which puts
# the ramp's working range over roughly ranks 25-400 and leaves real credit
# available for promoting someone out of the high hundreds. AMPLITUDE 99 makes a
# clear top-100 round worth ~50x a median one and ~100x a round between
# nobodies, which is the "far above the median" the brief asks for while keeping
# every round's weight at or above 1.
SOFTNESS = 60.0
AMPLITUDE = 99.0
MIN_TRAIN_ROUNDS = 10     # below this a train-era rating is a prior, not a
                          # measurement, so it cannot confer eliteness
ELITE_RANK = 100          # the rank the ramp is centred on


def _sigmoid(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


# Two frozen surfaces, both built from the same frozen eliteness, because they
# answer different halves of the complaint and measurement showed one of them
# cannot answer both.
#
# MAX weights a round by its most elite participant. That loads the loss onto
# elite-vs-field rounds, which are lopsided and therefore already the easiest
# rounds in the dataset - measured at rung 0, the max-weighted loss is 0.6095
# against 0.6318 unweighted on the identical rounds. It is the right surface for
# "did this variant wreck the elite's calibration" and the wrong one for "did
# this variant order the elite better", because ordering information lives in
# rounds where two elites actually met and MAX dilutes those.
#
# BOTH weights a round by the LESS elite of the two sides, so it is near zero
# unless there is an elite on each side. That is where an ordering claim is
# observable at all. It has a smaller effective n (~6,600 against ~14,500), so
# it resolves less - which is a fact about how rarely elites meet, not a defect
# of the metric.
SHAPE_MAX = "max"
SHAPE_BOTH = "both"


@dataclass(frozen=True)
class EliteWeights:
    """Frozen round weights, plus what produced them."""
    round_weight: dict[int, float]        # match_id -> w, MAX shape
    round_weight_both: dict[int, float]   # match_id -> w, BOTH shape
    eliteness: dict[int, float]           # person_id -> e in 0..1
    meta: dict

    def w(self, match_id: int, shape: str = SHAPE_MAX) -> float:
        # A match with no frozen weight is one the freezing pass never saw,
        # which cannot happen for a rated match and must not silently become
        # weight zero if it ever does.
        table = self.round_weight if shape == SHAPE_MAX else self.round_weight_both
        return table.get(match_id, 1.0)


def build(matches, state, min_rounds: int = MIN_TRAIN_ROUNDS,
          softness: float = SOFTNESS, amplitude: float = AMPLITUDE,
          elite_rank: int = ELITE_RANK) -> EliteWeights:
    """Eliteness from a train-era engine state, and a weight for every match.

    ``state`` must be the result of running the shipped engine over train-era
    matches ONLY. ``matches`` is the full record - every match gets a weight,
    including train-era ones, because the arbiter scores the whole stream.
    """
    eligible = sorted(
        ((state.display(pid), state.games.get(pid, 0), pid)
         for pid in state.rating if state.games.get(pid, 0) >= min_rounds),
        reverse=True)
    if len(eligible) < elite_rank:
        raise ValueError(
            f"only {len(eligible)} debaters clear {min_rounds} train-era rounds; "
            f"cannot centre a ramp on rank {elite_rank}")
    r_ref = eligible[elite_rank - 1][0]

    eliteness = {pid: _sigmoid((r - r_ref) / softness)
                 for r, _, pid in eligible}

    # MAX: a round is about an elite to the extent that the most elite person in
    # it is elite. Not the mean over four people, which would dilute exactly the
    # elite-vs-field rounds that SET a top debater's rating.
    # BOTH: the less elite of the two SIDES, which is near zero unless an elite
    # stood on each side of the room.
    round_weight = {}
    round_weight_both = {}
    for m in matches:
        eg = max((eliteness.get(p, 0.0) for p in m.gov), default=0.0)
        eo = max((eliteness.get(p, 0.0) for p in m.opp), default=0.0)
        round_weight[m.match_id] = 1.0 + amplitude * max(eg, eo)
        round_weight_both[m.match_id] = 1.0 + amplitude * min(eg, eo)

    def _eff(table):
        tot = sum(table.values())
        return tot, tot * tot / sum(w * w for w in table.values())

    tot, n_eff = _eff(round_weight)
    tot_b, n_eff_b = _eff(round_weight_both)
    meta = {
        "softness": softness, "amplitude": amplitude,
        "min_train_rounds": min_rounds, "elite_rank": elite_rank,
        "reference_rating": r_ref,
        "train_era_debaters": len(state.rating),
        "eligible_debaters": len(eligible),
        "matches": len(round_weight),
        "total_weight": tot,
        "effective_n": n_eff,
        "rounds_weight_ge_10": sum(1 for w in round_weight.values() if w >= 10.0),
        "both_total_weight": tot_b,
        "both_effective_n": n_eff_b,
        "both_rounds_weight_ge_10": sum(1 for w in round_weight_both.values()
                                       if w >= 10.0),
    }
    return EliteWeights(round_weight, round_weight_both, eliteness, meta)


def save(ew: EliteWeights, path) -> None:
    json.dump({
        "meta": ew.meta,
        # Keys are strings in JSON; load() puts them back to int. Rounded to
        # 4dp, which is far finer than any delta this instrument can resolve and
        # keeps the artefact readable.
        "round_weight": {str(k): round(v, 4) for k, v in ew.round_weight.items()},
        "round_weight_both": {str(k): round(v, 4)
                              for k, v in ew.round_weight_both.items()},
        "eliteness": {str(k): round(v, 6) for k, v in ew.eliteness.items()
                      if v > 1e-4},
    }, open(path, "w"), indent=0)


def load(path) -> EliteWeights:
    raw = json.load(open(path))
    return EliteWeights(
        {int(k): v for k, v in raw["round_weight"].items()},
        {int(k): v for k, v in raw["round_weight_both"].items()},
        {int(k): v for k, v in raw["eliteness"].items()},
        raw["meta"])


# --- the loss ----------------------------------------------------------------

def elite_loss(preds, ew: EliteWeights, min_games: int = 0,
               shape: str = SHAPE_MAX) -> dict:
    """Elite-weighted log loss, and the unweighted loss on the same rounds.

    Both are returned because a variant that improves the weighted number while
    worsening the unweighted one on the identical round set has moved
    calibration around rather than learned anything, and that has to be visible.
    """
    sel = [p for p in preds if p.min_games >= min_games]
    if not sel:
        return {"n": 0}

    sw = swl = sl = 0.0
    sw2 = 0.0
    correct = decisive = 0
    ew_correct = ew_decisive = 0.0
    for p in sel:
        q = min(max(p.expected, EPS), 1 - EPS)
        y = p.actual
        ll = -(y * math.log(q) + (1 - y) * math.log(1 - q))
        w = ew.w(p.match.match_id, shape)
        sw += w
        sw2 += w * w
        swl += w * ll
        sl += ll
        if y != 0.5:
            decisive += 1
            hit = (q > 0.5) == (y > 0.5)
            correct += hit
            ew_decisive += w
            ew_correct += w * hit

    return {
        "n": len(sel),
        "shape": shape,
        "effective_n": sw * sw / sw2 if sw2 else 0.0,
        "elite_log_loss": swl / sw,
        "log_loss_same_rounds": sl / len(sel),
        "accuracy": correct / decisive if decisive else float("nan"),
        "elite_accuracy": ew_correct / ew_decisive if ew_decisive else float("nan"),
        "total_weight": sw,
    }


def compare(preds_a, preds_b, ew: EliteWeights, min_games: int = 0,
            shape: str = SHAPE_MAX) -> dict:
    """Paired elite-weighted delta between two variants, with a standard error.

    There are ~0.14 nats between a coin and the entropy floor and the shipped
    hybrid has already taken half of them, so an unpaired difference of a few
    ten-thousandths is indistinguishable from noise. Pairing per round removes
    almost all of the variance, because both variants see the same fixtures.

    Positive ``delta`` means B is WORSE than A (its loss is higher).
    """
    a = {p.match.match_id: p for p in preds_a if p.min_games >= min_games}
    b = {p.match.match_id: p for p in preds_b if p.min_games >= min_games}
    shared = a.keys() & b.keys()
    if not shared:
        return {"n": 0}

    def ll(p):
        q = min(max(p.expected, EPS), 1 - EPS)
        return -(p.actual * math.log(q) + (1 - p.actual) * math.log(1 - q))

    ws, ds = [], []
    for mid in shared:
        ws.append(ew.w(mid, shape))
        ds.append(ll(b[mid]) - ll(a[mid]))

    sw = sum(ws)
    mean = sum(w * d for w, d in zip(ws, ds)) / sw
    # Weighted standard error of a weighted mean, from the paired differences.
    var = sum(w * (d - mean) ** 2 for w, d in zip(ws, ds)) / sw
    n_eff = sw * sw / sum(w * w for w in ws)
    se = math.sqrt(var / n_eff) if n_eff > 0 else float("nan")
    return {
        "n": len(shared), "shape": shape, "effective_n": n_eff,
        "delta": mean, "se": se,
        "z": mean / se if se else float("nan"),
    }


# --- the calibration constraint ---------------------------------------------

CALIB_MIN_N = 200          # rounds behind a bucket before it can fail anything
CALIB_MIN_CLAIM = 0.10     # how far from a coin flip a bucket must sit to count


def calibration_ratio(preds, bins: int = 10, min_games: int = 0,
                      min_n: int = CALIB_MIN_N,
                      min_claim: float = CALIB_MIN_CLAIM) -> dict:
    """Worst overconfidence ratio, |pred-0.5| / |obs-0.5|, over usable buckets.

    Above 1.0 means the bucket claimed more than happened. One definition detail
    does all the work and the first version of this got it wrong:

    A bucket is only counted if its PREDICTION sits at least ``min_claim`` away
    from a coin flip. Dividing by ``obs - 0.5`` is unstable exactly where the
    observed rate is near 0.5, which is precisely what the middle buckets are: a
    bucket predicting 0.55 that comes in at 0.52 yields a ratio of 2.5 from a
    three-point miss. An earlier version included those and reported "worst
    bucket" figures swinging between 1.1x and 2.4x across parameter changes that
    moved global log loss by 0.0005 - it was measuring the instability of a
    ratio near zero, not calibration.

    Restricting to buckets that make a real directional claim is also the only
    reading under which a 1.20x ceiling means anything: nobody is harmed by a
    forecast of 0.55 landing at 0.52, and everybody is by 0.85 landing at 0.65.
    """
    table = calibration_table(preds, bins=bins, min_games=min_games)
    worst = 0.0
    worst_bin = None
    rows = []
    for row in table:
        claim = abs(row["predicted"] - 0.5)
        usable = row["n"] >= min_n and claim >= min_claim
        obs = abs(row["observed"] - 0.5)
        ratio = None
        if usable and obs > 1e-9:
            ratio = claim / obs
            if ratio > worst:
                worst, worst_bin = ratio, row["bin"]
        rows.append({**row, "ratio": ratio, "counted": usable})

    # Expected calibration error rides along, because it is stable everywhere and
    # a reader can sanity-check the ratio against it.
    tot = sum(r["n"] for r in table)
    ece = (sum(r["n"] * abs(r["predicted"] - r["observed"]) for r in table) / tot
           if tot else float("nan"))
    return {"worst_ratio": worst, "worst_bin": worst_bin, "ece": ece,
            "table": rows}


def calibration_table(preds, bins: int = 10, min_games: int = 0) -> list[dict]:
    """Reliability table. Mirrors evaluate.calibration, without the import cycle."""
    sel = [p for p in preds if p.min_games >= min_games]
    out = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        chunk = [p for p in sel
                 if (lo <= p.expected < hi) or (i == bins - 1 and p.expected == 1.0)]
        if not chunk:
            continue
        out.append({
            "bin": f"{lo:.1f}-{hi:.1f}",
            "n": len(chunk),
            "predicted": sum(p.expected for p in chunk) / len(chunk),
            "observed": sum(p.actual for p in chunk) / len(chunk),
        })
    return out


# --- the ranking-quality metric ---------------------------------------------
# There is no ranking-quality metric anywhere in this codebase; metrics() scores
# prediction only. These two are the first, and they measure different halves of
# the complaint.

def elite_concordance(preds, ew: EliteWeights, min_eliteness: float = 0.5) -> dict:
    """Ordering quality where it is directly observable: elite-vs-elite rounds.

    Restricted to rounds in which BOTH sides field someone elite, because those
    are the only rounds whose outcome is evidence about the ORDER of two elites
    rather than about the gap between an elite and the field. Reported as
    accuracy and as the area under the ROC curve, which unlike log loss is
    invariant to calibration - so it isolates ordering from confidence.
    """
    sel = []
    for p in preds:
        m = p.match
        g = max((ew.eliteness.get(x, 0.0) for x in m.gov), default=0.0)
        o = max((ew.eliteness.get(x, 0.0) for x in m.opp), default=0.0)
        if g >= min_eliteness and o >= min_eliteness and p.actual != 0.5:
            sel.append(p)
    if len(sel) < 20:
        return {"n": len(sel)}

    correct = sum(1 for p in sel if (p.expected > 0.5) == (p.actual > 0.5))
    # AUC by rank, ties at half credit.
    pos = [p.expected for p in sel if p.actual > 0.5]
    neg = [p.expected for p in sel if p.actual < 0.5]
    if not pos or not neg:
        return {"n": len(sel)}
    order = sorted([(v, 1) for v in pos] + [(v, 0) for v in neg])
    rank_sum = 0.0
    i = 0
    while i < len(order):
        j = i
        while j < len(order) and order[j][0] == order[i][0]:
            j += 1
        avg_rank = (i + j + 1) / 2.0        # 1-based average rank of the tie block
        rank_sum += sum(avg_rank for k in range(i, j) if order[k][1] == 1)
        i = j
    auc = (rank_sum - len(pos) * (len(pos) + 1) / 2.0) / (len(pos) * len(neg))
    return {"n": len(sel), "accuracy": correct / len(sel), "auc": auc,
            "wins": len(pos), "losses": len(neg)}


def rank_reliability(rank_a: dict[int, float], rank_b: dict[int, float],
                     ew: EliteWeights, min_eliteness: float = 0.5,
                     top_k: tuple[int, ...] = (25, 100)) -> dict:
    """Is the elite ORDER reproducible, or is it noise?

    Given two ratings fitted on disjoint halves of the record, this asks how
    much the two halves agree about the elite - by Spearman correlation over the
    frozen elite set, and by how much their top-k sets overlap. It needs no
    external truth, which is what makes it usable as a target: the NPDL's own
    rankings validate a set but must never be optimised toward, since they rank
    partnerships and reward attendance.

    "Suspect at the top" is exactly a reliability claim, so this is the metric
    the complaint is written in.
    """
    shared = [pid for pid in rank_a.keys() & rank_b.keys()
              if ew.eliteness.get(pid, 0.0) >= min_eliteness]
    if len(shared) < 10:
        return {"n": len(shared)}

    def ranks(d):
        order = sorted(shared, key=lambda p: -d[p])
        return {pid: i for i, pid in enumerate(order)}

    ra, rb = ranks(rank_a), ranks(rank_b)
    n = len(shared)
    mean = (n - 1) / 2.0
    va = [ra[p] - mean for p in shared]
    vb = [rb[p] - mean for p in shared]
    num = sum(x * y for x, y in zip(va, vb))
    den = math.sqrt(sum(x * x for x in va) * sum(y * y for y in vb))
    spearman = num / den if den else float("nan")

    out = {"n": n, "spearman": spearman}
    # Top-k overlap is measured over EVERYONE each half rates, not just the
    # frozen elite - a half that promotes a non-frozen debater into its top 25
    # should be seen doing it, not silently excluded.
    for k in top_k:
        ta = {p for p in sorted(rank_a, key=lambda x: -rank_a[x])[:k]}
        tb = {p for p in sorted(rank_b, key=lambda x: -rank_b[x])[:k]}
        out[f"top{k}_overlap"] = len(ta & tb) / k
    return out
