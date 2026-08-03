"""Head-to-head of every rating system, on one untouched test era."""
import json, math, os, sys, time
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, GlickoParams, Pred, load_matches, run_elo, run_glicko
from npdl_elo.whr import WHR, WHRParams, _days

CONN = db.connect(os.path.expanduser("~/debate-elo/data/npdl.sqlite"))
M = load_matches(CONN)
VAL, TEST = evaluate.split_eras(M)
ELO = EloParams(**json.load(open(os.path.expanduser("~/debate-elo/data/elo_params.json"))))
MIN_GAMES = 3

# Prior-round count per match, computed once over the full chronological
# stream. Every engine is then scored on exactly the same eligible subset -
# otherwise a batch method that counts appearances per block gets a different
# (and quietly easier or harder) set of matches than an incremental one.
PRIOR = {}
_c = {}
for _m in M:
    PRIOR[_m.match_id] = min(_c.get(p, 0) for p in _m.gov + _m.opp)
    for p in _m.gov + _m.opp:
        _c[p] = _c.get(p, 0) + 1


def canon(preds):
    return [Pred(x.expected, x.actual, x.match, PRIOR[x.match.match_id]) for x in preds]


def batch_preds(model, test_start, block_days=7, init_iters=200, warm_iters=8):
    """Forward-chained blocks for a batch method (WHR / static BT)."""
    train = [m for m in M if m.date[:10] < test_start]
    test = [m for m in M if m.date[:10] >= test_start]
    model.add(train); model.fit(iterations=init_iters)
    seen = {}
    for m in train:
        for p in m.gov + m.opp: seen[p] = seen.get(p, 0) + 1
    blocks = {}
    for m in test:
        blocks.setdefault(int(_days(m.date)) // block_days, []).append(m)
    preds = []
    for k in sorted(blocks):
        blk = blocks[k]
        for m in blk:
            preds.append(Pred(model.predict(m.gov, m.opp), m.gov_score, m,
                              min(seen.get(p, 0) for p in m.gov + m.opp)))
        for m in blk:
            for p in m.gov + m.opp: seen[p] = seen.get(p, 0) + 1
        model.add(blk); model.fit(iterations=warm_iters)
    return preds


def trueskill_preds(test_start):
    import trueskill
    from statistics import NormalDist
    env = trueskill.TrueSkill(mu=25.0, sigma=25/3, beta=25/6, tau=25/300,
                              draw_probability=0.02)
    R, seen, preds = {}, {}, []
    nd = NormalDist()
    def get(p): return R.setdefault(p, env.create_rating())
    for m in M:
        t1 = [get(p) for p in m.gov]; t2 = [get(p) for p in m.opp]
        dmu = sum(r.mu for r in t1) - sum(r.mu for r in t2)
        denom = math.sqrt((len(t1)+len(t2)) * env.beta**2
                          + sum(r.sigma**2 for r in t1 + t2))
        p_gov = nd.cdf(dmu / denom) if denom else 0.5
        if m.date[:10] >= test_start:
            preds.append(Pred(min(max(p_gov,1e-9),1-1e-9), m.gov_score, m,
                              min(seen.get(p,0) for p in m.gov + m.opp)))
        for p in m.gov + m.opp: seen[p] = seen.get(p,0)+1
        # TrueSkill takes a discrete outcome, so a panel is its majority.
        if m.gov_score > 0.5:   ranks = [0, 1]
        elif m.gov_score < 0.5: ranks = [1, 0]
        else:                   ranks = [0, 0]
        d1 = {p: R[p] for p in m.gov}; d2 = {p: R[p] for p in m.opp}
        n1, n2 = env.rate([d1, d2], ranks=ranks)
        R.update(n1); R.update(n2)
    return preds


def openskill_preds(test_start, model_name):
    import openskill.models as om
    model = getattr(om, model_name)()
    R, seen, preds = {}, {}, []
    def get(p): return R.setdefault(p, model.rating(name=str(p)))
    for m in M:
        t1 = [get(p) for p in m.gov]; t2 = [get(p) for p in m.opp]
        p_gov = model.predict_win([t1, t2])[0]
        if m.date[:10] >= test_start:
            preds.append(Pred(min(max(p_gov,1e-9),1-1e-9), m.gov_score, m,
                              min(seen.get(p,0) for p in m.gov + m.opp)))
        for p in m.gov + m.opp: seen[p] = seen.get(p,0)+1
        if m.gov_score > 0.5:   res = model.rate([t1, t2], ranks=[0, 1])
        elif m.gov_score < 0.5: res = model.rate([t1, t2], ranks=[1, 0])
        else:                   res = model.rate([t1, t2], ranks=[0, 0])
        for pid, r in zip(m.gov, res[0]): R[pid] = r
        for pid, r in zip(m.opp, res[1]): R[pid] = r
    return preds


def show(label, preds, secs):
    preds = canon(preds)
    st = evaluate.metrics(preds, min_games=MIN_GAMES)
    if not st.get("n"): print(f"  {label:<22} (no predictions)"); return None
    print(f"  {label:<22}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%"
          f"{st['brier']:>9.4f}{st['skill']*100:>8.2f}%{st['n']:>8}{secs:>8.0f}s", flush=True)
    return {"engine": label, **st, "secs": secs}


if __name__ == "__main__":
    print(f"{len(M):,} matches | test era from {TEST} | debaters need >={MIN_GAMES} prior rounds\n")
    print(f"  {'engine':<22}{'log loss':>10}{'accuracy':>10}{'brier':>9}{'skill':>8}{'n':>8}{'time':>8}")
    print("  " + "-"*73)
    out = []
    t=time.time(); _, pr = run_elo(M, ELO, predict_from=TEST); out.append(show("Elo (tuned)", pr, time.time()-t))
    t=time.time(); _, pr, _, _ = run_glicko(M, GlickoParams(side_adv=ELO.side_adv), predict_from=TEST); out.append(show("Glicko-2", pr, time.time()-t))

    best = json.load(open(os.path.expanduser("~/debate-elo/data/whr_search.json")))[0]["params"] \
        if os.path.exists(os.path.expanduser("~/debate-elo/data/whr_search.json")) else \
        {"w2":6e-4,"side_adv":-30.0,"virtual_games":0.5,"prior_var":2.0}
    t=time.time(); pr = batch_preds(WHR(WHRParams(**best, tolerance=1e-5)), TEST); out.append(show("WHR", pr, time.time()-t))
    t=time.time(); pr = batch_preds(WHR(WHRParams(side_adv=best["side_adv"], virtual_games=1.0,
                                                  prior_var=best["prior_var"], tolerance=1e-5), static=True), TEST)
    out.append(show("Bradley-Terry (static)", pr, time.time()-t))

    t=time.time(); out.append(show("TrueSkill", trueskill_preds(TEST), time.time()-t))
    for name in ("PlackettLuce","BradleyTerryFull","BradleyTerryPart","ThurstoneMostellerFull"):
        t=time.time()
        try: out.append(show(f"OpenSkill {name}", openskill_preds(TEST, name), time.time()-t))
        except Exception as e: print(f"  OpenSkill {name}: FAILED {e}")
    json.dump([o for o in out if o], open(os.path.expanduser("~/debate-elo/data/bakeoff.json"),"w"), indent=1, default=str)
    print(f"\n  WHR params used: {best}")
