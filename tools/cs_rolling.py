"""Have we overfit? Rolling-origin backtest, no selection anywhere.

Every number quoted this session came from one of two eras that were then
looked at over and over while choosing between candidates. That process
inflates whatever margin it reports. This does not choose anything: it fixes
two configurations - the one that shipped before this session, and the one
live now - and scores both at eleven successive cut points. Each cut trains on
everything before it and is scored on the six months after it.

If the gain is real it shows up at most cuts. If it was selection noise it will
be scattered, and the mean will be near zero.
"""
import sys, json, dataclasses; sys.path.insert(0, "tools")
import numpy as np, coldstart as cs
from npdl_elo.ratings import EloParams, load_speaks, run_elo

ctx = cs.Ctx(); z = load_speaks(ctx.conn)
LIVE = EloParams(**json.load(open("data/elo_params.json")))
# What was published before any of this session's work.
BEFORE = EloParams(k_init=72.0, k_final=32.0, k_tau=90.0, side_adv=-10.0,
    panel_exp=0.25, season_carry=1.15, elim_weight=0.5, partner_alpha=0.8,
    mismatch_damp=1.0, motion_shrink=50.0, field_exp=0.25, prior_kappa=0.0,
    margin_weight=0.6, margin_ramp=20.0, judge_exp_weight=0.0,
    judge_parli_weight=3.0, time_k=0.15, time_cap=3.0, home_league_adj=50.0)

dates = sorted({m.date[:10] for m in ctx.matches if m.date})
cuts = [dates[int(len(dates) * f)] for f in np.arange(0.45, 0.96, 0.05)]

print(f"  {'from':<12}{'n':>7}{'before LL':>11}{'live LL':>9}{'d LL':>9}"
      f"{'before acc':>12}{'live acc':>10}{'d acc':>8}")
dl, da = [], []
for cut in cuts:
    end = None
    # score the six months following the cut, so each window is comparable
    y, m0 = int(cut[:4]), int(cut[5:7]) + 6
    end = f"{y + (m0 - 1) // 12}-{(m0 - 1) % 12 + 1:02d}-01"
    res = {}
    for name, P in (("before", BEFORE), ("live", LIVE)):
        _, pr = run_elo(ctx.matches, P, predict_from=cut, schools=ctx.schools,
                        leagues=ctx.leagues, speaks=z)
        sel = [q for q in pr if cut <= q.match.date[:10] < end]
        res[name] = cs.evaluate.metrics(sel)
    if res["before"].get("n", 0) < 500:
        continue
    b, l = res["before"], res["live"]
    dl.append(l["log_loss"] - b["log_loss"])
    da.append(l["accuracy"] - b["accuracy"])
    print(f"  {cut:<12}{b['n']:>7,}{b['log_loss']:>11.4f}{l['log_loss']:>9.4f}"
          f"{dl[-1]:>+9.4f}{100*b['accuracy']:>11.2f}%{100*l['accuracy']:>9.2f}%"
          f"{100*da[-1]:>+7.2f}%")

dl, da = np.array(dl), np.array(da)
print(f"\n  {len(dl)} windows")
print(f"  log loss  mean {dl.mean():+.4f}  better in {(dl<0).sum()}/{len(dl)}")
print(f"  accuracy  mean {100*da.mean():+.2f}pp  better in {(da>0).sum()}/{len(da)}")
t = da.mean() / (da.std(ddof=1) / np.sqrt(len(da))) if len(da) > 1 else float("nan")
print(f"  accuracy t across windows: {t:+.2f}  (windows overlap, so this is"
      f"\n  optimistic, but a real effect should still be clearly positive)")
