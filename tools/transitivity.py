"""Is there real rock-paper-scissors structure, or just noise?

A cyclic triad - A beats B, B beats C, C beats A - happens by chance even when
skill is perfectly transitive, simply because upsets happen. So the observed
cycle rate means nothing on its own. It has to be compared against how many
cycles the *transitive* model itself predicts, given the same fixtures and the
same ratings. Only the excess is evidence of genuine style matchups.
"""
import json, os, random, sys
from collections import defaultdict
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, expected, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))
state, _ = run_elo(M, P, schools=SCHOOLS)

# Head-to-head record between individual debaters (each match gives 4 cross-pairs)
rec = defaultdict(lambda: [0, 0])       # (a,b) -> [a wins, meetings]
for m in M:
    if m.gov_score == 0.5:
        continue
    gov_won = m.gov_score > 0.5
    for a in m.gov:
        for b in m.opp:
            key = (a, b) if a < b else (b, a)
            a_first = key[0] == a
            rec[key][1] += 1
            if (gov_won and a_first) or (not gov_won and not a_first):
                rec[key][0] += 1

MIN_MEET = 1
edges = {}
adj = defaultdict(set)
for (a, b), (wins, n) in rec.items():
    if n < MIN_MEET or wins * 2 == n:
        continue
    winner, loser = (a, b) if wins * 2 > n else (b, a)
    edges[(a, b)] = winner
    adj[a].add(b); adj[b].add(a)

print(f"{len(M):,} matches -> {len(edges):,} decided debater pairings, "
      f"{len(adj):,} debaters")

def beats(x, y):
    key = (x, y) if x < y else (y, x)
    w = edges.get(key)
    return None if w is None else (w == x)

nodes = sorted(adj, key=lambda n: -len(adj[n]))
triads = cyclic = 0
expected_cyclic = 0.0
seen = set()
for a in nodes:
    na = adj[a]
    for b in na:
        if b <= a: continue
        for c in adj[b]:
            if c <= b or c not in na: continue
            triads += 1
            ab, bc, ca = beats(a, b), beats(b, c), beats(c, a)
            if None in (ab, bc, ca): continue
            if ab == bc == ca:      # a>b>c>a  or  a<b<c<a
                cyclic += 1
            # Transitive-model probability that this triad comes out cyclic
            pab = expected(state.get(a), state.get(b), 0.0)
            pbc = expected(state.get(b), state.get(c), 0.0)
            pca = expected(state.get(c), state.get(a), 0.0)
            expected_cyclic += pab*pbc*pca + (1-pab)*(1-pbc)*(1-pca)
            if triads >= 4_000_000: break
        if triads >= 4_000_000: break
    if triads >= 4_000_000: break

print(f"\ntriads where all three pairs have met: {triads:,}")
print(f"  cyclic (A>B>C>A) observed : {cyclic:,}  ({100*cyclic/max(triads,1):.2f}%)")
print(f"  predicted by transitive Elo: {expected_cyclic:,.0f}  "
      f"({100*expected_cyclic/max(triads,1):.2f}%)")
excess = cyclic - expected_cyclic
print(f"  excess over transitive     : {excess:+,.0f}  "
      f"({100*excess/max(expected_cyclic,1):+.1f}% relative)")
sd = (expected_cyclic * (1 - expected_cyclic / max(triads,1))) ** 0.5
print(f"  ~{excess/max(sd,1e-9):+.1f} sigma (triads overlap, so treat as indicative)")
