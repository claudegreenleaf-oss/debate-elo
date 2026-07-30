"""Diagnostic: how tightly does a powermatched pairing constrain records?

The recovery method assumes two teams paired in a powermatched round had the
same win record going in. Tabroom's pairing treats that as a heavy penalty
rather than a hard rule (docs/tabroom-pairing.md:270), so measure the real
record-gap distribution before building anything on top of it.
"""
import sqlite3
import sys
from collections import Counter, defaultdict

DB = "data/npdl.sqlite"


def load_event(cur, event_id):
    """Returns rounds in seq order: [(round_id, type, [(gov, opp, gov_score)])]"""
    cur.execute("""
        select round_id, type, seq from rounds
        where event_id=? and is_elim=0 order by seq
    """, (event_id,))
    rounds = []
    for rid, rtype, seq in cur.fetchall():
        cur.execute("""
            select gov_entry, opp_entry, gov_score from matches
            where round_id=? and gov_entry is not null and opp_entry is not null
        """, (rid,))
        ms = cur.fetchall()
        if ms:
            rounds.append((rid, rtype, seq, ms))
    return rounds


def main():
    con = sqlite3.connect(DB)
    cur = con.cursor()
    cur.execute("""
        select distinct e.event_id from events e
        join rounds r on r.event_id=e.event_id and r.is_elim=0
        group by e.event_id having count(distinct r.round_id)>=3
    """)
    events = [r[0] for r in cur.fetchall()]

    gap_hist = Counter()
    per_round_type = defaultdict(Counter)
    ev_ok = 0
    skipped = 0

    for ev in events:
        rounds = load_event(cur, ev)
        if len(rounds) < 3:
            skipped += 1
            continue
        wins = defaultdict(float)
        ev_ok += 1
        for idx, (rid, rtype, seq, ms) in enumerate(rounds):
            if idx > 0 and rtype in ("highlow", "highhigh"):
                # records going into this round were set by rounds[:idx]
                for gov, opp, gs in ms:
                    gap = abs(wins[gov] - wins[opp])
                    gap_hist[round(gap, 2)] += 1
                    per_round_type[rtype][round(gap, 2)] += 1
            for gov, opp, gs in ms:
                if gs is None:
                    continue
                wins[gov] += 1 if gs > 0.5 else (0.5 if gs == 0.5 else 0)
                wins[opp] += 1 if gs < 0.5 else (0.5 if gs == 0.5 else 0)

    total = sum(gap_hist.values())
    print(f"events analysed: {ev_ok}   (skipped {skipped})")
    print(f"powermatched pairs with a known prior record: {total}\n")
    print(f"{'record gap':>11} {'pairs':>9} {'share':>8}  {'cumulative':>10}")
    print("-" * 43)
    cum = 0
    for gap in sorted(gap_hist):
        n = gap_hist[gap]
        cum += n
        print(f"{gap:>11} {n:>9} {100*n/total:>7.3f}% {100*cum/total:>10.3f}%")

    print()
    for rt in sorted(per_round_type):
        h = per_round_type[rt]
        t = sum(h.values())
        eq = h.get(0.0, 0)
        le1 = sum(v for k, v in h.items() if k <= 1.0)
        print(f"{rt:>9}: n={t:>7}  gap=0 {100*eq/t:>6.2f}%   gap<=1 {100*le1/t:>6.2f}%")


if __name__ == "__main__":
    main()
