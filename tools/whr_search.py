"""Grid-search WHR hyperparameters, then compare all three engines."""
import itertools, json, logging, os, sys, time
from concurrent.futures import ProcessPoolExecutor

logging.basicConfig(level=logging.WARNING)
sys.path.insert(0, os.path.expanduser("~/debate-elo"))

from npdl_elo import db, evaluate
from npdl_elo.ratings import EloParams, load_matches
from npdl_elo.whr import WHRParams

CONN = db.connect(os.path.expanduser("~/debate-elo/data/npdl.sqlite"))
MATCHES = load_matches(CONN)
VAL_START, TEST_START = evaluate.split_eras(MATCHES)

GRID = {
    "w2":            [1e-5, 5e-5, 2e-4, 6e-4, 2e-3],
    "side_adv":      [-30.0, -20.0, -10.0, 0.0],
    "virtual_games": [0.5, 1.0, 2.0, 4.0],
    "prior_var":     [0.5, 1.0, 2.0],
}


def score(combo):
    """Validation-era log loss for one configuration."""
    p = WHRParams(**combo, iterations=150, tolerance=1e-5)
    t0 = time.time()
    preds = evaluate.evaluate_whr(
        MATCHES, p, VAL_START, block_days=7, init_iters=150, warm_iters=8)
    preds = [x for x in preds if x.match.date[:10] < TEST_START]
    st = evaluate.metrics(preds, min_games=3)
    return {"params": combo, "n": st.get("n", 0),
            "log_loss": st.get("log_loss"), "accuracy": st.get("accuracy"),
            "secs": round(time.time() - t0, 1)}


if __name__ == "__main__":
    combos = [dict(zip(GRID, v)) for v in itertools.product(*GRID.values())]
    workers = int(os.environ.get("WORKERS", "96"))
    print(f"{len(MATCHES):,} matches | validation {VAL_START} | test {TEST_START}")
    print(f"searching {len(combos)} WHR configs on {workers} workers ...", flush=True)
    t0 = time.time()
    out = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for i, r in enumerate(ex.map(score, combos), 1):
            out.append(r)
            if i % 25 == 0:
                best = min((x["log_loss"] for x in out if x["log_loss"]), default=None)
                print(f"  {i}/{len(combos)}  best {best:.5f}", flush=True)
    out = [x for x in out if x["log_loss"]]
    out.sort(key=lambda x: x["log_loss"])
    print(f"\ndone in {time.time()-t0:.0f}s. Top WHR configs (validation):")
    for r in out[:10]:
        p = r["params"]
        print(f"  {r['log_loss']:.5f}  acc {r['accuracy']*100:5.2f}%  "
              f"w2={p['w2']:<8g} side={p['side_adv']:>+5.0f} "
              f"virt={p['virtual_games']:<4} prior={p['prior_var']:<4} ({r['secs']}s)")
    json.dump(out, open(os.path.expanduser("~/debate-elo/data/whr_search.json"), "w"), indent=1)
