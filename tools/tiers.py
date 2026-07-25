"""What the engine is worth in each deployment setting."""
import json, os, sys
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from npdl_elo import db, evaluate, features
from npdl_elo.ratings import EloParams, Pred, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
_, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))
cfg = json.load(open(f"{D}/engine_params.json")) if os.path.exists(f"{D}/engine_params.json") \
      else {"learning_rate": 0.06, "max_depth": 6, "min_samples_leaf": 40,
            "l2_regularization": 1.0, "max_iter": 400}

X, y, kept = features.build(CONN, M, P, SCHOOLS)
X = np.array(X, dtype=np.float32); y = np.array(y, dtype=np.float32)
dates = np.array([m.date[:10] for m in kept])
prior, _c = [], {}
for m in kept:
    prior.append(min(_c.get(p, 0) for p in m.gov + m.opp))
    for p in m.gov + m.opp: _c[p] = _c.get(p, 0) + 1
prior = np.array(prior)
tr, te = dates < TEST, dates >= TEST
tm = [m for m, k in zip(kept, te) if k]
_, ep = run_elo(M, P, predict_from=TEST, schools=SCHOOLS)
emap = {p.match.match_id: p.expected for p in ep}
p_elo = np.array([emap.get(m.match_id, 0.5) for m in tm])

def mk(p): return [Pred(float(np.clip(a,1e-6,1-1e-6)), float(b), m, int(n))
                   for a, b, m, n in zip(p, y[te], tm, prior[te])]

print(f"  {'setting':<44}{'log loss':>10}{'accuracy':>10}{'features':>10}")
print("  " + "-"*74)
st = evaluate.metrics(mk(p_elo), min_games=3)
print(f"  {'Elo rating alone':<44}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%{1:>10}")
for mode, desc in (("full", "full — retrospective, everything known"),
                   ("live", "live — pairing is up, speaks withheld"),
                   ("minimal", "minimal — nothing from this tournament")):
    cols = features.columns(mode)
    preds = []
    for seed in (0, 1, 2):
        clf = HistGradientBoostingClassifier(early_stopping=True, validation_fraction=0.15,
                                             random_state=seed, **cfg)
        clf.fit(X[tr][:, cols], (y[tr] > 0.5).astype(int),
                sample_weight=np.abs(y[tr]-0.5)*2 + 1e-3)
        preds.append(clf.predict_proba(X[te][:, cols])[:, 1])
    p = np.mean(preds, axis=0)
    st = evaluate.metrics(mk(p), min_games=3)
    print(f"  {desc:<44}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%{len(cols):>10}")
