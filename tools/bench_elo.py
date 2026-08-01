"""Time, profile and regression-check `run_elo`.

`run_elo` is the hot loop: ~50k matches per pass, and the tuning tools in this
directory call it thousands of times, so a 20% saving there is hours of sweep
time. This script exists so that optimisation is driven by a profile rather
than by guesswork, and so that "the output did not change" is a claim backed by
a bit-level comparison rather than by eyeballing a leaderboard.

    python tools/bench_elo.py --save-baseline     # before touching anything
    python tools/bench_elo.py --profile           # where the time actually goes
    python tools/bench_elo.py                     # time + check vs baseline

The baseline is every Pred.expected in order plus every final rating, written
as raw float64. Comparison is exact: these are deterministic replays of the
same arithmetic, so anything other than bit-identical means the engine changed.
"""
from __future__ import annotations

import argparse
import array
import cProfile
import hashlib
import pstats
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from npdl_elo import db
from npdl_elo.config import DATA
from npdl_elo.ratings import (EloParams, load_leagues, load_matches,
                              load_schools, load_speaks, run_elo)

BASELINE = Path(__file__).resolve().parent.parent / "data" / "bench_baseline.f64"


CACHE = Path(__file__).resolve().parent.parent / "data" / "bench_inputs.pkl"


def load_all(use_cache: bool = True):
    """Everything run_elo sees in production, loaded once.

    Cached to a pickle because the SQLite side of this takes over two minutes,
    which would otherwise dominate every measurement of a 1.5s loop.
    """
    import json
    import pickle
    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    if use_cache and CACHE.exists():
        t0 = time.perf_counter()
        matches, ctx = pickle.loads(CACHE.read_bytes())
        return params, matches, ctx, time.perf_counter() - t0
    conn = db.connect()
    t0 = time.perf_counter()
    matches = load_matches(conn)
    t_m = time.perf_counter() - t0
    ctx = {"schools": load_schools(conn), "leagues": load_leagues(conn),
           "speaks": load_speaks(conn)}
    load_s = time.perf_counter() - t0
    print(f"  load_matches {t_m:.1f}s, side tables {load_s - t_m:.1f}s")
    CACHE.write_bytes(pickle.dumps((matches, ctx)))
    return params, matches, ctx, load_s


def load_fingerprint(matches) -> str:
    """Hash of every field of every Match, in order.

    Separate from the prediction fingerprint because judge_exp only reaches the
    arithmetic when judge_exp_weight is non-zero, and it is currently zero - so
    the loader could be broken without a single prediction moving.
    """
    h = hashlib.sha256()
    for m in matches:
        h.update(repr((
            m.match_id, m.tourn_id, m.event_id, m.round_id, m.season, m.date,
            m.division, m.is_elim, m.n_ballots, m.field_size, m.margin_z,
            m.judge_exp, m.judge_exp_format, m.gov_score, m.gov, m.opp,
            m.sort_key, m.elim_sections)).encode())
    return h.hexdigest()[:16]


def fingerprint(state, preds) -> array.array:
    """Every number the engine is judged on, in a fixed order.

    Predictions in match order, then final ratings sorted by person, so the
    comparison is insensitive to dict iteration order but sensitive to any
    change in arithmetic.
    """
    out = array.array("d", [p.expected for p in preds])
    out.extend(state.rating[pid] for pid in sorted(state.rating))
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--repeat", type=int, default=3,
                    help="timed passes; the best is reported")
    ap.add_argument("--profile", action="store_true")
    ap.add_argument("--save-baseline", action="store_true")
    ap.add_argument("--no-check", action="store_true")
    ap.add_argument("--no-cache", action="store_true",
                    help="reload from SQLite and time the loaders")
    args = ap.parse_args()

    params, matches, ctx, load_s = load_all(use_cache=not args.no_cache)
    print(f"loaded {len(matches):,} matches, {len(ctx['speaks']):,} speak scores "
          f"in {load_s:.1f}s")
    print(f"loader fingerprint {load_fingerprint(matches)}")

    if args.profile:
        pr = cProfile.Profile()
        pr.enable()
        state, preds = run_elo(matches, params, **ctx)
        pr.disable()
        st = pstats.Stats(pr)
        st.sort_stats("tottime").print_stats(25)
    else:
        best = float("inf")
        for _ in range(args.repeat):
            t0 = time.perf_counter()
            state, preds = run_elo(matches, params, **ctx)
            best = min(best, time.perf_counter() - t0)
        print(f"run_elo: {best:.3f}s best of {args.repeat} "
              f"({len(matches) / best:,.0f} matches/s)")

    fp = fingerprint(state, preds)
    digest = hashlib.sha256(fp.tobytes()).hexdigest()[:16]
    print(f"{len(preds):,} predictions, {len(state.rating):,} rated debaters, "
          f"fingerprint {digest}")

    if args.save_baseline:
        BASELINE.write_bytes(fp.tobytes())
        print(f"baseline written to {BASELINE}")
        return 0

    if args.no_check:
        return 0
    if not BASELINE.exists():
        print("no baseline to check against; run --save-baseline first")
        return 0

    ref = array.array("d")
    ref.frombytes(BASELINE.read_bytes())
    if len(ref) != len(fp):
        print(f"FAIL: baseline has {len(ref):,} values, this run has {len(fp):,}")
        return 1
    if ref.tobytes() == fp.tobytes():
        print("OK: bit-identical to baseline")
        return 0
    worst = max(abs(a - b) for a, b in zip(ref, fp))
    n_diff = sum(1 for a, b in zip(ref, fp) if a != b)
    print(f"FAIL: {n_diff:,} values differ, max abs diff {worst:.3e}")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
