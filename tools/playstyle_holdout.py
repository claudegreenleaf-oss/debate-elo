"""Wave 2 item 2.10: does a multidimensional Elo (mElo2k, Balduzzi et al.) beat
plain Elo out of sample on THIS worktree's data, using the exact protocol the
README's accuracy table uses (forward-chained by date, test era the last 15%)?

This is the same fit as tools/melo.py, pointed at this worktree's own database
instead of the hardcoded ~/debate-elo, and framed as a single held-out
decision rather than a bakeoff table: if the best cyclic-dimension model beats
plain Bradley-Terry's log loss by at least 0.003, playstyles export; if not,
they are dropped and nothing is exported (see the module docstring in sim.py
and docs/ROADMAP.md 2.10 for what "dropped" means here).

    .venv/bin/python tools/playstyle_holdout.py
"""
from __future__ import annotations

import json
import sqlite3

import numpy as np

from npdl_elo import evaluate
from npdl_elo.ratings import EloParams, Pred, load_matches

THRESHOLD = 0.003


def pack(matches, ix):
    G = np.full((len(matches), 2), -1, dtype=np.int64)
    O = np.full((len(matches), 2), -1, dtype=np.int64)
    for r, m in enumerate(matches):
        for j, p in enumerate(m.gov[:2]):
            G[r, j] = ix[p]
        for j, p in enumerate(m.opp[:2]):
            O[r, j] = ix[p]
        if len(m.gov) == 1:
            G[r, 1] = G[r, 0]
        if len(m.opp) == 1:
            O[r, 1] = O[r, 0]
    y = np.array([m.gov_score for m in matches], dtype=np.float64)
    return G, O, y


def fit(K, N, Gtr, Otr, ytr, side, l2=3.0, epochs=400, lr=0.05, seed=0):
    rng = np.random.default_rng(seed)
    r = np.zeros(N)
    C = rng.normal(0, 0.01, (N, 2 * K)) if K else np.zeros((N, 0))
    mr = np.zeros_like(r)
    mc = np.zeros_like(C)
    for _ep in range(epochs):
        rg = r[Gtr].mean(1)
        ro = r[Otr].mean(1)
        d = rg - ro + side
        if K:
            cg = C[Gtr].mean(1)
            co = C[Otr].mean(1)
            bonus = np.zeros(len(d))
            for b in range(K):
                bonus += cg[:, 2 * b] * co[:, 2 * b + 1] - cg[:, 2 * b + 1] * co[:, 2 * b]
            d = d + bonus
        p = 1.0 / (1.0 + np.exp(-d))
        g = (ytr - p)
        gr = np.zeros(N)
        np.add.at(gr, Gtr[:, 0], g * 0.5)
        np.add.at(gr, Gtr[:, 1], g * 0.5)
        np.add.at(gr, Otr[:, 0], -g * 0.5)
        np.add.at(gr, Otr[:, 1], -g * 0.5)
        gr -= 0.01 * r
        mr = 0.9 * mr + gr
        r += lr * mr / len(Gtr) * 100
        if K:
            gC = np.zeros_like(C)
            for b in range(K):
                x, yb = 2 * b, 2 * b + 1
                np.add.at(gC[:, x], Gtr[:, 0], g * co[:, yb] * 0.5)
                np.add.at(gC[:, x], Gtr[:, 1], g * co[:, yb] * 0.5)
                np.add.at(gC[:, yb], Gtr[:, 0], -g * co[:, x] * 0.5)
                np.add.at(gC[:, yb], Gtr[:, 1], -g * co[:, x] * 0.5)
                np.add.at(gC[:, x], Otr[:, 0], -g * cg[:, yb] * 0.5)
                np.add.at(gC[:, x], Otr[:, 1], -g * cg[:, yb] * 0.5)
                np.add.at(gC[:, yb], Otr[:, 0], g * cg[:, x] * 0.5)
                np.add.at(gC[:, yb], Otr[:, 1], g * cg[:, x] * 0.5)
            gC -= l2 * C
            mc = 0.9 * mc + gC
            C += lr * mc / len(Gtr) * 100
    return r, C


def predict(r, C, G, O, K, side):
    d = r[G].mean(1) - r[O].mean(1) + side
    if K:
        cg = C[G].mean(1)
        co = C[O].mean(1)
        for b in range(K):
            d += cg[:, 2 * b] * co[:, 2 * b + 1] - cg[:, 2 * b + 1] * co[:, 2 * b]
    return 1.0 / (1.0 + np.exp(-d))


def main() -> int:
    conn = sqlite3.connect("file:data/npdl.sqlite?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    params = EloParams(**json.load(open("data/elo_params.json")))
    matches = load_matches(conn)
    val_start, test_start = evaluate.split_eras(matches)
    print(f"matches {len(matches):,}  test era starts {test_start}")

    ids = sorted({p for m in matches for p in m.gov + m.opp})
    ix = {p: i for i, p in enumerate(ids)}
    N = len(ids)
    train = [m for m in matches if m.date[:10] < test_start]
    test = [m for m in matches if m.date[:10] >= test_start]
    Gtr, Otr, ytr = pack(train, ix)
    Gte, Ote, yte = pack(test, ix)
    side = params.side_adv / 400.0 * np.log(10)

    prior, seen = [], {}
    for m in matches:
        if m.date[:10] >= test_start:
            prior.append(min(seen.get(p, 0) for p in m.gov + m.opp))
        for p in m.gov + m.opp:
            seen[p] = seen.get(p, 0) + 1

    rows = []
    for K in (0, 1, 2, 4):
        r, C = fit(K, N, Gtr, Otr, ytr, side)
        p = predict(r, C, Gte, Ote, K, side)
        preds = [Pred(float(np.clip(a, 1e-6, 1 - 1e-6)), float(b), m, int(n))
                for a, b, m, n in zip(p, yte, test, prior)]
        st = evaluate.metrics(preds, min_games=3)
        mag = float(np.abs(C).mean()) if K else 0.0
        rows.append({"K": K, "log_loss": st["log_loss"], "accuracy": st["accuracy"], "cyclic_mag": mag})
        print(f"  K={K}  log_loss={st['log_loss']:.4f}  accuracy={st['accuracy']*100:.2f}%  |c|={mag:.4f}")

    baseline = rows[0]["log_loss"]
    best_k = min(rows[1:], key=lambda r: r["log_loss"])
    gain = baseline - best_k["log_loss"]
    decision = "EXPORT" if gain >= THRESHOLD else "DROP (no held-out gain)"
    print(f"\nbaseline (K=0) log loss {baseline:.4f}; best cyclic K={best_k['K']} "
          f"log loss {best_k['log_loss']:.4f}; gain {gain:+.4f} "
          f"(threshold {THRESHOLD}) -> {decision}")
    print(json.dumps({"rows": rows, "gain": gain, "threshold": THRESHOLD, "decision": decision}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
