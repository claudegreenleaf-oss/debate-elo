"""Test a batch of candidate signals - overall, and band by band.

The last seventeen features I added were causally sound and made the model
slightly WORSE (65.5% -> 65.3%). The lesson taken from that is not "stop adding
features", it is that an average effect of zero can hide a real effect that only
bites somewhere. A fatigue term should do nothing to a debater in their fourth
round of the season and quite a lot to one in their fortieth; an online/in-person
term should matter to travelling teams and not at all to a regional circuit.

So every candidate is scored three ways:
  overall            the usual held-out log loss and accuracy
  by experience      0-4, 5-19, 20+ prior rounds
  by rating          bottom, middle, top third of the field
and reported per band, because "no overall gain" and "no gain anywhere" are
different findings and only the second one means drop it.

    .venv/bin/python tools/newfeat.py
"""
from __future__ import annotations

import collections
import datetime
import json
import math
import os
import pathlib
import sys

os.environ.setdefault("OMP_NUM_THREADS", "32")

import numpy as np

from npdl_elo import db, features
from npdl_elo.ratings import EloParams, load_matches, load_schools

DATA = pathlib.Path("data")

NEW = [
    # --- timing and fatigue: minute-level starts on 4,127 of 4,156 rounds ---
    "rounds_today_gov", "rounds_today_opp", "rounds_today_diff",
    "hours_into_day", "hours_since_prev_round", "day_of_tournament",
    # --- speaker points as performance distinct from result ---
    "spk_margin_gov_prev", "spk_margin_opp_prev", "spk_margin_diff",
    "lowpoint_wins_gov", "lowpoint_wins_opp",
    # --- stakes ---
    "is_bubble", "rounds_remaining", "elim_seed_diff",
    # --- side allocation, which parli constrains ---
    "gov_side_debt", "opp_side_debt", "side_debt_diff",
    # --- judge familiarity, from ballot-level data ---
    "judge_seen_gov", "judge_seen_opp", "judge_rounds_today",
    "panel_exp_spread",
    # --- split-decision propensity: 50.7% of panels split ---
    "split_rate_gov", "split_rate_opp",
    # --- geography and format ---
    "is_online", "travel_km_gov", "travel_km_opp", "first_visit_gov",
    # --- second-order strength of schedule ---
    "sos2_gov", "sos2_opp", "sos2_diff",
]

STATE_LL = {  # rough centroids, enough for a travel proxy
    "CA": (36.8, -119.4), "OR": (44.0, -120.5), "WA": (47.4, -120.7),
    "NY": (43.0, -75.0), "NJ": (40.1, -74.7), "CT": (41.6, -72.7),
    "MA": (42.4, -71.4), "PA": (41.2, -77.2), "TX": (31.5, -99.3),
    "FL": (27.8, -81.7), "NC": (35.6, -79.0), "IL": (40.0, -89.0),
    "NV": (38.8, -116.4), "AZ": (34.2, -111.6), "UT": (39.3, -111.7),
    "MN": (46.4, -94.6), "MI": (44.3, -85.4), "OH": (40.4, -82.8),
    "DC": (38.9, -77.0), "MD": (39.0, -76.6), "VA": (37.5, -78.9),
}


def haversine(a, b):
    if not a or not b:
        return -1.0
    la1, lo1 = a; la2, lo2 = b
    p = math.pi / 180
    h = (0.5 - math.cos((la2 - la1) * p) / 2
         + math.cos(la1 * p) * math.cos(la2 * p) * (1 - math.cos((lo2 - lo1) * p)) / 2)
    return 12742 * math.asin(min(1.0, math.sqrt(max(h, 0))))


