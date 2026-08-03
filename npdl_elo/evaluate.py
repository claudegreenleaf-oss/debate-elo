"""Measure and tune rating accuracy.

Every prediction scored here is genuinely out-of-sample: the engines forecast
each round using only ratings built from earlier rounds, then update. That
forward-chaining protocol is the honest way to evaluate an online rating system
- there is no way for information about a round to leak into its own forecast.

Hyperparameters (K schedule, side advantage, season carry, panel weighting) are
chosen by minimising log loss on a validation era, then reported once on a
later, untouched test era.
"""
from __future__ import annotations

import dataclasses
import itertools
import logging
import math
import random
from dataclasses import asdict

from .ratings import (EloParams, GlickoParams, Match, Pred, load_leagues,
                      load_schools, load_speaks, run_elo, run_glicko)

log = logging.getLogger(__name__)

EPS = 1e-12


def metrics(preds: list[Pred], min_games: int = 0, division: str | None = None) -> dict:
    """Accuracy statistics over predictions, optionally restricted to debaters
    with at least ``min_games`` prior rounds (a rating with no evidence behind
    it tells you nothing, and including those flatters nobody)."""
    sel = [p for p in preds if p.min_games >= min_games]
    if division:
        sel = [p for p in sel if p.match.division == division]
    if not sel:
        return {"n": 0}

    ll = brier = 0.0
    correct = decisive = 0
    for p in sel:
        q = min(max(p.expected, EPS), 1 - EPS)
        y = p.actual
        ll += -(y * math.log(q) + (1 - y) * math.log(1 - q))
        brier += (q - y) ** 2
        if y != 0.5:
            decisive += 1
            if (q > 0.5) == (y > 0.5):
                correct += 1

    n = len(sel)
    # Baseline: a coin flip, which is what you get with no ratings at all.
    base_rate = sum(p.actual for p in sel) / n
    b = min(max(base_rate, EPS), 1 - EPS)
    base_ll = -sum(
        p.actual * math.log(b) + (1 - p.actual) * math.log(1 - b) for p in sel
    ) / n

    return {
        "n": n,
        "log_loss": ll / n,
        "brier": brier / n,
        "accuracy": correct / decisive if decisive else float("nan"),
        "decisive": decisive,
        "baseline_log_loss": base_ll,
        "skill": 1 - (ll / n) / base_ll if base_ll else 0.0,
    }


def calibration(preds: list[Pred], bins: int = 10, min_games: int = 0,
                division: str | None = None) -> list[dict]:
    """Do rounds we call 70% actually go 70%? Reliability table."""
    sel = [p for p in preds if p.min_games >= min_games]
    if division:
        sel = [p for p in sel if p.match.division == division]
    out = []
    for i in range(bins):
        lo, hi = i / bins, (i + 1) / bins
        chunk = [p for p in sel if (lo <= p.expected < hi) or (i == bins - 1 and p.expected == 1.0)]
        if not chunk:
            continue
        out.append({
            "bin": f"{lo:.1f}-{hi:.1f}",
            "n": len(chunk),
            "predicted": sum(p.expected for p in chunk) / len(chunk),
            "observed": sum(p.actual for p in chunk) / len(chunk),
        })
    return out


def split_eras(matches: list[Match], val_frac: float = 0.15, test_frac: float = 0.15):
    """Chronological train / validation / test boundaries (by date, not index)."""
    dates = sorted({m.date[:10] for m in matches if m.date})
    if len(dates) < 3:
        return None, None
    v = dates[int(len(dates) * (1 - val_frac - test_frac))]
    t = dates[int(len(dates) * (1 - test_frac))]
    return v, t


# --- tuning ------------------------------------------------------------------

