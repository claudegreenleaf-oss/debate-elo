"""Do boosted trees and a neural net together beat either alone?

The first MLP tried here reached a validation log loss of 2.86, which is not a
model losing to trees - it is a model diverging. Confident wrong answers. So it
gets a fair run first (early stopping on a real holdout, a proper learning-rate
sweep) and only then is it blended, because averaging a broken model into a good
one measures nothing.

Three ways of combining are tried, all fitted on the validation era and scored
on the test era, so the blend never sees what it is judged on:

    average      fixed 50/50
    weighted     the single weight that minimises validation log loss
    stacked      logistic regression on both models' logits

    PYTHONPATH=. python3 tools/ensemble.py
"""
from __future__ import annotations

import json
import os
import pathlib
import sys

os.environ.setdefault("OMP_NUM_THREADS", "32")

import numpy as np

from npdl_elo import db, features
from npdl_elo.ratings import EloParams, load_matches, load_schools

DATA = pathlib.Path("data")
EPS = 1e-6


def scores(p, y, prior, gate=0):
    keep = prior >= gate
    p, yy = np.clip(p[keep], EPS, 1 - EPS), y[keep]
    ll = -(yy * np.log(p) + (1 - yy) * np.log(1 - p)).mean()
    dec = (yy == 0) | (yy == 1)
    acc = ((p > 0.5) == (yy > 0.5))[dec].mean() if dec.any() else float("nan")
    return ll, acc, int(keep.sum())


def main() -> int:
    conn = db.connect(str(DATA / "npdl.sqlite"))
    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    X, y, _ = features.build(conn, load_matches(conn), params, load_schools(conn))
    X = np.asarray(X, dtype=np.float32)
    y = np.asarray(y, dtype=np.float32)
    yb = (y > 0.5).astype(int)

    gi = features.FEATURES.index("gov_exp_min")
    oi = features.FEATURES.index("opp_exp_min")
    prior = np.minimum(X[:, gi], X[:, oi])

    n = len(X)
    a, b = int(n * 0.70), int(n * 0.85)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)
    cols = features.columns("full")
    Xc = X[:, cols]
    print(f"{n:,} rows, {Xc.shape[1]} features | train {a:,} val {b-a:,} test {n-b:,}")

    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.linear_model import LogisticRegression
    from sklearn.neural_network import MLPClassifier
    from sklearn.preprocessing import StandardScaler

    # --- trees, fitted on train only so the blend has a clean validation era ---
    gbm = HistGradientBoostingClassifier(
        max_iter=400, learning_rate=0.06, max_leaf_nodes=31,
        l2_regularization=1.0, early_stopping=True, random_state=0)
    gbm.fit(Xc[tr], yb[tr])
    g_va, g_te = gbm.predict_proba(Xc[va])[:, 1], gbm.predict_proba(Xc[te])[:, 1]
    print(f"trees      val {scores(g_va, y[va], prior[va])[0]:.4f}")

    # --- the net, given a fair chance this time ---
    sc = StandardScaler().fit(Xc[tr])
    Xs = sc.transform(Xc)
    best, best_ll = None, float("inf")
    for hidden in ((64,), (64, 64), (128, 64)):
        for lr in (3e-4, 1e-3):
            for alpha in (1e-3, 1e-2, 1e-1):
                m = MLPClassifier(hidden_layer_sizes=hidden, alpha=alpha,
                                  learning_rate_init=lr, max_iter=400, batch_size=256,
                                  early_stopping=True, n_iter_no_change=12,
                                  validation_fraction=0.15, random_state=0)
                m.fit(Xs[tr], yb[tr])
                ll = scores(m.predict_proba(Xs[va])[:, 1], y[va], prior[va])[0]
                print(f"  MLP {str(hidden):10} lr {lr:<7} alpha {alpha:<6} "
                      f"val {ll:.4f}  ({m.n_iter_} epochs)")
                if ll < best_ll:
                    best_ll, best = ll, m
    n_va, n_te = best.predict_proba(Xs[va])[:, 1], best.predict_proba(Xs[te])[:, 1]
    print(f"net        val {best_ll:.4f}")

    logit = lambda p: np.log(np.clip(p, EPS, 1 - EPS) / (1 - np.clip(p, EPS, 1 - EPS)))

    # weight chosen on validation only
    ws = np.linspace(0, 1, 101)
    lls = [scores(1 / (1 + np.exp(-((1 - w) * logit(g_va) + w * logit(n_va)))),
                  y[va], prior[va])[0] for w in ws]
    w = ws[int(np.argmin(lls))]
    print(f"best net weight on validation: {w:.2f}")

    stack = LogisticRegression(max_iter=1000)
    stack.fit(np.c_[logit(g_va), logit(n_va)], yb[va])

    cands = {
        "trees alone": g_te,
        "net alone": n_te,
        "average (50/50)": 1 / (1 + np.exp(-(0.5 * logit(g_te) + 0.5 * logit(n_te)))),
        f"weighted (net {w:.2f})": 1 / (1 + np.exp(-((1 - w) * logit(g_te) + w * logit(n_te)))),
        "stacked (logistic)": stack.predict_proba(np.c_[logit(g_te), logit(n_te)])[:, 1],
    }
    print(f"\n{'test era':28}{'n':>7}{'log loss':>10}{'acc':>9}   {'>=3 rounds':>18}")
    for name, p in cands.items():
        ll, acc, k = scores(p, y[te], prior[te])
        ll3, acc3, k3 = scores(p, y[te], prior[te], 3)
        print(f"{name:28}{k:>7}{ll:>10.4f}{100*acc:>8.1f}%   {ll3:>8.4f}{100*acc3:>7.1f}%")
    print(f"\ncorrelation of the two models' logits on test: "
          f"{np.corrcoef(logit(g_te), logit(n_te))[0, 1]:.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
