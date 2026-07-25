"""Tune and ensemble the prediction engine. The GBM has been on defaults
until now, and adding a second rating estimator gives the ensemble something
genuinely different to disagree about."""
import itertools, json, os, sys, time
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from npdl_elo import db, evaluate, features
from npdl_elo.ratings import (EloParams, GlickoParams, Pred, glicko_rating,
                              load_matches, load_schools, run_elo, run_glicko)

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
VAL, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))

X, y, kept = features.build(CONN, M, P, SCHOOLS)
X = np.array(X, dtype=np.float32)

# NOTE: an earlier version added Glicko-2 ratings here as extra columns, taken
# from run_glicko() over the whole dataset. That returns each debater's *final*
# rating, so attaching it to a test-era row leaked that row's own outcome back
# into its features - the model scored 74.7%, above the measured noise ceiling,
# which is how the leak was caught. Any second rating used as a feature has to
# be snapshotted before each match, exactly as features.build does for Elo.
y = np.array(y, dtype=np.float32)
dates = np.array([m.date[:10] for m in kept])
prior, _c = [], {}
for m in kept:
    prior.append(min(_c.get(p, 0) for p in m.gov + m.opp))
    for p in m.gov + m.opp: _c[p] = _c.get(p, 0) + 1
prior = np.array(prior)
tr_all, va, te = dates < VAL, (dates >= VAL) & (dates < TEST), dates >= TEST
print(f"{X.shape[0]:,} x {X.shape[1]} features | train {tr_all.sum():,} "
      f"val {va.sum():,} test {te.sum():,}", flush=True)

GRID = {
    "learning_rate": [0.03, 0.06, 0.1],
    "max_depth": [4, 6, 8, None],
    "min_samples_leaf": [20, 40, 80, 150],
    "l2_regularization": [0.0, 1.0, 5.0],
    "max_iter": [300, 600],
}

def ll(p, a):
    p = np.clip(p, 1e-6, 1-1e-6)
    return float(np.mean(-(a*np.log(p) + (1-a)*np.log(1-p))))

def score(cfg):
    clf = HistGradientBoostingClassifier(early_stopping=True, validation_fraction=0.15,
                                         random_state=0, **cfg)
    w = np.abs(y[tr_all]-0.5)*2 + 1e-3
    clf.fit(X[tr_all], (y[tr_all] > 0.5).astype(int), sample_weight=w)
    return ll(clf.predict_proba(X[va])[:, 1], y[va]), cfg

if __name__ == "__main__":
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    t0 = time.time()
    out = []
    with ProcessPoolExecutor(max_workers=int(os.environ.get("WORKERS", "96"))) as ex:
        for s, c in ex.map(score, combos):
            out.append((s, c))
    out.sort(key=lambda x: x[0])
    print(f"searched {len(combos)} engine configs in {time.time()-t0:.0f}s")
    for s, c in out[:5]:
        print(f"  {s:.5f}  {c}")
    best = out[0][1]

    # Ensemble the top configurations over several seeds, refit on train+val.
    fit_mask = ~te
    members = []
    for s, c in out[:5]:
        for seed in (0, 1, 2):
            clf = HistGradientBoostingClassifier(early_stopping=True,
                                                 validation_fraction=0.15,
                                                 random_state=seed, **c)
            w = np.abs(y[fit_mask]-0.5)*2 + 1e-3
            clf.fit(X[fit_mask], (y[fit_mask] > 0.5).astype(int), sample_weight=w)
            members.append(clf.predict_proba(X[te])[:, 1])
    ens = np.mean(members, axis=0)

    single = HistGradientBoostingClassifier(early_stopping=True, validation_fraction=0.15,
                                            random_state=0, **best)
    single.fit(X[fit_mask], (y[fit_mask] > 0.5).astype(int),
               sample_weight=np.abs(y[fit_mask]-0.5)*2 + 1e-3)
    p_single = single.predict_proba(X[te])[:, 1]

    _, ep = run_elo(M, P, predict_from=TEST, schools=SCHOOLS)
    emap = {p.match.match_id: p.expected for p in ep}
    tm = [m for m, k in zip(kept, te) if k]
    p_elo = np.array([emap.get(m.match_id, 0.5) for m in tm])

    def mk(p): return [Pred(float(np.clip(a,1e-6,1-1e-6)), float(b), m, int(n))
                       for a, b, m, n in zip(p, y[te], tm, prior[te])]
    print(f"\n  {'model':<34}{'log loss':>10}{'accuracy':>10}{'brier':>9}")
    print("  " + "-"*63)
    for label, p in (("Elo alone", p_elo), ("engine, tuned", p_single),
                     ("engine ensemble (15 models)", ens),
                     ("ensemble + Elo blend", 0.85*ens + 0.15*p_elo)):
        st = evaluate.metrics(mk(p), min_games=3)
        print(f"  {label:<34}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%"
              f"{st['brier']:>9.4f}")
    json.dump(best, open(f"{D}/engine_params.json", "w"), indent=1)
