"""Seed the record solver with Elo's most confident calls, then let the
pairing constraints propagate the rest.

Anchors come from `season_ratings.start_elo` -- each debater's rating on
arrival that season, so it is built from prior seasons only and cannot leak the
tournament being solved. Matches are anchored in descending order of rating gap,
which is the user's idea: commit the near-certain results first.

The baseline that matters is Elo ALONE. If solving the pairings on top of Elo
anchors does not beat just believing Elo everywhere, the pairings add nothing.
"""
import sqlite3
import sys

sys.path.insert(0, "tools")
import rec_load  # noqa: E402
import rec_solve  # noqa: E402

DB = "data/npdl.sqlite"


def rating_index(con):
    """(season, entry_id) -> mean start_elo of its debaters, when known."""
    cur = con.cursor()
    cur.execute("""
        select ed.entry_id, t.season, avg(sr.start_elo), count(sr.start_elo)
        from entry_debaters ed
        join entries e   on e.entry_id = ed.entry_id
        join tournaments t on t.tourn_id = e.tourn_id
        left join season_ratings sr
               on sr.person_id = ed.person_id and sr.season = t.season
        group by ed.entry_id
    """)
    out = {}
    for entry_id, season, avg_elo, n in cur.fetchall():
        if avg_elo is not None and n:
            out[int(entry_id)] = float(avg_elo)
    return out


def tourn_season(con):
    cur = con.cursor()
    cur.execute("select tourn_id, season from tournaments")
    return dict(cur.fetchall())


def elo_calls(ev, elo):
    """[(match_idx, predicted_winner_bit, confidence)] sorted most-confident first."""
    calls = []
    for m, (ri, a, b, _) in enumerate(ev.matches):
        ra, rb = elo.get(a), elo.get(b)
        if ra is None or rb is None:
            continue
        calls.append((m, 1 if ra >= rb else 0, abs(ra - rb)))
    calls.sort(key=lambda c: -c[2])
    return calls


def cost(ev, x, lam=0.25):
    c = 0.0
    for ri in ev.constrained:
        w = ev.records_after(x, ri)
        for a, b, _ in ev.rounds[ri]["pairs"]:
            g = abs(w[ev.idx[a]] - w[ev.idx[b]])
            c += g * g
    wf = ev.records_after(x, ev.last_constrained)
    mu = sum(wf) / len(wf)
    return c - lam * sum((v - mu) ** 2 for v in wf)


def anneal(ev, anch, rng, iters=9000):
    n = len(ev.matches)
    free = [m for m in range(n) if m not in anch]
    x = [anch[m] if m in anch else rng.randint(0, 1) for m in range(n)]
    if not free:
        return x
    c = cost(ev, x)
    for it in range(iters):
        m = rng.choice(free)
        x[m] ^= 1
        c2 = cost(ev, x)
        T = 2.0 * (0.01 / 2.0) ** (it / iters)
        if c2 <= c or rng.random() < pow(2.718281828, -(c2 - c) / T):
            c = c2
        else:
            x[m] ^= 1
    return x