# Every grid below must CONTAIN the shipped value of its parameter, or the
# search cannot even rediscover the configuration that is live, let alone beat
# it. Four of these used to exclude it - k_tau topped out at 40 against a
# shipped 90, season_carry at 1.0 against 1.15, motion_shrink at 12 against 50,
# margin_weight at 0.5 against 0.6 - so `tune` was searching a box the current
# engine does not sit in.
SEARCH_SPACE = {
    "k_init": [24.0, 32.0, 40.0, 56.0, 72.0, 90.0, 110.0, 140.0],
    # Extended past 72 because the first national-scale fit pinned every
    # one of the four formats at 72 - the old maximum. A parameter resting
    # on a bound means the bound was the constraint, not the data.
    "k_final": [8.0, 12.0, 16.0, 24.0, 32.0],
    "k_tau": [8.0, 15.0, 25.0, 40.0, 60.0, 90.0, 130.0],
    "side_adv": [-20.0, -10.0, 0.0, 10.0, 20.0],
    "panel_exp": [0.0, 0.25, 0.5, 1.0],
    "season_carry": [0.6, 0.75, 0.85, 1.0, 1.15, 1.3],
    "elim_weight": [0.5, 0.75, 1.0, 1.25],
    "partner_alpha": [0.5, 0.6, 0.7, 0.8, 0.9, 1.0],
    # Likewise pinned at 0.8. 1.0 is the meaningful end point: the team is
    # its stronger debater and the weaker one contributes nothing to the
    # expectation. Worth being able to say the data wants that, or not.
    "mismatch_damp": [0.0, 0.5, 1.0, 2.0],
    "motion_shrink": [0.0, 2.0, 5.0, 12.0, 25.0, 50.0, 100.0],
    "field_exp": [0.0, 0.15, 0.25],
    "prior_kappa": [0.0, 2.0, 5.0, 10.0, 20.0],
    "margin_weight": [0.0, 0.1, 0.2, 0.35, 0.5, 0.6, 0.75],
}


def tune_elo(
    matches: list[Match],
    val_start: str,
    val_end: str,
    n_samples: int = 400,
    min_games: int = 3,
    seed: int = 11,
    division: str | None = None,
    ctx: dict | None = None,
    base: EloParams | None = None,
) -> tuple[EloParams, dict, list[tuple[float, EloParams]]]:
    """Random search over the Elo hyperparameters, scored on the validation era.

    ``base`` supplies the value of every parameter SEARCH_SPACE does not sweep.
    It matters more than it looks: without it the search starts from
    ``EloParams()``, whose defaults switch off time_k, home_league_adj,
    elim_depth_exp, margin_ramp, monotone_result and the whole speaks fusion -
    all of which the shipped configuration has on. Tuning would then optimise a
    different, much plainer engine than the one that ships, and because the
    caller writes the winner straight back over the params file, the mechanisms
    missing from the grid would be silently zeroed out on the way through.
    Pass the live parameters here.
    """
    rng = random.Random(seed)
    base = base or EloParams()
    keys = list(SEARCH_SPACE)
    grid_size = math.prod(len(SEARCH_SPACE[k]) for k in keys)

    if grid_size <= n_samples:
        combos = [dict(zip(keys, vals)) for vals in itertools.product(*SEARCH_SPACE.values())]
    else:
        combos, seen = [], set()
        while len(combos) < n_samples:
            pick = {k: rng.choice(SEARCH_SPACE[k]) for k in keys}
            sig = tuple(pick.values())
            if sig in seen:
                continue
            seen.add(sig)
            combos.append(pick)

    val = [m for m in matches if val_start <= m.date[:10] < val_end]
    log.info("tuning over %d configs, %d validation matches", len(combos), len(val))

    scored: list[tuple[float, EloParams]] = []
    for i, combo in enumerate(combos, 1):
        params = dataclasses.replace(base, **combo)
        _, preds = run_elo(matches, params, predict_from=val_start, **(ctx or {}))
        preds = [p for p in preds if p.match.date[:10] < val_end]
        stats = metrics(preds, min_games=min_games, division=division)
        if stats["n"]:
            scored.append((stats["log_loss"], params))
        if i % 50 == 0:
            log.info("  %d/%d evaluated (best %.5f)", i, len(combos), min(s[0] for s in scored))

    scored.sort(key=lambda x: x[0])
    best_ll, best = scored[0]
    return best, {"val_log_loss": best_ll, "configs": len(scored)}, scored[:15]


