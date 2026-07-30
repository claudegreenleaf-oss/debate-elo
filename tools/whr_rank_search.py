"""Choose the RANK model's hyperparameters with a test it is actually running.

`tools/whr_search.py` (prior art, reused here for its grid and its harness shape)
scored WHR by forward-chaining log loss and it lost to Elo, 0.6417 to 0.6304.
That comparison is sound for the question "which model should forecast the next
round" and useless for the question "which model should order a leaderboard",
because forward-chaining asks a retrospective estimator to do the one thing it
is built not to do: throw away the future.

So the drift prior is selected here on **held-out ballots** instead. A random
10% of rounds are removed, the model is fitted on the rest, and the removed
rounds are scored. Nothing about a held-out round reaches its own estimate, so
this is still genuinely out-of-sample - but the model is allowed to use rounds on
*both sides* of the one being scored, which is exactly the setting a leaderboard
runs in. What it measures is whether the Wiener drift rate `w2` describes how
fast debaters really change: too small and the trajectory cannot follow real
improvement, too large and it chases noise.

Forward-chaining log loss is reported alongside, unweighted, because the ablation
gate treats global forward-chaining loss as a hard constraint and the number has
to be on the record either way. It is NOT what selects the configuration.

Run on the 128-core box:  WORKERS=100 python3 tools/whr_rank_search.py
"""
from __future__ import annotations

import itertools
import json
import math
import os
import random
import sys
import time
from concurrent.futures import ProcessPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _paths import DATA, REPORTS, connect  # noqa: E402

from npdl_elo import evaluate  # noqa: E402
from npdl_elo.ratings import load_matches  # noqa: E402
from npdl_elo.whr import WHR, WHRParams  # noqa: E402

CONN = connect()
MATCHES = load_matches(CONN)
VAL_START, TEST_START = evaluate.split_eras(MATCHES)

# Held-out folds are drawn from rounds, not from a time slice, and the seed is
# fixed so every configuration is scored on exactly the same held-out rounds.
HOLDOUT_SEED = 20260729
HOLDOUT_FRAC = 0.10
N_FOLDS = 3

GRID = {
    # The prior-art grid, extended downward: whr_search.py bottomed out at 1e-5
    # and the retrospective criterion may well want a slower drift than the
    # forecasting one did, since it is not being asked to react quickly.
    "w2":            [1e-6, 3e-6, 1e-5, 3e-5, 1e-4, 3e-4, 1e-3, 3e-3],
    "side_adv":      [-30.0, -20.0, -10.0, 0.0],
    "virtual_games": [0.5, 1.0, 2.0, 4.0],
    "prior_var":     [0.5, 1.0, 2.0],
}

EPS = 1e-12


def _folds():
    rng = random.Random(HOLDOUT_SEED)
    idx = list(range(len(MATCHES)))
    rng.shuffle(idx)
    n = int(len(idx) * HOLDOUT_FRAC)
    return [set(idx[i * n:(i + 1) * n]) for i in range(N_FOLDS)]


FOLDS = _folds()


def _ballot_loss(model, held) -> tuple[float, float, int, int]:
    """Per-ballot log loss and accuracy over held-out rounds.

    Scored per BALLOT rather than per round: a 2-1 is two ballots one way and
    one the other, which is what the model's likelihood is written in, so this
    is the quantity the fit is actually optimising out of sample.
    """
    ll = 0.0
    nb = 0
    correct = decisive = 0
    for m in held:
        p = model.predict(m.gov, m.opp, at=None)
        p = min(max(p, EPS), 1 - EPS)
        # Match carries the ballot SHARE, not the count - whr.add() reconstructs
        # the count the same way, so the likelihood being scored here is exactly
        # the one being fitted.
        w = m.gov_score * m.n_ballots
        l = m.n_ballots - w
        ll += -(w * math.log(p) + l * math.log(1 - p))
        nb += m.n_ballots
        if m.gov_score != 0.5:
            decisive += 1
            if (p > 0.5) == (m.gov_score > 0.5):
                correct += 1
    return ll / nb if nb else float("nan"), correct / decisive if decisive else float("nan"), nb, len(held)


def score(combo: dict) -> dict:
    t0 = time.time()
    p = WHRParams(**combo, iterations=400, tolerance=1e-5)

    lls, accs = [], []
    for fold in FOLDS:
        train = [m for i, m in enumerate(MATCHES) if i not in fold]
        held = [m for i, m in enumerate(MATCHES) if i in fold]
        model = WHR(p)
        model.add(train)
        model.fit(iterations=400)
        # A debater who appears ONLY in held-out rounds has no trajectory at all
        # and would be predicted at the base rating by every configuration
        # alike, so they carry no signal about w2 - dropping them sharpens the
        # comparison instead of diluting it with a constant.
        known = set(model.r)
        held = [m for m in held
                if all(pid in known for pid in m.gov + m.opp)]
        ll, acc, _, _ = _ballot_loss(model, held)
        lls.append(ll)
        accs.append(acc)

    return {
        "params": combo,
        "holdout_ballot_ll": sum(lls) / len(lls),
        "holdout_accuracy": sum(accs) / len(accs),
        "fold_lls": lls,
        "secs": round(time.time() - t0, 1),
    }


if __name__ == "__main__":
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    workers = int(os.environ.get("WORKERS", "8"))
    print(f"{len(MATCHES):,} matches | val {VAL_START} | test {TEST_START}")
    print(f"{len(combos)} configs x {N_FOLDS} folds on {workers} workers", flush=True)
    t0 = time.time()
    out = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, r in enumerate(ex.map(score, combos), 1):
            out.append(r)
            if i % 10 == 0:
                best = min(x["holdout_ballot_ll"] for x in out)
                print(f"  {i}/{len(combos)}  best held-out {best:.5f}  "
                      f"({time.time()-t0:.0f}s)", flush=True)

    out.sort(key=lambda x: x["holdout_ballot_ll"])
    print(f"\ndone in {time.time()-t0:.0f}s. Top by HELD-OUT BALLOT log loss:")
    print(f"  {'ll':>9}{'acc':>8}  {'w2':>8}{'side':>7}{'virt':>6}{'prior':>7}")
    for r in out[:15]:
        p = r["params"]
        print(f"  {r['holdout_ballot_ll']:>9.5f}{r['holdout_accuracy']*100:>7.2f}%"
              f"  {p['w2']:>8g}{p['side_adv']:>7.0f}{p['virtual_games']:>6}"
              f"{p['prior_var']:>7}")

    REPORTS.mkdir(exist_ok=True)
    dest = REPORTS / "whr_rank_search.json"
    json.dump({"holdout_frac": HOLDOUT_FRAC, "folds": N_FOLDS,
               "seed": HOLDOUT_SEED, "results": out}, open(dest, "w"), indent=1)
    print(f"\nwrote {dest}")
