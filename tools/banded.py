"""Does one model per experience band beat one model for everyone?

Two claims are being tested:

1. The Elo ablations averaged over everybody may hide mechanisms that matter a
   lot for experienced debaters and not at all for newcomers - a real effect
   would cancel to roughly zero in the overall figure.

2. A single gradient-boosted model minimises *average* loss, so it is dominated
   by the many low-experience rounds. Debaters with long records carry far more
   usable history (form, speaker trends, head-to-head, rust), and a specialist
   model for them might exploit signal the global model leaves on the table.
"""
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
BANDS = [(0, 2), (3, 9), (10, 24), (25, 49), (50, 10**9)]
def band_of(n): return next(i for i, b in enumerate(BANDS) if b[0] <= n <= b[1])
def lbl(b): return f"{b[0]}-{b[1]}" if b[1] < 10**9 else f"{b[0]}+"

# ---------- 1. Elo ablations, per band ----------
print("1. Elo mechanisms, measured separately in each experience band")
print("   (positive = removing it makes that band worse, i.e. it was helping)\n")
# Mechanisms the fit switched ON: turn them off, so a positive number means
# "this band relied on it".
OFF = {
    "speaker margin": {"margin_weight": 0.0},
    "partner shielding": {"mismatch_damp": 0.0},
    "field weighting": {"field_exp": 0.0},
    "K decay": {"k_init": P.k_final},
    "judge experience": {"judge_exp_weight": 0.0},
}
# Mechanisms the fit switched OFF: turn them on, so a *negative* number means
# "this band would have wanted it" - which the overall average could hide.
ON = {
    "motion correction": {"motion_shrink": 25.0},
    "panel weighting": {"panel_exp": 0.4},
    "school prior": {"prior_kappa": 10.0},
}
_, base_preds = run_elo(M, P, predict_from=TEST, schools=SCHOOLS)
def by_band(preds):
    out = {}
    for i, b in enumerate(BANDS):
        sel = [p for p in preds if band_of(p.min_games) == i]
        out[i] = evaluate.metrics(sel)["log_loss"] if len(sel) > 40 else None
    return out
base = by_band(base_preds)
hdr = "".join(f"{lbl(b):>10}" for b in BANDS)
print(f"   {'mechanism':<22}{hdr}")
print(f"   {'full model':<22}" + "".join(f"{base[i]:>10.4f}" if base[i] else f"{'-':>10}"
                                          for i in range(len(BANDS))))
print("   " + "-" * (22 + 10 * len(BANDS)))
import dataclasses
for group, prefix in ((OFF, "without "), (ON, "adding ")):
    if group is ON:
        print("   " + "-" * (22 + 10 * len(BANDS)))
        print("   (these are off in the fitted model; negative = that band wanted them)")
    for name, kw in group.items():
        _, pr = run_elo(M, dataclasses.replace(P, **kw), predict_from=TEST, schools=SCHOOLS)
        alt = by_band(pr)
        row = "".join(f"{alt[i]-base[i]:>+10.4f}" if base[i] and alt[i] else f"{'-':>10}"
                      for i in range(len(BANDS)))
        print(f"   {(prefix + name):<22}{row}")

# ---------- 2. Specialist vs generalist prediction models ----------
X, y, kept = features.build(CONN, M, P, SCHOOLS)
X = np.array(X, dtype=np.float32); y = np.array(y, dtype=np.float32)
dates = np.array([m.date[:10] for m in kept])
prior, _c = [], {}
for m in kept:
    prior.append(min(_c.get(p, 0) for p in m.gov + m.opp))
    for p in m.gov + m.opp: _c[p] = _c.get(p, 0) + 1
prior = np.array(prior); bands = np.array([band_of(n) for n in prior])
tr, te = dates < TEST, dates >= TEST
elo_of = {p.match.match_id: p.expected for p in base_preds}
elo_te = np.array([elo_of.get(m.match_id, 0.5) for m, k in zip(kept, te) if k])

def make(mask):
    clf = HistGradientBoostingClassifier(
        max_iter=400, learning_rate=0.06, max_depth=6, min_samples_leaf=40,
        l2_regularization=1.0, early_stopping=True, validation_fraction=0.15,
        random_state=0)
    w = np.abs(y[mask] - 0.5) * 2 + 1e-3
    clf.fit(X[mask], (y[mask] > 0.5).astype(int), sample_weight=w)
    return clf

glob = make(tr)
p_glob = glob.predict_proba(X[te])[:, 1]
p_spec = np.copy(p_glob)
print(f"\n2. One specialist model per band vs one global model")
print(f"   {'band':<10}{'train n':>9}{'test n':>8}{'Elo':>9}{'global':>9}{'specialist':>12}{'gain':>9}")
for i, b in enumerate(BANDS):
    m_tr = tr & (bands == i); m_te = te & (bands == i)
    if m_te.sum() < 40: continue
    if m_tr.sum() >= 800:
        clf = make(m_tr)
        p_spec[bands[te] == i] = clf.predict_proba(X[m_te])[:, 1]
    sub = bands[te] == i
    act = y[te][sub]
    ll = lambda p: float(np.mean(-(act*np.log(np.clip(p,1e-6,1-1e-6))
                                   + (1-act)*np.log(np.clip(1-p,1e-6,1-1e-6)))))
    print(f"   {lbl(b):<10}{m_tr.sum():>9,}{m_te.sum():>8,}{ll(elo_te[sub]):>9.4f}"
          f"{ll(p_glob[sub]):>9.4f}{ll(p_spec[sub]):>12.4f}"
          f"{ll(p_glob[sub])-ll(p_spec[sub]):>+9.4f}")

tm = [m for m, k in zip(kept, te) if k]
def mk(p): return [Pred(float(np.clip(a,1e-6,1-1e-6)), float(b), m, int(n))
                   for a, b, m, n in zip(p, y[te], tm, prior[te])]
print(f"\n   {'overall (>=3 prior rounds)':<30}{'log loss':>10}{'accuracy':>10}")
for label, p in (("Elo", elo_te), ("global engine", p_glob), ("banded specialists", p_spec)):
    st = evaluate.metrics(mk(p), min_games=3)
    print(f"   {label:<30}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%")
