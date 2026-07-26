"""Is panel_exp too low - and is that why elimination rounds move ratings less?

A 3-judge panel reports a fractional score, so it is the AVERAGE of three
judges rather than the sum. Under independent judges a panel is three
observations and should count as three rounds (panel_exp 1.0); the fitted 0.25
makes it worth 1.32, which is the fit saying judges who watch the same debate
agree far more than chance.

This matters because it is the real reason elimination rounds move ratings
less than prelims, which looks wrong and half is. Measured per update: panels
produce ~0.27 of surprise against ~0.40 for a single judge, and that holds in
PRELIM panels too - so it is a panel effect, not an elimination effect, and
elim_weight is the wrong lever for it.

Scored on all ten rolling windows rather than one era, because picking on a
single era is how several earlier candidates got margins that did not survive.
"""
import sys, json, dataclasses, itertools, os; sys.path.insert(0, "tools")
from concurrent.futures import ProcessPoolExecutor
import numpy as np, coldstart as cs
from npdl_elo.ratings import EloParams, load_speaks, run_elo

_G = {}
def _init():
    _G["ctx"] = cs.Ctx(); _G["z"] = load_speaks(_G["ctx"].conn)
    _G["P"] = EloParams(**json.load(open("data/elo_params.json")))
    d = sorted({m.date[:10] for m in _G["ctx"].matches if m.date})
    _G["cuts"] = [d[int(len(d) * f)] for f in np.arange(0.45, 0.96, 0.05)]

def _run(job):
    pe, ew = job
    ctx, z = _G["ctx"], _G["z"]
    P = dataclasses.replace(_G["P"], panel_exp=pe, elim_weight=ew)
    accs, lls = [], []
    for cut in _G["cuts"]:
        y, m0 = int(cut[:4]), int(cut[5:7]) + 6
        end = f"{y + (m0 - 1) // 12}-{(m0 - 1) % 12 + 1:02d}-01"
        _, pr = run_elo(ctx.matches, P, predict_from=cut, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        sel = [q for q in pr if cut <= q.match.date[:10] < end]
        st = cs.evaluate.metrics(sel)
        if st.get("n", 0) >= 500:
            accs.append(st["accuracy"]); lls.append(st["log_loss"])
    return pe, ew, float(np.mean(lls)), float(np.mean(accs)), accs

grid = list(itertools.product((0.25, 0.5, 0.75, 1.0), (0.5, 1.0)))
if __name__ == "__main__":
    with ProcessPoolExecutor(min(8, os.cpu_count()), initializer=_init) as ex:
        res = list(ex.map(_run, grid))
    base = next(r for r in res if r[0] == 0.25 and r[1] == 0.5)
    print(f"  {'panel_exp':>10}{'elim_weight':>13}{'mean LL':>10}{'mean acc':>10}"
          f"{'vs current':>12}{'windows':>10}")
    for pe, ew, ll, acc, accs in sorted(res, key=lambda r: -r[3]):
        better = sum(1 for a, b in zip(accs, base[4]) if a > b)
        tag = "  <- current" if (pe, ew) == (0.25, 0.5) else ""
        print(f"  {pe:>10}{ew:>13}{ll:>10.4f}{100*acc:>9.2f}%"
              f"{100*(acc-base[3]):>+11.2f}pp{better:>6}/{len(accs)}{tag}")
