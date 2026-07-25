"""Is 'good at NYPDL' real? Frozen-rating version.

The first attempt let Elo keep updating through the rounds it was splitting, so
over-performing early raised the rating and forced under-performance later. The
residuals were anti-correlated by construction and every split-half came out
negative, control included - the test could not have detected a format effect if
one existed.

Here the rating is FROZEN. Elo runs through everything before season N, then
season N's rounds are scored against ratings that cannot move. Residuals in that
window are free to correlate, so a persistent per-debater format skill can show
up as one.

Three readings, in increasing strictness:
  split-half     within one frozen season, does half a debater's NYPDL
                 over-performance predict the other half?
  across-season  does their NYPDL residual in one season predict the next?
  specificity    is the NYPDL number bigger than the same debater's residual
                 everywhere else? A debater who is simply underrated shows up
                 in both; a format skill shows up in one.
"""
import collections, json, math, pathlib, random, re
from npdl_elo import db
from npdl_elo.ratings import (BASE_RATING, EloParams, expected, load_matches,
                              load_schools, run_elo, team_strength)

D = pathlib.Path("data"); conn = db.connect(str(D / "npdl.sqlite"))
M = load_matches(conn); S = load_schools(conn)
P = EloParams(**json.loads((D / "elo_params.json").read_text()))
names = {r["tourn_id"]: (r["name"] or "") for r in conn.execute("SELECT tourn_id, name FROM tournaments")}
LEAGUES = [("NYPDL", r"nypdl"), ("CFL", r"\bcfl\b|coast forensic"), ("GGSA", r"ggsa"),
           ("SDIVSL", r"sdivsl"), ("TCFL", r"tcfl")]
def league(tid):
    n = names.get(tid, "").lower()
    for lab, pat in LEAGUES:
        if re.search(pat, n): return lab
    return "other"

seasons = sorted({m.season for m in M})
# (season, pid, league) -> list of residuals, all against FROZEN ratings
res = collections.defaultdict(list)
for target in seasons[2:]:                      # need history to freeze on
    past = [m for m in M if m.season < target]
    if len(past) < 2000: continue
    state, _ = run_elo(past, P, schools=S)
    for m in M:
        if m.season != target: continue
        g = team_strength([state.get(p) for p in m.gov], P.partner_alpha)
        o = team_strength([state.get(p) for p in m.opp], P.partner_alpha)
        e = expected(g, o, P.side_adv)
        lg = league(m.tourn_id)
        for p in m.gov: res[(target, p, lg)].append(m.gov_score - e)
        for p in m.opp: res[(target, p, lg)].append((1 - m.gov_score) - (1 - e))
    print(f"  froze before {target}: {len(past):,} past rounds", flush=True)

def corr(pairs):
    n = len(pairs)
    if n < 25: return None, n
    xs=[a for a,_ in pairs]; ys=[b for _,b in pairs]
    mx,my=sum(xs)/n,sum(ys)/n
    sx=math.sqrt(sum((v-mx)**2 for v in xs)/n) or 1e-9
    sy=math.sqrt(sum((v-my)**2 for v in ys)/n) or 1e-9
    return sum((xs[i]-mx)*(ys[i]-my) for i in range(n))/n/(sx*sy), n

rng = random.Random(0)
print(f"\nSPLIT-HALF within a frozen season (positive = a real, persistent skill)")
print(f"{'league':10}{'debaters':>9}{'r':>9}")
for lab in [l for l,_ in LEAGUES] + ["other"]:
    pairs = []
    for (s, pid, lg), v in res.items():
        if lg != lab or len(v) < 12: continue
        w = v[:]; rng.shuffle(w); h = len(w)//2
        pairs.append((sum(w[:h])/h, sum(w[h:2*h])/h))
    r, n = corr(pairs)
    if r is not None: print(f"{lab:10}{n:>9}{r:>9.3f}")

print(f"\nACROSS SEASONS, same league (does last year's edge predict this year's?)")
for lab in [l for l,_ in LEAGUES] + ["other"]:
    pairs = []
    by = collections.defaultdict(dict)
    for (s, pid, lg), v in res.items():
        if lg == lab and len(v) >= 8: by[pid][s] = sum(v)/len(v)
    for pid, d in by.items():
        ss = sorted(d)
        for a, b in zip(ss, ss[1:]):
            if b == a + 1: pairs.append((d[a], d[b]))
    r, n = corr(pairs)
    if r is not None: print(f"{lab:10}{n:>9}{r:>9.3f}")

print(f"\nSPECIFICITY: NYPDL residual vs the same debater's residual elsewhere")
pairs = []
for s in seasons:
    for pid in {p for (ss,p,l) in res if ss == s}:
        a = res.get((s, pid, "NYPDL"), [])
        o = [x for (ss,p,l), v in res.items() if ss==s and p==pid and l!="NYPDL" for x in v]
        if len(a) >= 8 and len(o) >= 8: pairs.append((sum(a)/len(a), sum(o)/len(o)))
r, n = corr(pairs)
if r is not None:
    xs=[a for a,_ in pairs]; ys=[b for _,b in pairs]
    print(f"  {n} debater-seasons | mean NYPDL {sum(xs)/n:+.4f}, elsewhere {sum(ys)/n:+.4f} | r {r:+.3f}")
    d=[a-b for a,b in pairs]; md=sum(d)/n
    sd=math.sqrt(sum((x-md)**2 for x in d)/n) or 1e-9
    print(f"  NYPDL minus elsewhere: mean {md:+.4f}, sd {sd:.4f}, t = {md/(sd/math.sqrt(n)):+.2f}")
