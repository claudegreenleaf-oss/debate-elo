"""A fair rematch: tune TrueSkill and OpenSkill the way Elo was tuned.

The earlier bake-off ran them on library defaults, which are set for
matchmaking in games with a far wider skill spread than debate. Dismissing a
whole model family on untuned parameters is not a result, so this searches
their spread and dynamics parameters properly before comparing.
"""
import itertools, json, math, os, sys, time
from concurrent.futures import ProcessPoolExecutor
from statistics import NormalDist
sys.path.insert(0, os.path.expanduser("~/debate-elo"))
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, Pred, load_matches, load_schools, run_elo

D = os.path.expanduser("~/debate-elo/data")
CONN = db.connect(f"{D}/npdl.sqlite")
M = load_matches(CONN); SCHOOLS = load_schools(CONN)
VAL, TEST = evaluate.split_eras(M)
P = EloParams(**json.load(open(f"{D}/elo_params.json")))
ND = NormalDist()


def trueskill_run(beta_r, tau_r, sigma_r, draw, cut):
    import trueskill
    mu0 = 25.0
    env = trueskill.TrueSkill(mu=mu0, sigma=mu0/sigma_r, beta=mu0/beta_r,
                              tau=mu0/tau_r, draw_probability=draw)
    R, seen, preds = {}, {}, []
    g = lambda p: R.setdefault(p, env.create_rating())
    for m in M:
        t1 = [g(p) for p in m.gov]; t2 = [g(p) for p in m.opp]
        dmu = sum(r.mu for r in t1) - sum(r.mu for r in t2)
        den = math.sqrt((len(t1)+len(t2))*env.beta**2 + sum(r.sigma**2 for r in t1+t2))
        p_gov = ND.cdf(dmu/den) if den else 0.5
        if m.date[:10] >= cut:
            preds.append(Pred(min(max(p_gov,1e-9),1-1e-9), m.gov_score, m,
                              min(seen.get(x,0) for x in m.gov+m.opp)))
        for x in m.gov+m.opp: seen[x] = seen.get(x,0)+1
        ranks = [0,1] if m.gov_score > 0.5 else ([1,0] if m.gov_score < 0.5 else [0,0])
        n1, n2 = env.rate([{p: R[p] for p in m.gov}, {p: R[p] for p in m.opp}], ranks=ranks)
        R.update(n1); R.update(n2)
    return preds


def openskill_run(model_name, beta_r, tau_r, sigma_r, cut):
    import openskill.models as om
    mu0 = 25.0
    model = getattr(om, model_name)(mu=mu0, sigma=mu0/sigma_r,
                                    beta=mu0/beta_r, tau=mu0/tau_r)
    R, seen, preds = {}, {}, []
    g = lambda p: R.setdefault(p, model.rating(name=str(p)))
    for m in M:
        t1 = [g(p) for p in m.gov]; t2 = [g(p) for p in m.opp]
        p_gov = model.predict_win([t1, t2])[0]
        if m.date[:10] >= cut:
            preds.append(Pred(min(max(p_gov,1e-9),1-1e-9), m.gov_score, m,
                              min(seen.get(x,0) for x in m.gov+m.opp)))
        for x in m.gov+m.opp: seen[x] = seen.get(x,0)+1
        ranks = [0,1] if m.gov_score > 0.5 else ([1,0] if m.gov_score < 0.5 else [0,0])
        res = model.rate([t1, t2], ranks=ranks)
        for pid, r in zip(m.gov, res[0]): R[pid] = r
        for pid, r in zip(m.opp, res[1]): R[pid] = r
    return preds


def val_score(job):
    kind, args = job
    try:
        preds = (trueskill_run(*args, VAL) if kind == "trueskill"
                 else openskill_run(kind, *args, VAL))
    except Exception as e:
        return (9.9, kind, args, str(e)[:40])
    preds = [p for p in preds if p.match.date[:10] < TEST]
    st = evaluate.metrics(preds, min_games=3)
    return (st.get("log_loss") or 9.9, kind, args, "")


if __name__ == "__main__":
    jobs = []
    for b in (2, 3, 6, 10, 16):            # mu/beta : smaller beta = wider spread
        for t in (100, 300, 1000):          # mu/tau
            for s in (2, 3, 5):             # mu/sigma
                jobs.append(("trueskill", (b, t, s, 0.02)))
                for mdl in ("PlackettLuce", "ThurstoneMostellerFull"):
                    jobs.append((mdl, (b, t, s)))
    print(f"tuning {len(jobs)} configurations across three model families ...", flush=True)
    t0 = time.time(); out = []
    with ProcessPoolExecutor(max_workers=int(os.environ.get("WORKERS","96"))) as ex:
        for r in ex.map(val_score, jobs):
            out.append(r)
    out.sort(key=lambda x: x[0])
    print(f"done in {time.time()-t0:.0f}s\n  best per family (validation):")
    best_by = {}
    for ll, kind, args, err in out:
        if kind not in best_by and ll < 9:
            best_by[kind] = (ll, args)
    for kind, (ll, args) in best_by.items():
        print(f"    {kind:<24}{ll:.5f}   params(mu/beta,mu/tau,mu/sigma..)={args}")

    print(f"\n  TEST ERA — tuned, against the Elo that got the big search")
    print(f"  {'model':<34}{'log loss':>10}{'accuracy':>10}")
    print("  " + "-"*56)
    _, ep = run_elo(M, P, predict_from=TEST, schools=SCHOOLS)
    st = evaluate.metrics(ep, min_games=3)
    print(f"  {'Elo (tuned)':<34}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%")
    for kind, (_, args) in best_by.items():
        preds = (trueskill_run(*args, TEST) if kind == "trueskill"
                 else openskill_run(kind, *args, TEST))
        st = evaluate.metrics(preds, min_games=3)
        print(f"  {kind + ' (tuned)':<34}{st['log_loss']:>10.4f}{st['accuracy']*100:>9.2f}%")
