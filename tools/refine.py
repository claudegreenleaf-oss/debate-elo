"""Coordinate descent from several seeds - far better than random search here.

The space has 5.4M combinations, so random sampling covers a fraction of a
percent. Sweeping one parameter at a time from a known-good start finds a
strong local optimum in a few hundred evaluations, and running several seeds in
parallel guards against landing in a poor one.
"""
import json, os, sys, time
from concurrent.futures import ProcessPoolExecutor
sys.path.insert(0, os.getcwd())
from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, load_matches, load_schools, run_elo

D = os.path.join(os.getcwd(), "data")
CONN = db.connect(None)
M = load_matches(CONN)
SCHOOLS = load_schools(CONN)
VAL, TEST = evaluate.split_eras(M)

SPACE = {
    "k_init":        [24., 32., 40., 56., 72., 96., 128.],
    "k_final":       [6., 8., 12., 16., 20., 24., 32.],
    "k_tau":         [8., 15., 25., 40., 60., 90.],
    "side_adv":      [-40., -30., -20., -10., 0.],
    "panel_exp":     [0., 0.15, 0.25, 0.4, 0.5, 0.75],
    "season_carry":  [0.6, 0.75, 0.85, 0.95, 1.0],
    "elim_weight":   [0.5, 0.75, 1.0, 1.25, 1.5],
    "partner_alpha": [0.5, 0.55, 0.6, 0.7, 0.8],
    "mismatch_damp": [0., 0.25, 0.5, 1.0, 2.0, 3.0],
    "motion_shrink": [0., 2., 5., 12., 25., 50.],
    "field_exp":     [0., 0.1, 0.15, 0.25],
    "prior_kappa":   [0., 1., 2., 5., 10., 20., 40.],
    "margin_weight": [0., 0.05, 0.1, 0.15, 0.2, 0.3, 0.45, 0.6],
    "judge_exp_weight": [0., 0.05, 0.1, 0.2, 0.35, 0.5],
    "judge_parli_weight": [1., 1.5, 2., 3., 5.],
    "margin_ramp": [0., 2., 5., 10., 20.],
}


def score(combo):
    _, preds = run_elo(M, EloParams(**combo), predict_from=VAL, schools=SCHOOLS)
    preds = [x for x in preds if x.match.date[:10] < TEST]
    st = evaluate.metrics(preds, min_games=3)
    return st.get("log_loss") or 9.0


DEFAULTS = {k: v[0] for k, v in SPACE.items()}


def complete(seed):
    """Fill any parameter the seed does not mention, so new knobs never crash."""
    return {**DEFAULTS, **{k: v for k, v in seed.items() if k in SPACE}}


def descend(seed, ex, rounds=6):
    cur = complete(seed); best = score(cur)
    for _ in range(rounds):
        improved = False
        for key, values in SPACE.items():
            cands = [{**cur, key: v} for v in values if v != cur[key]]
            if not cands:
                continue
            for ll, c in zip(ex.map(score, cands, chunksize=1), cands):
                if ll < best - 1e-7:
                    best, cur, improved = ll, c, True
        if not improved:
            break
    return best, cur


if __name__ == "__main__":
    prev = complete(json.load(open("data/elo_params.json")))
    prev.setdefault("prior_kappa", 0.0); prev.setdefault("margin_weight", 0.0)
    seeds = [prev,
             {**prev, "judge_exp_weight": 0.2, "judge_parli_weight": 2.0},
             {**prev, "margin_weight": 0.2},
             {**prev, "prior_kappa": 5.0, "margin_weight": 0.2},
             {**prev, "judge_exp_weight": 0.2},
             {k: v[len(v)//2] for k, v in SPACE.items()}]
    t0 = time.time()
    results = []
    with ProcessPoolExecutor(max_workers=int(os.environ.get("WORKERS","120"))) as ex:
        base = score(prev)
        print(f"baseline (previous best params): {base:.5f}", flush=True)
        for i, s in enumerate(seeds, 1):
            ll, c = descend(s, ex)
            results.append((ll, c))
            print(f"  seed {i}: {ll:.5f}  ({time.time()-t0:.0f}s)", flush=True)
    results.sort(key=lambda x: x[0])
    best_ll, best = results[0]
    print(f"\nbest validation log loss: {best_ll:.5f}")
    print(json.dumps(best, indent=1))
    json.dump(best, open("data/elo_params_v2.json", "w"), indent=1)

    print("\nAblation - what each mechanism contributes (validation):")
    for label, kw in (("full model", {}),
                      ("no speaker margin", {"margin_weight": 0.0}),
                      ("no school prior", {"prior_kappa": 0.0}),
                      ("no motion correction", {"motion_shrink": 0.0}),
                      ("no partner shielding", {"mismatch_damp": 0.0}),
                      ("no panel weighting", {"panel_exp": 0.0}),
                      ("no judge experience", {"judge_exp_weight": 0.0}),
                      ("margin from round one", {"margin_ramp": 0.0}),
                      ("judge exp, parli not favoured", {"judge_parli_weight": 1.0}),
                      ("flat K (no decay)", {"k_init": best["k_final"]})):
        ll = score({**best, **kw})
        print(f"  {label:<22}{ll:.5f}  ({ll-best_ll:+.5f})")