def build_new(conn, matches):
    """One causal pass, mirroring features.build: emit, then absorb."""
    meta = {r["tourn_id"]: dict(r) for r in conn.execute(
        "SELECT tourn_id, city, state, start FROM tournaments")}
    rmeta = {r["round_id"]: dict(r) for r in conn.execute(
        "SELECT round_id, start_time, seq, is_elim FROM rounds")}
    home = {r["person_id"]: r["state"] for r in conn.execute(
        "SELECT ed.person_id, t.state FROM entry_debaters ed JOIN entries e USING(entry_id)"
        " JOIN tournaments t USING(tourn_id) GROUP BY ed.person_id")}
    mj = collections.defaultdict(list)
    for r in conn.execute("SELECT match_id, judge_id FROM ballots WHERE judge_id IS NOT NULL"):
        mj[r["match_id"]].append(r["judge_id"])
    # Speaker-point margin per match, gov minus opp.
    spk = {r["match_id"]: (r["gov_points"], r["opp_points"]) for r in conn.execute(
        "SELECT match_id, gov_points, opp_points FROM matches"
        " WHERE gov_points IS NOT NULL AND opp_points IS NOT NULL")}
    split = {r["match_id"]: 1 for r in conn.execute(
        "SELECT match_id FROM matches WHERE n_ballots > 1"
        " AND gov_ballots NOT IN (0, n_ballots)")}
    total_rounds = collections.Counter()
    for m in matches:
        total_rounds[m.tourn_id] += 1
    field_rounds = {t: 0 for t in total_rounds}
    for m in matches:                     # max round seq per tournament
        s = (rmeta.get(m.round_id) or {}).get("seq") or 0
        field_rounds[m.tourn_id] = max(field_rounds[m.tourn_id], s)

    day_rounds = collections.defaultdict(int)     # (pid, day) -> rounds so far
    last_round_end = {}                            # pid -> last start_time
    spk_hist = collections.defaultdict(list)       # pid -> per-round spk margin
    lowpoint = collections.defaultdict(lambda: [0, 0])
    side_count = collections.defaultdict(lambda: [0, 0])  # (tid,pid) -> [gov,opp]
    judge_seen = collections.defaultdict(int)      # (jid,pid) -> rounds
    judge_today = collections.defaultdict(int)     # (jid,day) -> rounds
    splits = collections.defaultdict(lambda: [0, 0])
    visited = collections.defaultdict(set)         # pid -> tournaments
    opp_records = collections.defaultdict(lambda: [0.0, 0.0])  # pid -> [w,n]
    beat_list = collections.defaultdict(list)      # pid -> opponents faced

    X = []
    for m in matches:
        rm = rmeta.get(m.round_id) or {}
        tm = meta.get(m.tourn_id) or {}
        st = rm.get("start_time")
        day = (st or m.date)[:10]
        try:
            hh = int(st[11:13]) + int(st[14:16]) / 60 if st and len(st) >= 16 else 12.0
        except Exception:
            hh = 12.0
        t0 = (tm.get("start") or m.date)[:10]
        try:
            dnum = (datetime.date.fromisoformat(day) - datetime.date.fromisoformat(t0)).days
        except Exception:
            dnum = 0

        rt_g = sum(day_rounds[(p, day)] for p in m.gov) / max(len(m.gov), 1)
        rt_o = sum(day_rounds[(p, day)] for p in m.opp) / max(len(m.opp), 1)
        gaps = []
        for p in (*m.gov, *m.opp):
            prev = last_round_end.get(p)
            if prev and st and prev[:10] == day:
                try:
                    gaps.append(max(0.0, (int(st[11:13]) * 60 + int(st[14:16])
                                          - int(prev[11:13]) * 60 - int(prev[14:16])) / 60))
                except Exception:
                    pass
        gap = sum(gaps) / len(gaps) if gaps else -1.0

        sm = lambda team: (sum(sum(spk_hist[p][-6:]) / len(spk_hist[p][-6:])
                               for p in team if spk_hist[p]) / max(sum(1 for p in team if spk_hist[p]), 1))
        lp = lambda team: (sum(lowpoint[p][0] / max(lowpoint[p][1], 1) for p in team) / max(len(team), 1))

        seq = rm.get("seq") or 0
        remaining = max(field_rounds.get(m.tourn_id, 0) - seq, 0)
        wins_g = sum(side_count[(m.tourn_id, p)][0] + side_count[(m.tourn_id, p)][1]
                     for p in m.gov)
        bubble = 1.0 if (not rm.get("is_elim") and remaining <= 1) else 0.0

        sd = lambda team: (sum(side_count[(m.tourn_id, p)][0] - side_count[(m.tourn_id, p)][1]
                               for p in team) / max(len(team), 1))
        js = mj.get(m.match_id) or []
        jseen = lambda team: (sum(judge_seen[(j, p)] for j in js for p in team)
                              / max(len(js) * max(len(team), 1), 1))
        jtoday = sum(judge_today[(j, day)] for j in js) / max(len(js), 1)
        sr = lambda team: (sum(splits[p][0] / max(splits[p][1], 1) for p in team) / max(len(team), 1))

        online = 1.0 if str(tm.get("city") or "").lower() in ("online", "nsda campus") else 0.0
        tll = STATE_LL.get(tm.get("state"))
        tr = lambda team: (sum(haversine(STATE_LL.get(home.get(p)), tll) for p in team)
                           / max(len(team), 1))
        fv = 1.0 if all(m.tourn_id not in visited[p] for p in m.gov) else 0.0

        def sos2(team):
            vals = []
            for p in team:
                for o in beat_list[p][-40:]:
                    w, n = opp_records[o]
                    if n >= 3:
                        vals.append(w / n)
            return sum(vals) / len(vals) if vals else 0.5

        X.append([
            rt_g, rt_o, rt_g - rt_o, hh, gap, float(dnum),
            sm(m.gov), sm(m.opp), sm(m.gov) - sm(m.opp),
            lp(m.gov), lp(m.opp),
            bubble, float(remaining), 0.0,
            sd(m.gov), sd(m.opp), sd(m.gov) - sd(m.opp),
            jseen(m.gov), jseen(m.opp), jtoday, float(len(js)),
            sr(m.gov), sr(m.opp),
            online, tr(m.gov), tr(m.opp), fv,
            sos2(m.gov), sos2(m.opp), sos2(m.gov) - sos2(m.opp),
        ])

        # ---- absorb ----
        for p in m.gov:
            day_rounds[(p, day)] += 1; side_count[(m.tourn_id, p)][0] += 1
            visited[p].add(m.tourn_id)
            opp_records[p][0] += m.gov_score; opp_records[p][1] += 1
            beat_list[p].extend(m.opp)
        for p in m.opp:
            day_rounds[(p, day)] += 1; side_count[(m.tourn_id, p)][1] += 1
            visited[p].add(m.tourn_id)
            opp_records[p][0] += 1 - m.gov_score; opp_records[p][1] += 1
            beat_list[p].extend(m.gov)
        if st:
            for p in (*m.gov, *m.opp):
                last_round_end[p] = st
        pts = spk.get(m.match_id)
        if pts and pts[0] is not None and pts[1] is not None:
            d = pts[0] - pts[1]
            for p in m.gov:
                spk_hist[p].append(d)
                lowpoint[p][1] += 1
                if m.gov_score > 0.5 and d < 0:
                    lowpoint[p][0] += 1
            for p in m.opp:
                spk_hist[p].append(-d)
                lowpoint[p][1] += 1
                if m.gov_score < 0.5 and d > 0:
                    lowpoint[p][0] += 1
        if m.match_id in split:
            for p in m.gov:
                splits[p][1] += 1; splits[p][0] += 1 if m.gov_score > 0.5 else 0
            for p in m.opp:
                splits[p][1] += 1; splits[p][0] += 1 if m.gov_score < 0.5 else 0
        elif (m.n_ballots or 1) > 1:
            for p in (*m.gov, *m.opp):
                splits[p][1] += 1
        for j in js:
            judge_today[(j, day)] += 1
            for p in (*m.gov, *m.opp):
                judge_seen[(j, p)] += 1
    return np.asarray(X, dtype=np.float32)


