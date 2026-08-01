"""The I(A) intransitivity statistic, per format.

Hamilton, Kalenkova & Roughan (*The impact of intransitivity on the Elo rating
system*) define, over an advantage matrix A,

    I(A) = 1 + ||A - grad(div(A))|| / (1 + ||grad(div(A))||)

below 1 for predominantly transitive games, above 1 for intransitive ones. The
useful property is that it is ONE comparable number, where this project's two
existing tests are not: the cyclic-triad rate has to be read against what a
transitive model predicts on the same fixtures, and mElo's null result is a
statement about a particular parameterisation.

`grad(div(A))` is the closest additive (i.e. perfectly transitive) approximation
to A - each player gets one number, and the predicted advantage is the
difference. What is left over is the part no single rating per player can
express, which is exactly the quantity in dispute.

    python tools/intransitivity.py [--min-meetings 3]
"""
from __future__ import annotations
import argparse, math, sys
from collections import defaultdict
sys.path.insert(0, ".")
from npdl_elo import config, db


def advantage_matrix(conn, min_meetings: int):
    """Pairwise log-odds of one debater beating another, over repeat meetings."""
    wins: dict[tuple[int, int], list[float]] = defaultdict(lambda: [0.0, 0.0])
    sql = """SELECT m.gov_entry, m.opp_entry, m.gov_score FROM matches m"""
    roster: dict[int, list[int]] = defaultdict(list)
    for eid, pid in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        roster[eid].append(pid)
    for gov, opp, score in conn.execute(sql):
        g, o = roster.get(gov) or [], roster.get(opp) or []
        if not g or not o or score is None:
            continue
        for a in g:
            for b in o:
                key = (a, b) if a < b else (b, a)
                s = score if a < b else 1.0 - score
                rec = wins[key]
                rec[0] += s
                rec[1] += 1.0
    return {k: v for k, v in wins.items() if v[1] >= min_meetings}


def stat(pairs) -> tuple[float, int, int]:
    """I(A) over the observed pairs, with the additive fit done by least squares."""
    if not pairs:
        return float("nan"), 0, 0
    # A_ab = log-odds that a beats b, clamped so a clean sweep stays finite.
    A: dict[tuple[int, int], float] = {}
    for (a, b), (s, n) in pairs.items():
        p = min(max(s / n, 1e-3), 1 - 1e-3)
        A[(a, b)] = math.log(p / (1 - p))
    players = sorted({p for k in A for p in k})
    idx = {p: i for i, p in enumerate(players)}
    # div(A): each player's mean advantage over the opponents they actually met.
    deg = [0] * len(players)
    acc = [0.0] * len(players)
    for (a, b), v in A.items():
        ia, ib = idx[a], idx[b]
        acc[ia] += v; deg[ia] += 1
        acc[ib] -= v; deg[ib] += 1
    r = [acc[i] / deg[i] if deg[i] else 0.0 for i in range(len(players))]
    # grad(div(A)) on the observed edges, and the residual A - grad(div(A)).
    num = den = 0.0
    for (a, b), v in A.items():
        fit = r[idx[a]] - r[idx[b]]
        num += (v - fit) ** 2
        den += fit ** 2
    return 1.0 + math.sqrt(num) / (1.0 + math.sqrt(den)), len(A), len(players)


def simulated_null(pairs, seed: int = 7):
    """I(A) on data generated from a PERFECTLY TRANSITIVE model, same fixtures.

    Raw I(A) is not interpretable on its own, for the same reason the raw cyclic
    triad rate is not: a pair that met three times can only score 0, 1/3, 2/3 or
    1, so the observed log-odds carry enormous sampling noise, and that noise
    lands in the residual where it is indistinguishable from real intransitivity.

    So the number to read is not I(A) but I(A) against its own null. Fit the
    additive model, regenerate every pair's record from it with the SAME number
    of meetings, and recompute. If the observed value sits at the simulated one,
    the residual is noise and the data is as transitive as a single rating per
    player can be.
    """
    import random
    rng = random.Random(seed)
    A = {}
    for (a, b), (s_, n) in pairs.items():
        p_ = min(max(s_ / n, 1e-3), 1 - 1e-3)
        A[(a, b)] = math.log(p_ / (1 - p_))
    players = sorted({p for k in A for p in k})
    idx = {p: i for i, p in enumerate(players)}
    deg = [0] * len(players); acc = [0.0] * len(players)
    for (a, b), v in A.items():
        acc[idx[a]] += v; deg[idx[a]] += 1
        acc[idx[b]] -= v; deg[idx[b]] += 1
    r = [acc[i] / deg[i] if deg[i] else 0.0 for i in range(len(players))]
    sim = {}
    for (a, b), (_, n) in pairs.items():
        pr = 1.0 / (1.0 + math.exp(-(r[idx[a]] - r[idx[b]])))
        wins_ = sum(1.0 for _ in range(int(n)) if rng.random() < pr)
        sim[(a, b)] = [wins_, n]
    return sim


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--min-meetings", type=int, default=3)
    a = ap.parse_args()
    print(f"I(A) intransitivity, pairs meeting >= {a.min_meetings} times")
    print(f"  {'format':9}{'I(A)':>8}{'null':>9}{'pairs':>10}{'debaters':>10}   reading")
    for fmt in config.RATED_FORMATS:
        config.set_format(fmt)
        conn = db.connect()
        pairs = advantage_matrix(conn, a.min_meetings)
        i, npairs, nplayers = stat(pairs)
        null, _, _ = stat(simulated_null(pairs))
        # Below the null means LESS cyclic structure than transitive play alone
        # would produce - which is what this project's triad test also found.
        verdict = ("more transitive than the null" if i < null
                   else "more intransitive than the null")
        print(f"  {fmt:9}{i:>8.3f}{null:>9.3f}{npairs:>10,}{nplayers:>10,}   {verdict}")
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
