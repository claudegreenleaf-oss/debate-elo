"""Shared harness for the cold-start question: what beats Elo at low experience?

Four fifths of every match in the database has a debater with fewer than twenty
prior rounds on one side of it, so this is not a niche. It is also not isolated:
a veteran's rating moves according to whether beating a newcomer was supposed to
be easy, so a badly-estimated newcomer corrupts the rating of everyone who meets
them. Any candidate is therefore reported across ALL experience bands, never
just the one it targets - a method that helps novices and quietly poisons the
top of the table is not an improvement, and a method that helps novices AND
lifts the 40+ band is doing the thing that actually matters.

Every engine is scored on identical matches with an identical definition of
experience. `PRIOR` is computed once over the full chronological stream, so a
batch method that counts appearances per block cannot end up with a different -
and quietly easier - notion of who was inexperienced than an incremental one.

Import this; the engines live in cs_*.py.
"""
from __future__ import annotations

import json
import math
import os
import sys

sys.path.insert(0, os.path.expanduser("~/debate-elo"))

from npdl_elo import db, evaluate
from npdl_elo.ratings import (EloParams, Match, Pred, load_leagues, load_matches,
                              load_schools)

HOME = os.path.expanduser("~/debate-elo")
DATA = f"{HOME}/data"
EPS = 1e-9

# Four bands below twenty, because that is the region under study; two above,
# to catch collateral damage and the spillover that motivates the whole thing.
BANDS = [(0, 1), (2, 4), (5, 9), (10, 19), (20, 39), (40, 10 ** 9)]


def band_label(b) -> str:
    return f"{b[0]}-{b[1]}" if b[1] < 10 ** 9 else f"{b[0]}+"


def band_of(n: int) -> int:
    return next(i for i, b in enumerate(BANDS) if b[0] <= n <= b[1])


class Ctx:
    """Everything an engine needs, loaded once."""

    def __init__(self, divisions=None):
        self.conn = db.connect(f"{DATA}/npdl.sqlite")
        self.matches: list[Match] = load_matches(self.conn, divisions)
        self.schools = load_schools(self.conn)
        self.leagues = load_leagues(self.conn)
        self.val, self.test = evaluate.split_eras(self.matches)
        self.params = EloParams(**json.load(open(f"{DATA}/elo_params.json")))

        # Canonical experience: prior rounds of the least-seen debater, over the
        # whole stream, independent of any engine's own bookkeeping.
        self.prior: dict[int, int] = {}
        seen: dict[int, int] = {}
        for m in self.matches:
            self.prior[m.match_id] = min(seen.get(p, 0) for p in m.gov + m.opp)
            for p in m.gov + m.opp:
                seen[p] = seen.get(p, 0) + 1
        self.career = dict(seen)

        self.train = [m for m in self.matches if m.date[:10] < self.test]
        self.test_matches = [m for m in self.matches if m.date[:10] >= self.test]
        self.by_id = {m.match_id: m for m in self.matches}

    def preds(self, pmap: dict[int, float]) -> list[Pred]:
        """Turn {match_id: P(gov)} into scoreable predictions on the test era."""
        out = []
        for m in self.test_matches:
            p = pmap.get(m.match_id)
            if p is None:
                continue
            out.append(Pred(min(max(float(p), EPS), 1 - EPS), m.gov_score, m,
                            self.prior[m.match_id]))
        return out


def band_stats(preds: list[Pred]) -> list[dict | None]:
    """Log loss / accuracy inside each experience band."""
    out = []
    for i, _ in enumerate(BANDS):
        sel = [p for p in preds if band_of(p.min_games) == i]
        out.append(evaluate.metrics(sel) if len(sel) >= 40 else None)
    return out


def header(title: str) -> None:
    print(f"\n{title}")
    cols = "".join(f"{band_label(b):>10}" for b in BANDS)
    print(f"  {'engine':<26}{cols}{'overall':>10}{'n':>8}")
    print("  " + "-" * (26 + 10 * len(BANDS) + 18))


def row(label: str, preds: list[Pred], key: str = "log_loss",
        base: list[float] | None = None) -> list[float]:
    """One line of the band table. Returns the per-band numbers for diffing."""
    st = band_stats(preds)
    vals = [s[key] if s else float("nan") for s in st]
    cells = ""
    for i, v in enumerate(vals):
        if math.isnan(v):
            cells += f"{'-':>10}"
        elif base is None:
            cells += f"{v:>10.4f}" if key != "accuracy" else f"{100*v:>9.2f}%"
        else:
            d = v - base[i]
            cells += f"{d:>+10.4f}" if key != "accuracy" else f"{100*d:>+9.2f}%"
    ov = evaluate.metrics(preds)
    o = ov.get(key, float("nan"))
    otxt = (f"{o:>10.4f}" if key != "accuracy" else f"{100*o:>9.2f}%")
    print(f"  {label:<26}{cells}{otxt}{ov.get('n', 0):>8,}", flush=True)
    return vals


def align(pmaps: dict[str, dict[int, float]]) -> set[int]:
    """Match ids every engine managed to predict - the only fair comparison set."""
    ids = None
    for pm in pmaps.values():
        s = set(pm)
        ids = s if ids is None else (ids & s)
    return ids or set()


def compare(ctx: Ctx, pmaps: dict[str, dict[int, float]], title: str,
            baseline: str = "Elo (tuned)") -> None:
    """Print the log-loss and accuracy band tables, then deltas vs the baseline."""
    ids = align(pmaps)
    pmaps = {k: {i: v for i, v in pm.items() if i in ids} for k, pm in pmaps.items()}
    preds = {k: ctx.preds(pm) for k, pm in pmaps.items()}

    header(f"{title}  -  log loss (lower is better)")
    base = None
    for k, pr in preds.items():
        v = row(k, pr)
        if k == baseline:
            base = v
    header(f"{title}  -  accuracy")
    for k, pr in preds.items():
        row(k, pr, "accuracy")

    if base is not None:
        header(f"{title}  -  log loss CHANGE vs {baseline} (negative = better)")
        for k, pr in preds.items():
            if k != baseline:
                row(k, pr, "log_loss", base)


def save(name: str, pmap: dict[int, float]) -> None:
    """Cache an engine's test-era probabilities so later runs can blend them."""
    os.makedirs(f"{DATA}/coldstart", exist_ok=True)
    json.dump({str(k): v for k, v in pmap.items()},
              open(f"{DATA}/coldstart/{name}.json", "w"))


def load(name: str) -> dict[int, float]:
    with open(f"{DATA}/coldstart/{name}.json") as fh:
        return {int(k): v for k, v in json.load(fh).items()}