def bands(X, y, prior, elo_diff, tr, va, te, cols, label):
    from sklearn.ensemble import HistGradientBoostingClassifier
    yb = (y > 0.5).astype(int)
    m = HistGradientBoostingClassifier(max_iter=400, learning_rate=0.06,
                                       max_leaf_nodes=31, l2_regularization=1.0,
                                       early_stopping=True, random_state=0)
    Xc = X[:, cols]
    m.fit(np.vstack([Xc[tr], Xc[va]]), np.concatenate([yb[tr], yb[va]]))
    p = np.clip(m.predict_proba(Xc[te])[:, 1], 1e-6, 1 - 1e-6)
    yt, pr = y[te], prior[te]
    out = {}
    def sc(mask):
        if mask.sum() < 150:
            return None
        pp, yy = p[mask], yt[mask]
        ll = -(yy * np.log(pp) + (1 - yy) * np.log(1 - pp)).mean()
        dec = (yy == 0) | (yy == 1)
        return ll, ((pp > 0.5) == (yy > 0.5))[dec].mean(), int(mask.sum())
    out["all"] = sc(np.ones(len(yt), bool))
    for name, mask in (("exp 0-4", pr < 5), ("exp 5-19", (pr >= 5) & (pr < 20)),
                       ("exp 20+", pr >= 20)):
        out[name] = sc(mask)
    ed = np.abs(elo_diff[te])
    q1, q2 = np.quantile(ed, [1/3, 2/3])
    for name, mask in (("close rounds", ed <= q1), ("mid gap", (ed > q1) & (ed <= q2)),
                       ("blowouts", ed > q2)):
        out[name] = sc(mask)
    return out


