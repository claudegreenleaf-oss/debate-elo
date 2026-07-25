"""Multidimensional Elo: a transitive rating plus a cyclic 'playstyle' vector.

Balduzzi et al.'s mElo2k. Each competitor carries a rating r_i and a 2k-vector
c_i, and

    P(i beats j) = sigmoid( r_i - r_j + c_i^T OMEGA c_j )

with OMEGA block-antisymmetric. For k=1 that bonus is just the 2-D cross
product x_i*y_j - y_i*x_j - a signed area, positive when i's style counters j's
and negative when j counters i. It is precisely a vector field of matchups, and
it can only fit rock-paper-scissors structure, never transitive strength.

If the cyclic component is real, this beats plain Elo out-of-sample. If it is
noise, the fitted vectors shrink toward zero and it does not.
"""
import json, os, sys
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
import numpy as np
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, Pred, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
_, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))

ids = sorted({p for m in M for p in m.gov + m.opp})
ix = {p: i for i, p in enumerate(ids)}
N = len(ids)

def pack(ms):
    G = np.full((len(ms), 2), -1, dtype=np.int64)
    O = np.full((len(ms), 2), -1, dtype=np.int64)
    for r, m in enumerate(ms):
        for j, p in enumerate(m.gov[:2]): G[r, j] = ix[p]
        for j, p in enumerate(m.opp[:2]): O[r, j] = ix[p]
        if len(m.gov) == 1: G[r, 1] = G[r, 0]
        if len(m.opp) == 1: O[r, 1] = O[r, 0]
    y = np.array([m.gov_score for m in ms], dtype=np.float64)
    return G, O, y

train = [m for m in M if m.date[:10] < TEST]
test = [m for m in M if m.date[:10] >= TEST]
Gtr, Otr, ytr = pack(train); Gte, Ote, yte = pack(test)

def fit(K, l2=3.0, epochs=400, lr=0.05, seed=0):
    """K = cyclic dimensions (0 = plain logistic Bradley-Terry)."""
    rng = np.random.default_rng(seed)
    r = np.zeros(N)
    C = rng.normal(0, 0.01, (N, 2 * K)) if K else np.zeros((N, 0))
    side = P.side_adv / 400.0 * np.log(10)
    mr = np.zeros_like(r); mc = np.zeros_like(C)
    for ep in range(epochs):
        rg = r[Gtr].mean(1); ro = r[Otr].mean(1)
        d = rg - ro + side
        if K:
            cg = C[Gtr].mean(1); co = C[Otr].mean(1)
            # antisymmetric bonus: sum over blocks of (x_i y_j - y_i x_j)
            bonus = np.zeros(len(d))
            for b in range(K):
                bonus += cg[:, 2*b] * co[:, 2*b+1] - cg[:, 2*b+1] * co[:, 2*b]
            d = d + bonus
        p = 1.0 / (1.0 + np.exp(-d))
        g = (ytr - p)                       # dLL/dd
        gr = np.zeros(N)
        np.add.at(gr, Gtr[:, 0], g * 0.5); np.add.at(gr, Gtr[:, 1], g * 0.5)
        np.add.at(gr, Otr[:, 0], -g * 0.5); np.add.at(gr, Otr[:, 1], -g * 0.5)
        gr -= 0.01 * r
        mr = 0.9 * mr + gr; r += lr * mr / len(train) * 100
        if K:
            gC = np.zeros_like(C)
            for b in range(K):
                x, yb = 2*b, 2*b+1
                np.add.at(gC[:, x], Gtr[:, 0], g * co[:, yb] * 0.5)
                np.add.at(gC[:, x], Gtr[:, 1], g * co[:, yb] * 0.5)
                np.add.at(gC[:, yb], Gtr[:, 0], -g * co[:, x] * 0.5)
                np.add.at(gC[:, yb], Gtr[:, 1], -g * co[:, x] * 0.5)
                np.add.at(gC[:, x], Otr[:, 0], -g * cg[:, yb] * 0.5)
                np.add.at(gC[:, x], Otr[:, 1], -g * cg[:, yb] * 0.5)
                np.add.at(gC[:, yb], Otr[:, 0], g * cg[:, x] * 0.5)
                np.add.at(gC[:, yb], Otr[:, 1], g * cg[:, x] * 0.5)
            gC -= l2 * C
            mc = 0.9 * mc + gC; C += lr * mc / len(train) * 100
    return r, C

def predict(r, C, G, O, K):
    d = r[G].mean(1) - r[O].mean(1) + P.side_adv / 400.0 * np.log(10)
    if K:
        cg = C[G].mean(1); co = C[O].mean(1)
        for b in range(K):
            d += cg[:, 2*b] * co[:, 2*b+1] - cg[:, 2*b+1] * co[:, 2*b]
    return 1.0 / (1.0 + np.exp(-d))

prior, _c = [], {}
for m in M:
    if m.date[:10] >= TEST:
        prior.append(min(_c.get(p, 0) for p in m.gov + m.opp))
    for p in m.gov + m.opp: _c[p] = _c.get(p, 0) + 1

print(f"train {len(train):,}  test {len(test):,}  debaters {N:,}\n")
print(f"  {'model':<34}{'log loss':>10}{'accuracy':>10}{'cyclic |c|':>12}")
print("  " + "-"*66)
for K in (0, 1, 2, 4):
    r, C = fit(K)
    p = predict(r, C, Gte, Ote, K)
    preds = [Pred(float(np.clip(a,1e-6,1-1e-6)), float(b), m, int(n))
             for a, b, m, n in zip(p, yte, test, prior)]
    st = evaluate.metrics(preds, min_games=3)
    mag = float(np.abs(C).mean()) if K else 0.0
    label = "plain Bradley-Terry (no cycles)" if K == 0 else f"mElo, {K} cyclic dimension(s)"
    print(f"  {label:<34}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%{mag:>12.4f}")

r1, C1 = fit(1)
np.save(f"{D}/melo_coords.npy", C1)
json.dump([int(i) for i in ids], open(f"{D}/melo_ids.json", "w"))
print(f"\n  saved 2-D coordinates for {N:,} debaters "
      f"(mean |c| = {np.abs(C1).mean():.4f}; zero means no style structure found)")
