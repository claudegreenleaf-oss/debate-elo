"""Build and cache the causal feature matrix the stacker candidates train on.

`npdl_elo.features.build` walks every match in order and emits only what was
knowable before the round started. It is the expensive step, so it is done once
and written to `.cache/` keyed by the database and the Elo parameters that feed
the rating features: change either and the cache misses rather than quietly
serving a matrix built against a different engine.
"""
from __future__ import annotations

import hashlib
import json
import pickle
import sys
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import db, features
from npdl_elo.config import DATA
from npdl_elo.ratings import EloParams
from tools.model_protocol import cache_dir, load_inputs


def feature_cache_path(params: EloParams) -> Path:
    key = hashlib.sha256(
        json.dumps(asdict(params), sort_keys=True).encode()
        + b"|" + "\x00".join(features.FEATURES).encode()
    ).hexdigest()[:16]
    return cache_dir() / f"features_{key}.pkl"


def load_features(params: EloParams | None = None, db_path: str | None = None):
    """``(X, y, meta)`` where meta carries match id, tournament, date and the
    prior-experience count of the least-seen debater, one row per match."""
    params = params or EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    path = feature_cache_path(params)
    if path.exists():
        with path.open("rb") as f:
            return pickle.load(f)

    matches, ctx = load_inputs(db_path)
    conn = db.connect(db_path or str(DATA / "npdl.sqlite"))
    t0 = time.perf_counter()
    X, y, kept = features.build(conn, matches, params, ctx["schools"])
    print(f"built {len(X):,} x {len(X[0])} features in {time.perf_counter() - t0:.0f}s",
          flush=True)

    # Prior-round counts of the least-seen debater, recomputed here rather than
    # taken from run_elo: the feature matrix drops matches, so the two lists are
    # not index-aligned and borrowing the other one's array would silently
    # misattribute every row after the first drop.
    seen: dict[int, int] = {}
    prior = []
    for m in kept:
        prior.append(min(seen.get(p, 0) for p in m.gov + m.opp))
        for p in m.gov + m.opp:
            seen[p] = seen.get(p, 0) + 1

    Xa = np.asarray(X, dtype=np.float32)
    ya = np.asarray(y, dtype=np.float32)
    meta = {
        "match_id": np.array([m.match_id for m in kept], dtype=np.int64),
        "tourn_id": np.array([m.tourn_id for m in kept], dtype=np.int64),
        "date": np.array([m.date[:10] for m in kept], dtype="U10"),
        "min_games": np.array(prior, dtype=np.int64),
        "features": list(features.FEATURES),
    }
    with path.open("wb") as f:
        pickle.dump((Xa, ya, meta), f, protocol=4)
    return Xa, ya, meta


def main() -> int:
    X, y, meta = load_features()
    print(f"{X.shape[0]:,} rows x {X.shape[1]} columns")
    print(f"cached at {feature_cache_path(EloParams(**json.loads((DATA / 'elo_params.json').read_text())))}")
    finite = np.isfinite(X).all(axis=0)
    bad = [meta["features"][i] for i, ok in enumerate(finite) if not ok]
    print("columns with non-finite values:", bad or "none")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