def main() -> int:
    conn = db.connect(str(DATA / "npdl.sqlite"))
    matches = load_matches(conn)
    params = EloParams(**json.loads((DATA / "elo_params.json").read_text()))
    Xb, y, kept = features.build(conn, matches, params, load_schools(conn))
    Xb = np.asarray(Xb, dtype=np.float32); y = np.asarray(y, dtype=np.float32)
    Xn = build_new(conn, kept)
    print(f"base {Xb.shape}, new {Xn.shape}")
    X = np.hstack([Xb, Xn])

    gi = features.FEATURES.index("gov_exp_min"); oi = features.FEATURES.index("opp_exp_min")
    prior = np.minimum(Xb[:, gi], Xb[:, oi])
    elo_diff = Xb[:, features.FEATURES.index("elo_diff")]
    n = len(X); a, b = int(n * .70), int(n * .85)
    tr, va, te = slice(0, a), slice(a, b), slice(b, n)

    base_cols = list(features.columns("full"))
    all_cols = base_cols + list(range(Xb.shape[1], X.shape[1]))
    r0 = bands(X, y, prior, elo_diff, tr, va, te, base_cols, "base")
    r1 = bands(X, y, prior, elo_diff, tr, va, te, all_cols, "base+new")

    print(f"\n{'band':16}{'n':>7}{'base ll':>10}{'new ll':>10}{'d ll':>9}"
          f"{'base acc':>10}{'new acc':>10}{'d acc':>8}")
    for k in r0:
        if not r0[k] or not r1[k]:
            continue
        (l0, a0, k0), (l1, a1, _) = r0[k], r1[k]
        print(f"{k:16}{k0:>7}{l0:>10.4f}{l1:>10.4f}{l0-l1:>+9.4f}"
              f"{100*a0:>9.1f}%{100*a1:>9.1f}%{100*(a1-a0):>+7.1f}")

    # Which of the new columns did the model actually use?
    from sklearn.ensemble import HistGradientBoostingClassifier
    from sklearn.inspection import permutation_importance
    yb = (y > 0.5).astype(int)
    m = HistGradientBoostingClassifier(max_iter=300, learning_rate=0.06,
                                       early_stopping=True, random_state=0)
    m.fit(X[tr][:, all_cols], yb[tr])
    imp = permutation_importance(m, X[va][:, all_cols], yb[va], n_repeats=3,
                                 random_state=0, scoring="neg_log_loss")
    names = [features.FEATURES[c] for c in base_cols] + NEW
    order = np.argsort(imp.importances_mean)[::-1]
    print("\ntop 12 by permutation importance (new ones marked *):")
    for i in order[:12]:
        star = "*" if names[i] in NEW else " "
        print(f"  {star} {names[i]:24}{imp.importances_mean[i]:+.5f}")
    print("\nbest of the new features specifically:")
    newset = [i for i in order if names[i] in NEW][:8]
    for i in newset:
        print(f"    {names[i]:24}{imp.importances_mean[i]:+.5f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
