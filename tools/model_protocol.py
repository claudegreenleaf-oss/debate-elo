"""The one evaluation protocol every prediction model in this project is held to.

Every earlier bake-off in `tools/` picked its own eras, its own match subset and
its own metric, which is why their numbers cannot be laid side by side. This
module fixes all three so a candidate's score means the same thing as the
baseline's.

The protocol, in full:

- **Forward chaining.** A model may only use rounds strictly earlier than the
  one it is forecasting. Online models (Elo, Glicko) get this for free by
  replaying in order; batch models are refitted in chronological blocks.
- **Three eras, split by date.** Everything before `VAL_START` is fitting data
  that every model may use freely. `VAL_START .. VAL_END` is the validation era
  where hyperparameters and blend weights are chosen. `TEST_START` onward is
  touched exactly once, for the final table.
- **The same match set for everyone.** `test_keys()` returns the match ids that
  count, and a candidate that cannot score one of them is a failed candidate
  rather than a candidate with a smaller denominator. Comparing models on
  different subsets is how a model that quietly declines the hard rounds wins.
- **Log loss is primary.** Brier, accuracy on decisive rounds and expected
  calibration error are reported but never decide anything. Accuracy is the
  least informative of the four: it throws away the probability, which is the
  whole product.
- **Bootstrap confidence interval on the difference.** Round-level scores are
  not independent (a tournament shares a field, a judge pool and a day), so the
  bootstrap resamples *tournaments*, not rounds. A candidate ships only if the
  interval on (candidate minus baseline) excludes zero.

The eras are deliberately the ones the README already quotes, so the new numbers
can be read against the old ones.
"""
from __future__ import annotations

import hashlib
import math
import os
import pickle
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# Era boundaries. VAL_END and TEST_START are the same date by construction: a
# gap would waste rounds and an overlap would leak.
VAL_START = "2024-01-01"
VAL_END = "2025-01-26"
TEST_START = "2025-01-26"

# The scored set is EVERY test round, including debuts. A shipped predictor is
# asked about first-round novices too, and a protocol that hides them would
# reward a model that is good only where the rating already is. The README's
# 0.6335 / 64.2% row is on this set.
MIN_GAMES = 0

# Reported alongside, never used to decide anything: a rating built on fewer
# than three prior rounds is a prior rather than a measurement, so the same
# table is cut at three as well.
EXPERIENCE_CUTS = (0, 3, 10, 25)

EPS = 1e-12
SEED = 20260917

# The integration gate. A candidate ships only if it beats the RE-TUNED
# baseline on the test era by at least this much log loss, with the bootstrap
# interval on the difference excluding zero. 0.004 nats is about 3% of the
# ~0.14 nats the README's entropy floor says is available to any model at all,
# which is the smallest improvement worth a second model in the codebase.
GATE_MIN_DELTA = 0.004


def cache_dir() -> Path:
    d = Path(__file__).resolve().parent.parent / ".cache"
    d.mkdir(exist_ok=True)
    return d


