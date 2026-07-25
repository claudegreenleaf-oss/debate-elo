"""Is Elo systematically under- or over-confident?

The triad analysis found fewer upsets than the model predicts, which is the
signature of under-confidence: the rating spread is too narrow, so probabilities
sit too close to 0.5. Platt scaling tests that directly - fit
p' = sigmoid(a * logit(p) + b) on the validation era and apply it unchanged to
the test era. a > 1 means the raw model was under-confident and sharpening it
helps.
"""
import json, math, os, sys
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
import numpy as np
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, Pred, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
VAL, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))

_, preds = run_elo(M, P, predict_from=VAL, schools=SCHOOLS)
val = [p for p in preds if p.match.date[:10] < TEST and p.min_games >= 3]
te = [p for p in preds if p.match.date[:10] >= TEST]

def logit(p): p = min(max(p, 1e-9), 1-1e-9); return math.log(p/(1-p))
xv = np.array([logit(p.expected) for p in val]); yv = np.array([p.actual for p in val])

a, b = 1.0, 0.0
for _ in range(300):                      # Newton on the Platt likelihood
    z = a*xv + b; q = 1/(1+np.exp(-z)); g = yv - q
    ga, gb = float((g*xv).sum()), float(g.sum())
    w = q*(1-q)
    haa, hab, hbb = float((w*xv*xv).sum()), float((w*xv).sum()), float(w.sum())
    det = haa*hbb - hab*hab
    if abs(det) < 1e-12: break
    a += (hbb*ga - hab*gb)/det; b += (-hab*ga + haa*gb)/det

print(f"  fitted on validation:  a = {a:.4f}   b = {b:+.4f}")
print(f"  {'a > 1 means Elo was under-confident and sharpening helps' if a > 1 else 'a < 1 means Elo was over-confident'}")
print(f"  equivalent to rescaling the 400-point Elo scale to {400/a:.0f}\n")

def mk(ps, f): return [Pred(f(p.expected), p.actual, p.match, p.min_games) for p in ps]
print(f"  {'test era':<28}{'log loss':>10}{'accuracy':>10}{'brier':>9}")
print("  " + "-"*57)
for label, f in (("raw Elo", lambda p: p),
                 ("Platt-calibrated Elo", lambda p: 1/(1+math.exp(-(a*logit(p)+b))))):
    st = evaluate.metrics(mk(te, f), min_games=3)
    print(f"  {label:<28}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%{st['brier']:>9.4f}")
