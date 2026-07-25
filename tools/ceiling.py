"""How predictable is a debate round, even in principle?

Every section of a panel round is the same debate judged several times, so the
rate of split decisions measures how much of a round's outcome is irreducible
noise rather than skill. That sets a floor on the log loss any rating system
can reach, however clever.
"""
import math, os, sys
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
from npdl_elo import db

conn = db.connect(os.path.expanduser("~/debate-elo/data/npdl.sqlite"))
rows = conn.execute(
    "SELECT n_ballots, gov_ballots, COUNT(*) c FROM matches"
    " WHERE n_ballots >= 3 GROUP BY 1,2").fetchall()

by_n = {}
for r in rows:
    by_n.setdefault(r["n_ballots"], []).append((int(r["gov_ballots"]), r["c"]))

print("Panel decisions, by panel size")
for n in sorted(by_n):
    dist = dict(by_n[n]); total = sum(dist.values())
    if total < 50: continue
    unan = dist.get(0, 0) + dist.get(n, 0)
    print(f"  {n}-judge panels: {total:6,} rounds, {100*unan/total:5.1f}% unanimous, "
          f"{100*(1-unan/total):4.1f}% split")

# Fit p ~ Beta(a,a) so the modelled unanimity rate matches the observed one.
n3 = dict(by_n.get(3, []))
tot3 = sum(n3.values())
obs_unan = (n3.get(0,0) + n3.get(3,0)) / tot3

def unanimity(a, samples=20000):
    # E[p^3 + (1-p)^3] for p ~ Beta(a,a), by Gauss-Legendre on a fine grid
    tot = w = 0.0
    for i in range(1, samples):
        p = i / samples
        dens = (p**(a-1)) * ((1-p)**(a-1))
        tot += dens * (p**3 + (1-p)**3); w += dens
    return tot / w

def entropy(a, samples=20000):
    tot = w = 0.0
    for i in range(1, samples):
        p = i / samples
        dens = (p**(a-1)) * ((1-p)**(a-1))
        h = -(p*math.log(p) + (1-p)*math.log(1-p))
        tot += dens * h; w += dens
    return tot / w

lo, hi = 0.05, 60.0
for _ in range(60):
    mid = (lo + hi) / 2
    if unanimity(mid) > obs_unan: lo = mid
    else: hi = mid
a = (lo + hi) / 2
print(f"\nFitted judge-agreement model: p ~ Beta({a:.2f}, {a:.2f})")
print(f"  observed unanimity {obs_unan:.3f}, modelled {unanimity(a):.3f}")
print(f"\n  Irreducible log loss for a single ballot: {entropy(a):.4f}")
print(f"  A coin flip scores 0.6931; our best model scores about 0.633.")
gap = 0.6931 - entropy(a)
got = 0.6931 - 0.6334
print(f"  So of the {gap:.4f} nats theoretically available, we capture {got:.4f} "
      f"({100*got/gap:.0f}%).")