def evaluate_final(
    matches: list[Match],
    params: EloParams,
    test_start: str,
    min_games: int = 3,
    division: str | None = None,
    ctx: dict | None = None,
) -> dict:
    """Score the chosen configuration on the untouched test era."""
    _, preds = run_elo(matches, params, predict_from=test_start, **(ctx or {}))
    out = {
        "params": asdict(params),
        "division": division or "all",
        "all": metrics(preds, division=division),
        "experienced": metrics(preds, min_games=min_games, division=division),
        "calibration": calibration(preds, min_games=min_games, division=division),
        "by_division": {
            d: metrics(preds, min_games=min_games, division=d)
            for d in sorted({p.match.division for p in preds})
        },
    }
    for cut in (0, 5, 10, 20):
        out[f"min_games_{cut}"] = metrics(preds, min_games=cut, division=division)
    return out


def compare_engines(
    matches: list[Match],
    elo_params: EloParams,
    test_start: str,
    min_games: int = 3,
    division: str | None = None,
    ctx: dict | None = None,
) -> dict:
    _, elo_preds = run_elo(matches, elo_params, predict_from=test_start, **(ctx or {}))

    best_g, best_stats = None, None
    for side in (elo_params.side_adv, 0.0):
        for tau in (0.3, 0.5, 0.8):
            gp = GlickoParams(tau=tau, side_adv=side)
            _, gpreds, _, _ = run_glicko(matches, gp, predict_from=test_start)
            st = metrics(gpreds, min_games=min_games, division=division)
            if st["n"] and (best_stats is None or st["log_loss"] < best_stats["log_loss"]):
                best_g, best_stats = gp, st

    return {
        "elo": metrics(elo_preds, min_games=min_games, division=division),
        "glicko2": best_stats,
        "glicko2_params": asdict(best_g) if best_g else None,
    }


# --- Whole-History Rating ----------------------------------------------------

def evaluate_whr(
    matches: list[Match],
    params,
    test_start: str,
    block_days: int = 7,
    init_iters: int = 150,
    warm_iters: int = 8,
) -> list[Pred]:
    """Forward-chained evaluation of WHR, on the same protocol as Elo.

    WHR is a batch method, so it cannot simply be replayed match by match. To
    keep the comparison honest it is refitted in chronological blocks: fit on
    everything before a block, predict that block, then absorb it and refit
    (warm-started) before the next. No block is ever predicted by a model that
    has seen it, which is exactly the guarantee the Elo evaluation gives.
    """
    from .whr import WHR, _days

    train = [m for m in matches if m.date[:10] < test_start]
    test = [m for m in matches if m.date[:10] >= test_start]
    if not test:
        return []

    model = WHR(params)
    if train:
        model.add(train)
        model.fit(iterations=init_iters)

    seen: dict[int, int] = {}
    for m in train:
        for pid in m.gov + m.opp:
            seen[pid] = seen.get(pid, 0) + 1

    blocks: dict[int, list[Match]] = {}
    for m in test:
        blocks.setdefault(int(_days(m.date)) // block_days, []).append(m)

    preds: list[Pred] = []
    for key in sorted(blocks):
        block = blocks[key]
        for m in block:
            p = model.predict(m.gov, m.opp)
            preds.append(
                Pred(p, m.gov_score, m, min(seen.get(pid, 0) for pid in m.gov + m.opp))
            )
        for m in block:
            for pid in m.gov + m.opp:
                seen[pid] = seen.get(pid, 0) + 1
        model.add(block)
        model.fit(iterations=warm_iters)
    return preds


def engine_context(conn) -> dict:
    """The side inputs run_elo needs to behave as it does in production.

    Tuning against a stripped-down engine and shipping a fitted one is a way to
    get parameters that are optimal for a model nobody runs. Everything the
    published ratings are built with goes through here.
    """
    return {"schools": load_schools(conn), "leagues": load_leagues(conn),
            "speaks": load_speaks(conn)}