def load_inputs(db_path: str | None = None):
    """Matches plus the side tables `run_elo` needs, cached to a pickle.

    The SQLite side takes minutes and every experiment needs the identical
    inputs, so it is paid once. The cache key is the database's size and mtime:
    a rebuilt database invalidates it rather than silently serving stale rounds.
    """
    from npdl_elo import db
    from npdl_elo.config import DATA
    from npdl_elo.ratings import (load_leagues, load_matches, load_schools,
                                  load_speaks)

    path = db_path or str(DATA / "npdl.sqlite")
    st = os.stat(path)
    key = hashlib.sha256(f"{path}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    cached = cache_dir() / f"inputs_{key}.pkl"
    if cached.exists():
        with cached.open("rb") as f:
            return pickle.load(f)

    conn = db.connect(path)
    t0 = time.perf_counter()
    matches = load_matches(conn)
    ctx = {"schools": load_schools(conn), "leagues": load_leagues(conn),
           "speaks": load_speaks(conn)}
    print(f"loaded {len(matches):,} matches in {time.perf_counter() - t0:.0f}s", flush=True)
    with cached.open("wb") as f:
        pickle.dump((matches, ctx), f, protocol=4)
    return matches, ctx


def load_causal_speaks(matches, db_path: str | None = None):
    """The predictor's own speaker-point table, cached like the match load.

    Separate from `ctx["speaks"]`, which the rating engine uses and which is
    standardised over the whole database. See `npdl_elo.predictor` for why the
    predictor cannot inherit that.
    """
    from npdl_elo import db, predictor
    from npdl_elo.config import DATA

    path = db_path or str(DATA / "npdl.sqlite")
    st = os.stat(path)
    key = hashlib.sha256(
        f"causal_speaks|{path}|{st.st_size}|{st.st_mtime_ns}|"
        f"{predictor.SPEAK_JUDGE_KAPPA}|{predictor.SPEAK_EVENT_KAPPA}".encode()
    ).hexdigest()[:16]
    cached = cache_dir() / f"speaks_{key}.pkl"
    if cached.exists():
        with cached.open("rb") as f:
            return pickle.load(f)
    t0 = time.perf_counter()
    out = predictor.load_causal_speaks(db.connect(path), matches)
    print(f"causal speaks: {len(out):,} scores in {time.perf_counter() - t0:.0f}s",
          flush=True)
    with cached.open("wb") as f:
        pickle.dump(out, f, protocol=4)
    return out


def era_of(date: str) -> str:
    d = date[:10]
    if d < VAL_START:
        return "train"
    if d < VAL_END:
        return "val"
    return "test"


@dataclass(frozen=True)
class Scored:
    """One model's probabilities on one era, aligned to `keys`."""
    name: str
    keys: tuple
    prob: np.ndarray
    actual: np.ndarray
    tourn: np.ndarray
    min_games: np.ndarray

    def mask(self, min_games: int = MIN_GAMES) -> np.ndarray:
        return self.min_games >= min_games


def log_loss(prob: np.ndarray, actual: np.ndarray) -> float:
    q = np.clip(prob, EPS, 1 - EPS)
    return float(np.mean(-(actual * np.log(q) + (1 - actual) * np.log(1 - q))))


def per_round_loss(prob: np.ndarray, actual: np.ndarray) -> np.ndarray:
    q = np.clip(prob, EPS, 1 - EPS)
    return -(actual * np.log(q) + (1 - actual) * np.log(1 - q))


def brier(prob: np.ndarray, actual: np.ndarray) -> float:
    return float(np.mean((np.clip(prob, EPS, 1 - EPS) - actual) ** 2))


def accuracy(prob: np.ndarray, actual: np.ndarray) -> float:
    """Share of decisive rounds called the right way.

    A tied ballot (actual 0.5) has no right answer, so it is excluded rather
    than counted as half a hit, which would let a model inflate the figure by
    predicting 0.5 everywhere.
    """
    dec = actual != 0.5
    if not dec.any():
        return float("nan")
    return float(np.mean((prob[dec] > 0.5) == (actual[dec] > 0.5)))


def ece(prob: np.ndarray, actual: np.ndarray, bins: int = 10) -> float:
    """Expected calibration error: mean |predicted - observed| over equal-width
    bins, weighted by how many rounds fall in each."""
    total = 0.0
    n = len(prob)
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        sel = (prob >= lo) & (prob < hi) if i < bins - 1 else (prob >= lo) & (prob <= 1.0)
        if not sel.any():
            continue
        total += sel.sum() / n * abs(prob[sel].mean() - actual[sel].mean())
    return float(total)


def reliability(prob: np.ndarray, actual: np.ndarray, bins: int = 10) -> list[dict]:
    out = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        sel = (prob >= lo) & (prob < hi) if i < bins - 1 else (prob >= lo) & (prob <= 1.0)
        if not sel.any():
            continue
        out.append({"bin": f"{lo:.1f}-{hi:.1f}", "n": int(sel.sum()),
                    "predicted": float(prob[sel].mean()),
                    "observed": float(actual[sel].mean())})
    return out


def summarise(prob: np.ndarray, actual: np.ndarray) -> dict:
    return {"n": int(len(prob)), "log_loss": log_loss(prob, actual),
            "brier": brier(prob, actual), "accuracy": accuracy(prob, actual),
            "ece": ece(prob, actual)}


def by_experience(s: "Scored") -> dict:
    """The same summary, cut by how many rounds the least-seen debater has.

    A model can win overall purely by being better on debuts, which is a
    different claim from being a better model, so the table always shows both.
    """
    out = {}
    for cut in EXPERIENCE_CUTS:
        sel = s.min_games >= cut
        if sel.any():
            out[f"min_games_{cut}"] = summarise(s.prob[sel], s.actual[sel])
    return out


def bootstrap_delta(prob_a: np.ndarray, prob_b: np.ndarray, actual: np.ndarray,
                    tourn: np.ndarray, n_boot: int = 2000,
                    seed: int = SEED) -> dict:
    """Confidence interval on (A minus B) mean log loss, clustered by tournament.

    Rounds inside a tournament share a field, a judge pool and a day, so their
    residuals are correlated and a round-level bootstrap would report an
    interval several times too narrow. Resampling whole tournaments with
    replacement keeps that correlation intact.
    """
    la = per_round_loss(prob_a, actual)
    lb = per_round_loss(prob_b, actual)
    diff = la - lb

    order = np.argsort(tourn, kind="stable")
    t_sorted = tourn[order]
    d_sorted = diff[order]
    bounds = np.searchsorted(t_sorted, np.unique(t_sorted), side="left")
    bounds = np.append(bounds, len(t_sorted))
    sums = np.add.reduceat(d_sorted, bounds[:-1])
    counts = np.diff(bounds)

    rng = np.random.default_rng(seed)
    k = len(sums)
    idx = rng.integers(0, k, size=(n_boot, k))
    boot = sums[idx].sum(axis=1) / counts[idx].sum(axis=1)
    lo, hi = np.percentile(boot, [2.5, 97.5])
    return {"delta": float(diff.mean()), "lo": float(lo), "hi": float(hi),
            "clusters": int(k), "excludes_zero": bool(lo > 0 or hi < 0)}


def fmt_ci(d: dict) -> str:
    return f"{d['delta']:+.5f} [{d['lo']:+.5f}, {d['hi']:+.5f}]"


def align(scored: list[Scored]) -> list[Scored]:
    """Restrict every model to the intersection of the rounds they all scored.

    Returns new Scored objects so the caller cannot accidentally compare a
    trimmed model against an untrimmed one.
    """
    common = set(scored[0].keys)
    for s in scored[1:]:
        common &= set(s.keys)
    if not common:
        raise ValueError("no rounds are scored by every model")
    out = []
    for s in scored:
        keep = np.array([k in common for k in s.keys])
        order = np.argsort(np.array([k for k, f in zip(s.keys, keep) if f]), kind="stable")
        sel = np.where(keep)[0][order]
        out.append(Scored(s.name, tuple(np.array(s.keys)[sel]), s.prob[sel],
                          s.actual[sel], s.tourn[sel], s.min_games[sel]))
    ref = out[0]
    for s in out[1:]:
        # The outcomes are compared with a tolerance, not exactly: a 2-1 ballot
        # is two thirds, and a model whose feature matrix was stored as float32
        # carries a different last bit of it than one that stayed in float64.
        # That is not a misalignment, and treating it as one rejected every
        # stacker in the table.
        if s.keys != ref.keys or not np.allclose(s.actual, ref.actual, atol=1e-6):
            raise ValueError(f"{s.name} does not line up with {ref.name}")
    return out


def entropy_floor(p: float) -> float:
    p = min(max(p, EPS), 1 - EPS)
    return -(p * math.log(p) + (1 - p) * math.log(1 - p))
