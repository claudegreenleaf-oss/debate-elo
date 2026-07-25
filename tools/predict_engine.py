"""Train the prediction engine and compare it against the Elo rating alone."""
import json, math, os, sys, time
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance
from npdl_elo import db, evaluate, features
from npdl_elo.ratings import EloParams, Pred, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
VAL, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))

print(f"{len(M):,} matches | val {VAL} | test {TEST}")
t0 = time.time()
X, y, kept = features.build(CONN, M, P, SCHOOLS)
X = np.array(X, dtype=np.float32); y = np.array(y, dtype=np.float32)
print(f"built {X.shape[0]:,} x {X.shape[1]} feature matrix in {time.time()-t0:.0f}s")

dates = np.array([m.date[:10] for m in kept])
prior = []
_c = {}
for m in kept:
    prior.append(min(_c.get(p, 0) for p in m.gov + m.opp))
    for p in m.gov + m.opp: _c[p] = _c.get(p, 0) + 1
prior = np.array(prior)

tr = dates < TEST
te = ~tr
# Decisive rounds only for fitting a classifier; split panels enter as weights.
ytr_bin = (y[tr] > 0.5).astype(int)
w = np.abs(y[tr] - 0.5) * 2 + 1e-3      # a 3-0 informs more than a 2-1

print(f"train {tr.sum():,}  test {te.sum():,}")
clf = HistGradientBoostingClassifier(
    max_iter=400, learning_rate=0.06, max_depth=6, min_samples_leaf=40,
    l2_regularization=1.0, early_stopping=True, validation_fraction=0.15,
    random_state=0)
t0 = time.time(); clf.fit(X[tr], ytr_bin, sample_weight=w)
print(f"trained in {time.time()-t0:.0f}s ({clf.n_iter_} trees)")

p_gbm = clf.predict_proba(X[te])[:, 1]
_, elo_preds = run_elo(M, P, predict_from=TEST, schools=SCHOOLS)
elo_by_id = {p.match.match_id: p.expected for p in elo_preds}

test_matches = [m for m, keep in zip(kept, te) if keep]
def mk(prob_list):
    return [Pred(float(min(max(pr, 1e-6), 1-1e-6)), float(m.gov_score), m, int(pi))
            for pr, m, pi in zip(prob_list, test_matches, prior[te])]

rows = {}
rows["Elo rating alone"] = mk([elo_by_id.get(m.match_id, 0.5) for m in test_matches])
rows["Prediction engine"] = mk(p_gbm)
blend = 0.5 * p_gbm + 0.5 * np.array([elo_by_id.get(m.match_id, 0.5) for m in test_matches])
rows["Blend (50/50)"] = mk(blend)

print(f"\n  {'model':<22}{'log loss':>10}{'accuracy':>10}{'brier':>9}{'skill':>8}{'n':>7}")
print("  " + "-"*66)
for label, pr in rows.items():
    st = evaluate.metrics(pr, min_games=3)
    print(f"  {label:<22}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%"
          f"{st['brier']:>9.4f}{st['skill']*100:>7.2f}%{st['n']:>7}")

print("\n  By experience of the least-seen debater (prediction engine vs Elo):")
print(f"  {'prior rounds':<14}{'n':>7}{'Elo':>9}{'engine':>9}{'gain':>9}")
for lo, hi in [(0,2),(3,9),(10,24),(25,49),(50,10**9)]:
    sel = [(a,b) for a,b in zip(rows["Elo rating alone"], rows["Prediction engine"])
           if lo <= a.min_games <= hi]
    if len(sel) < 50: continue
    e = evaluate.metrics([a for a,_ in sel]); g = evaluate.metrics([b for _,b in sel])
    lbl = f"{lo}-{hi}" if hi < 10**9 else f"{lo}+"
    print(f"  {lbl:<14}{e['n']:>7}{e['log_loss']:>9.4f}{g['log_loss']:>9.4f}"
          f"{e['log_loss']-g['log_loss']:>+9.4f}")

print("\n  Which features actually matter (permutation importance, test era):")
r = permutation_importance(clf, X[te], (y[te] > 0.5).astype(int), n_repeats=5,
                           random_state=0, scoring="neg_log_loss", n_jobs=-1)
order = np.argsort(r.importances_mean)[::-1][:15]
for i in order:
    print(f"    {features.FEATURES[i]:<22}{r.importances_mean[i]:+.5f}")
