"""Experience-gated hybrid: blend the engine and the rating by how much
evidence exists about the least-established debater in the round.

The blend weights are fitted on the validation era and applied unchanged to the
untouched test era, so the gate is not tuned on what it is scored against.
"""
import json, os, sys, time
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from npdl_elo import db, evaluate, features
from npdl_elo.ratings import EloParams, Pred, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
VAL, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))

X, y, kept = features.build(CONN, M, P, SCHOOLS)
X = np.array(X, dtype=np.float32); y = np.array(y, dtype=np.float32)
dates = np.array([m.date[:10] for m in kept])
prior, _c = [], {}
for m in kept:
    prior.append(min(_c.get(p, 0) for p in m.gov + m.opp))
    for p in m.gov + m.opp: _c[p] = _c.get(p, 0) + 1
prior = np.array(prior)

_, ep = run_elo(M, P, predict_from=None, schools=SCHOOLS)
elo_of = {p.match.match_id: p.expected for p in ep}
elo_all = np.array([elo_of.get(m.match_id, 0.5) for m in kept])

def fit_engine(mask):
    clf = HistGradientBoostingClassifier(
        max_iter=400, learning_rate=0.06, max_depth=6, min_samples_leaf=40,
        l2_regularization=1.0, early_stopping=True, validation_fraction=0.15,
        random_state=0)
    w = np.abs(y[mask] - 0.5) * 2 + 1e-3
    clf.fit(X[mask], (y[mask] > 0.5).astype(int), sample_weight=w)
    return clf

BANDS = [(0, 2), (3, 9), (10, 24), (25, 49), (50, 10**9)]

def logloss(p, actual):
    p = np.clip(p, 1e-6, 1 - 1e-6)
    return float(np.mean(-(actual * np.log(p) + (1 - actual) * np.log(1 - p))))

# --- fit gate on validation ---
val = (dates >= VAL) & (dates < TEST)
clf_v = fit_engine(dates < VAL)
pv = clf_v.predict_proba(X[val])[:, 1]
weights = {}
print(f"  {'band':<12}{'n':>7}{'best w(engine)':>16}{'Elo':>9}{'engine':>9}{'gated':>9}")
for lo, hi in BANDS:
    sel = val & (prior >= lo) & (prior <= hi)
    if sel.sum() < 100:
        weights[(lo, hi)] = 0.5; continue
    a = y[sel]
    e = elo_all[sel]; g = clf_v.predict_proba(X[sel])[:, 1]
    best_w, best_ll = 0.5, 9.9
    for w_ in np.linspace(0, 1, 21):
        ll = logloss(w_ * g + (1 - w_) * e, a)
        if ll < best_ll: best_w, best_ll = float(w_), ll
    weights[(lo, hi)] = best_w
    print(f"  {f'{lo}-{hi}' if hi<10**9 else f'{lo}+':<12}{sel.sum():>7}{best_w:>16.2f}"
          f"{logloss(e,a):>9.4f}{logloss(g,a):>9.4f}{best_ll:>9.4f}")

# --- apply unchanged to the test era ---
te = dates >= TEST
clf_t = fit_engine(dates < TEST)
pt = clf_t.predict_proba(X[te])[:, 1]
et = elo_all[te]
gate = np.array([weights[next(b for b in BANDS if b[0] <= n <= b[1])] for n in prior[te]])
hybrid = gate * pt + (1 - gate) * et

tm = [m for m, k in zip(kept, te) if k]
def mk(p): return [Pred(float(np.clip(a,1e-6,1-1e-6)), float(m.gov_score), m, int(n))
                   for a, m, n in zip(p, tm, prior[te])]

print(f"\n  TEST ERA ({TEST} onward)")
print(f"  {'model':<26}{'log loss':>10}{'accuracy':>10}{'brier':>9}{'skill':>8}{'n':>7}")
print("  " + "-"*70)
for label, p in (("Elo rating alone", et), ("Prediction engine", pt),
                 ("Experience-gated hybrid", hybrid)):
    st = evaluate.metrics(mk(p), min_games=3)
    print(f"  {label:<26}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%"
          f"{st['brier']:>9.4f}{st['skill']*100:>7.2f}%{st['n']:>7}")
json.dump({f"{k[0]}-{k[1]}": v for k, v in weights.items()},
          open(f"{D}/hybrid_gate.json", "w"), indent=1)
print(f"\n  fitted gate: {weights}")
