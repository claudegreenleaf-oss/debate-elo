"""Rung 1: online Elo against the batch RANK model, on a test both can run.

The published bakeoff scored WHR at 0.6417 and Elo at 0.6304 by forward chaining,
and concluded the batch model was worse. That comparison answers "which model
forecasts the next round", which is the PREDICT job, and the batch model is not
applying for it.

The RANK job is different: given the whole record, who was best, and in what
order. The fair test of that is to hide rounds at random, fit on the rest, and ask
each model what it believed about the participants **on the date of the hidden
round**. Both models can answer that question:

* the batch model interpolates - its estimate at that date uses rounds either
  side, which is the whole point of it;
* the online engine holds a rating flat between rounds, so its answer is the
  rating it carried in, which is exactly what the site shows.

Neither sees the hidden round. Random holdout rather than a time slice is the
right protocol for a retrospective estimator: it is not claiming to forecast, so
scoring it only on the future penalises it for a capability it never advertised.
The forward-chaining number stays on the record separately, as the hard
constraint, because that is the PREDICT surface.

Scored on the frozen elite weighting, both shapes, plus the two ranking-quality
metrics. Rank reliability is measured by fitting two DISJOINT halves of the record
and asking how much they agree about the elite - a variant whose elite order is
not reproducible across halves has not identified anything, whatever its loss.

Run: WORKERS=24 python3 tools/rank_bakeoff.py
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect, params  # noqa: E402

from npdl_elo import elite, evaluate, rankmodel  # noqa: E402
from npdl_elo.ratings import Pred, load_matches, run_elo  # noqa: E402
from npdl_elo.whr import WHRParams  # noqa: E402

HOLDOUT_SEED = 20260729      # same folds as the hyperparameter search
HOLDOUT_FRAC = 0.10
N_FOLDS = 3
MIN_GAMES = 3
EPS = 1e-12

# Filled from reports/whr_rank_search2.json when it exists, so the model scored
# here is the one the held-out criterion actually chose.
DEFAULT_WHR = dict(w2=3e-4, side_adv=0.0, virtual_games=0.5, prior_var=2.0)


def chosen_whr() -> dict:
    for name in ("whr_rank_search2.json", "whr_rank_search.json"):
        path = REPORTS / name
        if not path.exists():
            continue
        res = json.load(open(path))["results"]
        ok = [r for r in res if r.get("converged") and not r.get("diverged_players")]
        if ok:
            ok.sort(key=lambda r: r["holdout_ballot_ll"])
            print(f"  WHR params from {name}: {ok[0]['params']} "
                  f"(held-out {ok[0]['holdout_ballot_ll']:.5f})")
            return ok[0]["params"]
    print(f"  WHR params: falling back to {DEFAULT_WHR}")
    return dict(DEFAULT_WHR)


def folds(n: int):
    rng = random.Random(HOLDOUT_SEED)
    idx = list(range(n))
    rng.shuffle(idx)
    k = int(n * HOLDOUT_FRAC)
    return [set(idx[i * k:(i + 1) * k]) for i in range(N_FOLDS)]


def _mk_preds(rows):
    """rows: (p, actual, match, min_games) -> list[Pred]."""
    return [Pred(min(max(p, EPS), 1 - EPS), a, m, n) for p, a, m, n in rows]


def run_fold(matches, held_idx, p_elo, whr_kw, ctx, ew):
    train = [m for i, m in enumerate(matches) if i not in held_idx]
    held = [m for i, m in enumerate(matches) if i in held_idx]

    rm = rankmodel.fit(train, WHRParams(**whr_kw, iterations=400, tolerance=1e-5))
    traj = rankmodel.elo_trajectory(train, p_elo, ctx)

    # Prior-round counts over the TRAINING stream, so min_games means the same
    # thing for both models and matches what each actually had to go on.
    prior: dict[int, int] = {}
    seen_count = {}
    for m in train:
        for pid in m.gov + m.opp:
            seen_count[pid] = seen_count.get(pid, 0) + 1

    elo_rows, whr_rows = [], []
    skipped = 0
    for m in held:
        everyone = m.gov + m.opp
        eg = [rankmodel.elo_at(traj, pid, m.date) for pid in m.gov]
        eo = [rankmodel.elo_at(traj, pid, m.date) for pid in m.opp]
        day = None
        w = rm.predict_at(m.gov, m.opp, _day(m.date))
        if any(v is None for v in eg + eo) or w is None:
            skipped += 1
            continue
        n_min = min(seen_count.get(pid, 0) for pid in everyone)
        e = rankmodel.team_expected(eg, eo, p_elo.side_adv)
        elo_rows.append((e, m.gov_score, m, n_min))
        whr_rows.append((w, m.gov_score, m, n_min))

    return _mk_preds(elo_rows), _mk_preds(whr_rows), skipped, len(held)


def _day(date: str) -> float:
    from npdl_elo.whr import _days
    return _days(date)


def score_block(label, preds, ew):
    st = evaluate.metrics(preds, min_games=MIN_GAMES)
    mx = elite.elite_loss(preds, ew, min_games=MIN_GAMES, shape=elite.SHAPE_MAX)
    bo = elite.elite_loss(preds, ew, min_games=MIN_GAMES, shape=elite.SHAPE_BOTH)
    cc = elite.elite_concordance(preds, ew)
    return {
        "label": label, "n": st["n"], "log_loss": st["log_loss"],
        "accuracy": st["accuracy"],
        "elite_max": mx["elite_log_loss"], "elite_both": bo["elite_log_loss"],
        "elite_max_acc": mx["elite_accuracy"], "elite_both_acc": bo["elite_accuracy"],
        "ee_n": cc.get("n"), "ee_acc": cc.get("accuracy"), "ee_auc": cc.get("auc"),
    }


def reliability(matches, p_elo, whr_kw, ctx, ew) -> dict:
    """Split the record in two disjoint halves; how much do they agree at the top?"""
    rng = random.Random(HOLDOUT_SEED + 1)
    idx = list(range(len(matches)))
    rng.shuffle(idx)
    half = len(idx) // 2
    parts = [set(idx[:half]), set(idx[half:])]

    elo_maps, whr_peak_maps, whr_cur_maps = [], [], []
    for part in parts:
        sub = [m for i, m in enumerate(matches) if i in part]
        st, _ = run_elo(sub, p_elo, **ctx)
        elo_maps.append({pid: st.display(pid) for pid in st.rating})
        rm = rankmodel.fit(sub, WHRParams(**whr_kw, iterations=400, tolerance=1e-5))
        whr_peak_maps.append(rm.peak_map())
        whr_cur_maps.append(rm.current_map())

    return {
        "elo_shown": elite.rank_reliability(elo_maps[0], elo_maps[1], ew),
        "whr_peak": elite.rank_reliability(whr_peak_maps[0], whr_peak_maps[1], ew),
        "whr_current": elite.rank_reliability(whr_cur_maps[0], whr_cur_maps[1], ew),
    }


def main() -> None:
    conn = connect()
    matches = load_matches(conn)
    ctx = evaluate.engine_context(conn)
    p_elo = params()
    ew = elite.load(DATA / "elite_weights.json")
    print(f"{len(matches):,} rated matches, {N_FOLDS} folds of "
          f"{HOLDOUT_FRAC:.0%} held out at random")
    whr_kw = chosen_whr()

    all_elo, all_whr = [], []
    t0 = time.time()
    for f, held_idx in enumerate(folds(len(matches)), 1):
        e, w, skipped, n_held = run_fold(matches, held_idx, p_elo, whr_kw, ctx, ew)
        all_elo += e
        all_whr += w
        print(f"  fold {f}: {len(e):,} of {n_held:,} held-out rounds scored "
              f"({skipped:,} skipped - a debater unknown to one of the models) "
              f"[{time.time()-t0:.0f}s]", flush=True)

    rows = [score_block("online Elo (as of the date)", all_elo, ew),
            score_block("batch RANK (interpolated)", all_whr, ew)]

    print(f"\nHELD-OUT ROUNDS, each model asked what it believed on the day")
    print(f"  {'model':<28}{'log loss':>10}{'acc':>8}{'elite MAX':>11}"
          f"{'elite BOTH':>12}{'e-v-e AUC':>11}")
    print("  " + "-" * 80)
    for r in rows:
        print(f"  {r['label']:<28}{r['log_loss']:>10.5f}{r['accuracy']*100:>7.2f}%"
              f"{r['elite_max']:>11.5f}{r['elite_both']:>12.5f}"
              f"{r['ee_auc']:>11.4f}")

    for shape in (elite.SHAPE_MAX, elite.SHAPE_BOTH):
        cmp = elite.compare(all_elo, all_whr, ew, min_games=MIN_GAMES, shape=shape)
        print(f"\n  paired {shape.upper()}-weighted delta (batch minus Elo): "
              f"{cmp['delta']:+.5f} +/- {cmp['se']:.5f}  (z {cmp['z']:+.2f})")
        print(f"    negative means the batch model is BETTER; "
              f"effective n {cmp['effective_n']:,.0f}")

    print(f"\nRANK RELIABILITY - two disjoint halves of the record, "
          f"agreement about the frozen elite")
    rel = reliability(matches, p_elo, whr_kw, ctx, ew)
    print(f"  {'ranking':<28}{'n':>6}{'spearman':>10}{'top25 overlap':>15}"
          f"{'top100 overlap':>16}")
    print("  " + "-" * 75)
    for key, label in (("elo_shown", "Elo, as published"),
                       ("whr_current", "batch, current"),
                       ("whr_peak", "batch, peak posterior")):
        r = rel[key]
        print(f"  {label:<28}{r['n']:>6}{r['spearman']:>10.4f}"
              f"{r['top25_overlap']*100:>14.0f}%{r['top100_overlap']*100:>15.0f}%")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "rank_bakeoff.json"
    json.dump({"whr_params": whr_kw, "folds": N_FOLDS, "holdout": HOLDOUT_FRAC,
               "held_out_scores": rows, "reliability": rel}, open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")


if __name__ == "__main__":
    main()
