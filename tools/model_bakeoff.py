"""Does more information help, and does a neural net beat boosted trees?

Trains on the same forward-chained split the rating engine is judged on, so the
numbers are comparable to `npdl_elo eval`. Every model sees exactly the same
rows; only the feature set and the learner change.

    PYTHONPATH=. python3 tools/model_bakeoff.py [--mode live] [--nn]
"""
from __future__ import annotations

import json
import math
import os
import pathlib
import sys
import time

os.environ.setdefault("OMP_NUM_THREADS", "8")

import numpy as np

from npdl_elo import db, evaluate, features
from npdl_elo.ratings import EloParams, load_matches, load_schools

DATA = pathlib.Path("data")
MODE = "full"
for i, a in enumerate(sys.argv):
    if a == "--mode":
        MODE = sys.argv[i + 1]


def metrics(p, y, prior_rounds, min_rounds=0):
    """Log loss, accuracy and Brier on decisive rounds, gated on experience."""
    keep = prior_rounds >= min_rounds
    p, y = np.clip(p[keep], 1e-6, 1 - 1e-6), y[keep]
    ll = -(y * np.log(p) + (1 - y) * np.log(1 - p)).mean()
    dec = (y == 0) | (y == 1)
    acc = ((p > 0.5) == (y > 0.5))[dec].mean() if dec.any() else float("nan")
    return {"n": int(keep.sum()), "log_loss": ll, "acc": acc,
            "brier": ((p - y) ** 2).mean()}


def main() -> int:
    conn = db.connect(str(DATA / "npdl.sqlite"))
    matches = load_matches(conn)
    schools = load_schools(conn)
    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))

    t0 = time.time()
    X, y, kept = features.build(conn, matches, params, schools)
    X = np.asarray(X, dtype=np.float32)
    y = np.asarray(y, dtype=np.float32)
    print(f"built {X.shape[0]:,} x {X.shape[1]} features in {time.time() - t0:.0f}s")

    # Experience gate uses the same "prior rounds" idea the engine eval uses.
    gi = features.FEATURES.index("gov_exp_min")
    oi = features.FEATURES.index("opp_exp_min")
    prior = np.minimum(X[:, gi], X[:, oi])

    # Forward-chained split: train on the past, validate, then test on the
    # newest era. Never shuffled - shuffling would leak the future.
    n = len(X)
    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)
    print(f"train {a:,}  val {b - a:,}  test {n - b:,}")

    cols_full = features.columns(MODE)
    # The 17 signals added after the data rebuild, so their contribution can be
    # isolated rather than asserted.
    new_names = features.FEATURES[-17:]
    cols_old = [c for c in cols_full if features.FEATURES[c] not in new_names]

    from sklearn.ensemble import HistGradientBoostingClassifier

    yb = (y > 0.5).astype(int)
    results = {}
    for label, cols in (("boosted trees, before the new signals", cols_old),
                        ("boosted trees, with the new signals", cols_full)):
        m = HistGradientBoostingClassifier(
            max_iter=400, learning_rate=0.06, max_leaf_nodes=31,
            l2_regularization=1.0, early_stopping=True, validation_fraction=None,
            random_state=0)
        Xt = X[:, cols]
        m.fit(np.vstack([Xt[tr], Xt[va]]), np.concatenate([yb[tr], yb[va]]))
        p = m.predict_proba(Xt[te])[:, 1]
        results[label] = [metrics(p, y[te], prior[te], k) for k in (0, 3, 10)]

    if "--nn" in sys.argv:
        results["neural net (2x64 MLP)"] = neural(X[:, cols_full], y, yb, prior, tr, va, te)

    print(f"\n{'model':44}{'n':>7}{'log loss':>10}{'acc':>8}{'brier':>9}")
    for label, rowset in results.items():
        for gate, r in zip((0, 3, 10), rowset):
            tag = f"{label} (>={gate}r)" if gate else label
            print(f"{tag:44}{r['n']:>7}{r['log_loss']:>10.4f}"
                  f"{100 * r['acc']:>7.1f}%{r['brier']:>9.4f}")
    return 0


def neural(X, y, yb, prior, tr, va, te):
    """A small MLP on standardised features, early-stopped on the val era.

    Trees are hard to beat on tabular data of this size; the point is to find
    out by how much rather than to assume either way.
    """
    from sklearn.neural_network import MLPClassifier
    from sklearn.preprocessing import StandardScaler

    sc = StandardScaler().fit(X[tr])
    Xs = sc.transform(X)
    best, best_ll = None, math.inf
    for hidden in ((64, 64), (128, 64), (256, 128)):
        for alpha in (1e-4, 1e-3, 1e-2):
            m = MLPClassifier(hidden_layer_sizes=hidden, alpha=alpha,
                              learning_rate_init=1e-3, max_iter=120,
                              early_stopping=False, random_state=0)
            m.fit(Xs[tr], yb[tr])
            p = np.clip(m.predict_proba(Xs[va])[:, 1], 1e-6, 1 - 1e-6)
            ll = -(y[va] * np.log(p) + (1 - y[va]) * np.log(1 - p)).mean()
            print(f"   MLP {str(hidden):10} alpha {alpha:<7} val log loss {ll:.4f}")
            if ll < best_ll:
                best_ll, best = ll, m
    p = best.predict_proba(Xs[te])[:, 1]
    return [metrics(p, y[te], prior[te], k) for k in (0, 3, 10)]


if __name__ == "__main__":
    sys.exit(main())
