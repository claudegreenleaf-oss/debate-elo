"""Does style show up against *judges* rather than against opponents?

Debaters talk about judge adaptation constantly - it is why strike sheets
exist. That is a different claim from rock-paper-scissors between teams: it
says a debater systematically over- or under-performs in front of particular
judges, beyond what their rating predicts.

Split-half reliability is the clean test. Take every debater-judge pairing with
enough ballots, compute how much the debater beat expectation in a random half
of them, and see whether that predicts the other half. Real affinity persists
across halves; noise does not.
"""
import json, os, random, sys
from collections import defaultdict
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, expected, load_matches, load_schools, run_elo, team_strength

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))

panel = defaultdict(list)
for r in CONN.execute("SELECT match_id, judge_id FROM ballots WHERE judge_id IS NOT NULL"):
    panel[r["match_id"]].append(r["judge_id"])

# Replay to get each match's pre-round expectation, then bank the residuals.
rating, games = {}, {}
def get(p): return rating.get(p, 1500.0)
pairs = defaultdict(list)
for m in M:
    gr = [get(p) for p in m.gov]; orr = [get(p) for p in m.opp]
    e = expected(team_strength(gr, P.partner_alpha),
                 team_strength(orr, P.partner_alpha), P.side_adv)
    for jid in set(panel.get(m.match_id, ())):
        for p in m.gov: pairs[(p, jid)].append(m.gov_score - e)
        for p in m.opp: pairs[(p, jid)].append((1 - m.gov_score) - (1 - e))
    k = P.k_final + (P.k_init - P.k_final) * pow(2.718281828, -min(games.get(p,0) for p in m.gov+m.opp) / P.k_tau)
    d = k * (m.gov_score - e)
    for p in m.gov: rating[p] = get(p) + d
    for p in m.opp: rating[p] = get(p) - d
    for p in m.gov + m.opp: games[p] = games.get(p, 0) + 1

for MIN_N in (4, 6, 10):
    rng = random.Random(0)
    a, b = [], []
    for key, vals in pairs.items():
        if len(vals) < MIN_N: continue
        v = vals[:]; rng.shuffle(v)
        h = len(v) // 2
        a.append(sum(v[:h]) / h); b.append(sum(v[h:]) / len(v[h:]))
    if len(a) < 30:
        print(f"  >={MIN_N} ballots: only {len(a)} pairings, too few"); continue
    n = len(a)
    ma, mb = sum(a)/n, sum(b)/n
    cov = sum((x-ma)*(y-mb) for x, y in zip(a, b)) / n
    sa = (sum((x-ma)**2 for x in a)/n) ** .5
    sb = (sum((y-mb)**2 for y in b)/n) ** .5
    r = cov/(sa*sb) if sa and sb else 0.0
    print(f"  debater-judge pairings with >={MIN_N} ballots: {n:,}   "
          f"split-half r = {r:+.3f}")
print("\n  (r near 0 = a debater's over-performance in front of a given judge")
print("   does not repeat, i.e. no measurable judge affinity beyond rating)")
