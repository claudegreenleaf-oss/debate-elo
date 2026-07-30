"""Second WHR pass: extend the two axes that pinned at a grid edge, and check
that the fit actually converged before believing its score.

The first pass (tools/whr_rank_search.py) found w2 = 3e-4 as an interior
optimum, which is trustworthy, but ``virtual_games`` wanted the smallest value
offered (0.5) and ``prior_var`` the largest (2.0). Both are shrinkage terms, so
the held-out criterion is asking for less regularisation - reasonable for a
retrospective fit over a dense record, and also the direction in which the model
stops being well posed. With no virtual games and a flat initial prior, an
undefeated debater's strength has nothing finite pulling on it: the Newton step
is clamped at ``max_step`` per iteration, so the fit does not diverge loudly, it
just walks upward for as many iterations as it is given and the "converged"
rating becomes a function of the iteration count.

So this pass records, per configuration:

* whether ``fit()`` hit the tolerance or ran out of iterations
* how many trajectories left a plausible band (|r| > 6 in log-strength, i.e.
  about 1000 rating points from the mean)
* the score at two iteration budgets, which is the direct test for the failure
  above - a well-posed fit gives the same answer at 400 and 1200 iterations, and
  a divergent one does not

A configuration that scores well but fails the stability check is not a winner,
it is a bug, and the ranking model is the one place in this project where a
silently unconverged fit would look exactly like a discovery about who was best.

Run: WORKERS=100 python3 tools/whr_rank_search2.py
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
from _paths import REPORTS, connect  # noqa: E402

from npdl_elo import evaluate  # noqa: E402
from npdl_elo.ratings import load_matches  # noqa: E402
from npdl_elo.whr import WHR, WHRParams  # noqa: E402

CONN = connect()
MATCHES = load_matches(CONN)

HOLDOUT_SEED = 20260729       # identical to pass 1, so the folds are the same
HOLDOUT_FRAC = 0.10
N_FOLDS = 3
DIVERGENCE_BOUND = 6.0        # log-strength units; ~1040 rating points

GRID = {
    "w2":            [1e-4, 2e-4, 3e-4, 5e-4, 8e-4],
    "side_adv":      [-10.0, -5.0, 0.0, 5.0],
    "virtual_games": [0.0, 0.0625, 0.125, 0.25, 0.5, 1.0],
    "prior_var":     [2.0, 4.0, 8.0, 16.0],
}

EPS = 1e-12


def _folds():
    rng = random.Random(HOLDOUT_SEED)
    idx = list(range(len(MATCHES)))
    rng.shuffle(idx)
    n = int(len(idx) * HOLDOUT_FRAC)
    return [set(idx[i * n:(i + 1) * n]) for i in range(N_FOLDS)]


FOLDS = _folds()


def _ballot_loss(model, held):
    ll = 0.0
    nb = 0
    correct = decisive = 0
    for m in held:
        p = min(max(model.predict(m.gov, m.opp), EPS), 1 - EPS)
        w = m.gov_score * m.n_ballots
        l = m.n_ballots - w
        ll += -(w * math.log(p) + l * math.log(1 - p))
        nb += m.n_ballots
        if m.gov_score != 0.5:
            decisive += 1
            if (p > 0.5) == (m.gov_score > 0.5):
                correct += 1
    return (ll / nb if nb else float("nan"),
            correct / decisive if decisive else float("nan"))


def _diverged(model) -> int:
    return sum(1 for traj in model.r.values()
               if any(abs(x) > DIVERGENCE_BOUND for x in traj))


def score(combo: dict) -> dict:
    """Score one configuration, abandoning it as soon as it proves ill posed.

    The first run of this search spent essentially all of its time on the corner
    of the grid it was always going to reject. With no virtual games and a flat
    initial prior the fit does not converge, so it burned the full 400 iterations
    and then another 800 purely to confirm an instability the iteration count had
    already demonstrated - 20 configurations in 899 seconds, against 384 in 142
    for the well-posed grid.

    So a fold that fails to reach tolerance ends the configuration immediately:
    the extended budget exists only to DETECT a fit whose answer depends on how
    long it ran, and a fit that never hit tolerance has already answered that.
    """
    t0 = time.time()
    lls, accs, iters, divs, lls_long = [], [], [], [], []
    for fold in FOLDS:
        train = [m for i, m in enumerate(MATCHES) if i not in fold]
        held = [m for i, m in enumerate(MATCHES) if i in fold]

        p = WHRParams(**combo, iterations=400, tolerance=1e-5)
        model = WHR(p)
        model.add(train)
        used = model.fit(iterations=400)
        known = set(model.r)
        held = [m for m in held if all(pid in known for pid in m.gov + m.opp)]
        ll, acc = _ballot_loss(model, held)
        lls.append(ll)
        accs.append(acc)
        iters.append(used)
        divs.append(_diverged(model))

        if used >= 400:
            return {
                "params": combo,
                "holdout_ballot_ll": ll,
                "holdout_accuracy": acc,
                "ll_at_1200_iters": None, "ll_drift": None,
                "iters_used": iters, "converged": False,
                "diverged_players": divs[-1],
                "abandoned": True,
                "secs": round(time.time() - t0, 1),
            }

        # Converged fits get the extended budget: if the answer still moves, the
        # tolerance was reached at a point the optimiser was only passing through.
        model.fit(iterations=800)
        lls_long.append(_ballot_loss(model, held)[0])

    mean_ll = sum(lls) / len(lls)
    mean_long = sum(lls_long) / len(lls_long)
    return {
        "params": combo,
        "holdout_ballot_ll": mean_ll,
        "holdout_accuracy": sum(accs) / len(accs),
        "ll_at_1200_iters": mean_long,
        "ll_drift": mean_long - mean_ll,
        "iters_used": iters,
        "converged": True,
        "diverged_players": max(divs),
        "abandoned": False,
        "secs": round(time.time() - t0, 1),
    }


if __name__ == "__main__":
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    workers = int(os.environ.get("WORKERS", "8"))
    print(f"{len(combos)} configs x {N_FOLDS} folds x 2 budgets on {workers} workers",
          flush=True)
    t0 = time.time()
    out = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, r in enumerate(ex.map(score, combos), 1):
            out.append(r)
            if i % 20 == 0:
                ok = [x for x in out if x["converged"] and not x["diverged_players"]]
                best = min((x["holdout_ballot_ll"] for x in ok), default=float("nan"))
                print(f"  {i}/{len(combos)}  best stable {best:.5f}  "
                      f"({time.time()-t0:.0f}s)", flush=True)

    out.sort(key=lambda x: x["holdout_ballot_ll"])
    print(f"\ndone in {time.time()-t0:.0f}s")
    print(f"  {'ll':>9}{'@1200':>9}{'drift':>9}{'acc':>8}{'conv':>6}{'div':>6}"
          f"  {'w2':>7}{'side':>6}{'virt':>7}{'prior':>6}")
    for r in out[:25]:
        p = r["params"]
        print(f"  {r['holdout_ballot_ll']:>9.5f}{r['ll_at_1200_iters']:>9.5f}"
              f"{r['ll_drift']:>+9.5f}{r['holdout_accuracy']*100:>7.2f}%"
              f"{'y' if r['converged'] else 'NO':>6}{r['diverged_players']:>6}"
              f"  {p['w2']:>7g}{p['side_adv']:>6.0f}{p['virtual_games']:>7g}"
              f"{p['prior_var']:>6g}")

    stable = [x for x in out if x["converged"] and not x["diverged_players"]]
    print(f"\n{len(stable)} of {len(out)} configs converged with no divergent trajectory")
    if stable:
        b = stable[0]
        print(f"best stable: {b['params']}  ll {b['holdout_ballot_ll']:.5f} "
              f"(drift {b['ll_drift']:+.5f})")

    dest = REPORTS / "whr_rank_search2.json"
    json.dump({"grid": GRID, "seed": HOLDOUT_SEED, "results": out}, open(dest, "w"),
              indent=1)
    print(f"wrote {dest}")
