"""Does a top riser actually keep rising? The check the roadmap item asked for.

npdl_elo/movers.py ships a "velocity" metric and a top-100 riser/faller list
per season. A metric like that is worthless until it is shown to predict
something outside the window it was computed on - otherwise "top riser" is
just "had a good three rounds", which is exactly the failure mode the shrinkage
term exists to avoid.

First attempt at this script anchored "the following two months" on each
season's own LAST active date (its final tournament, typically nationals in
June). That is the wrong test: parli has a real off-season, so two months
after a season ends is mostly July and August, when almost nobody is
competing - only 6 of 500 candidate riser-season rows had any follow-up
rounds at all, which is a sample size problem, not a finding.

The tracker's actual job is to be read WHILE a season is live - "who is
rising right now" - so this tests it that way: pick a date partway through
each season (CHECKPOINT_FRAC of the way through that season's rounds,
chronologically), rank everyone by velocity using only what had happened by
then, and check what happened in the FOLLOW_DAYS after the checkpoint, which
lands squarely in the rest of the same season for almost everyone still
competing. Compared against a matched control group: debaters from the same
season, within RATING_BAND of the same pre-checkpoint rating and ROUNDS_BAND
of the same round count, who are in neither the top nor the bottom 100 by
velocity.

Every (window, shrink_k) candidate is scored this way and results are pooled
across several past seasons, because a single season is noisy - the same
reason `tools/cs_rolling.py` scores multiple cuts rather than one.

If risers do not clearly outperform their matched controls, that is reported
as a negative result, not hidden - the module docstring in movers.py says so
and the shipped constants are whichever candidate actually clears the bar.

    .venv/bin/python tools/movers_validate.py
"""
from __future__ import annotations

import datetime as _dt
import json
import sys

sys.path.insert(0, ".")

from npdl_elo import db
from npdl_elo.ratings import (EloParams, load_leagues, load_matches,
                              load_schools, load_speaks, run_elo)

DATA = "data"
CHECKPOINT_FRAC = 0.6    # how far through the season's rounds the snapshot sits
FOLLOW_DAYS = 60
RATING_BAND = 75.0
ROUNDS_BAND = 6
MIN_ROUNDS_SO_FAR = 3
TOP_N = 100
CANDIDATE_SHRINK_K = [3.0, 5.0, 10.0, 15.0, 25.0, 40.0]
CANDIDATE_WINDOWS = ["to_date", 30, 60, 90]


def _date(s):
    return _dt.date.fromisoformat(s)


def windows_for(rows, ref):
    """rows: (date, delta) for one person, already filtered to <= ref and to
    the season being scored. Returns d30/n30/d60/n60/d90/n90/d_all/n_all."""
    acc = {w: [0.0, 0] for w in (30, 60, 90)}
    d_all, n_all = 0.0, 0
    for date_s, delta in rows:
        d_all += delta
        n_all += 1
        days_ago = (ref - _date(date_s)).days
        if days_ago < 0:
            continue
        for w in (30, 60, 90):
            if days_ago <= w:
                acc[w][0] += delta
                acc[w][1] += 1
    return acc, d_all, n_all


def velocity(delta, n, k):
    return delta / (n + k)


def evaluate_season(season, hist, results):
    """hist: pid -> [(date, season, delta)]; results: pid -> [(date, season, score)].

    Returns {(window, k): (riser_wp_list, ctrl_wp_list, riser_dr_list, ctrl_dr_list)}.
    """
    season_dates = sorted(d for rows in hist.values() for d, s, _ in rows if s == season)
    if len(season_dates) < 20:
        return {}
    checkpoint = season_dates[int(len(season_dates) * CHECKPOINT_FRAC)]
    ref_d = _date(checkpoint)

    summary, before_ckpt = {}, {}
    for pid, rows in hist.items():
        season_rows = [(d, delta) for d, s, delta in rows if s == season and d <= checkpoint]
        if len(season_rows) < MIN_ROUNDS_SO_FAR:
            continue
        acc, d_all, n_all = windows_for(season_rows, ref_d)
        summary[pid] = {
            "d30": acc[30][0], "n30": acc[30][1],
            "d60": acc[60][0], "n60": acc[60][1],
            "d90": acc[90][0], "n90": acc[90][1],
            "d_all": d_all, "n_all": n_all,
        }
        # Rating BEFORE the first round counted: base rating plus every prior
        # season's carry-adjusted rounds, approximated here by every delta this
        # person has ever earned before the checkpoint (good enough to band-match
        # on; it is not the published rating, just a matching key).
        before_ckpt[pid] = 1500.0 + sum(
            delta for d, s, delta in rows if d <= checkpoint) - d_all

    out = {}
    for window in CANDIDATE_WINDOWS:
        dkey, nkey = (("d_all", "n_all") if window == "to_date"
                     else (f"d{window}", f"n{window}"))
        for k in CANDIDATE_SHRINK_K:
            ranked = sorted(summary.items(),
                            key=lambda kv: -velocity(kv[1][dkey], kv[1][nkey], k))
            top_ids = {pid for pid, _ in ranked[:TOP_N]}
            bot_ids = {pid for pid, _ in ranked[-TOP_N:]}

            riser_wp, riser_dr, ctrl_wp, ctrl_dr = [], [], [], []
            for pid in top_ids:
                s = summary[pid]
                mwp, dr = follow_up(pid, checkpoint, hist, results)
                if mwp is None:
                    continue
                riser_wp.append(mwp)
                riser_dr.append(dr)

                pool = [o_pid for o_pid, o in summary.items()
                       if o_pid not in top_ids and o_pid not in bot_ids
                       and abs(before_ckpt[o_pid] - before_ckpt[pid]) <= RATING_BAND
                       and abs(o["n_all"] - s["n_all"]) <= ROUNDS_BAND]
                cwp_vals, cdr_vals = [], []
                for o_pid in pool:
                    o_mwp, o_dr = follow_up(o_pid, checkpoint, hist, results)
                    if o_mwp is not None:
                        cwp_vals.append(o_mwp)
                        cdr_vals.append(o_dr)
                if cwp_vals:
                    ctrl_wp.append(sum(cwp_vals) / len(cwp_vals))
                    ctrl_dr.append(sum(cdr_vals) / len(cdr_vals))
            out[(window, k)] = (riser_wp, ctrl_wp, riser_dr, ctrl_dr)
    return out


def follow_up(pid, checkpoint, hist, results):
    """(mean score, total rating delta) strictly after checkpoint, within FOLLOW_DAYS."""
    lo = _date(checkpoint)
    hi = lo + _dt.timedelta(days=FOLLOW_DAYS)
    scores = [sc for d, _s, sc in results.get(pid, []) if lo < _date(d) <= hi]
    if not scores:
        return None, 0.0
    deltas = [delta for d, _s, delta in hist.get(pid, []) if lo < _date(d) <= hi]
    return sum(scores) / len(scores), sum(deltas)


def main():
    conn = db.connect(f"{DATA}/npdl.sqlite")
    params = EloParams(**json.load(open(f"{DATA}/elo_params.json")))

    matches = load_matches(conn)
    state, _ = run_elo(matches, params, record_rounds=True,
                       schools=load_schools(conn), leagues=load_leagues(conn),
                       speaks=load_speaks(conn))
    by_id = {m.match_id: m for m in matches}

    hist: dict[int, list] = {}
    results: dict[int, list] = {}
    for rec in state.rounds:
        m = by_id[rec.match_id]
        hist.setdefault(rec.person_id, []).append(
            (m.date[:10], m.season, rec.shown_after - rec.shown_before))
        score = m.gov_score if rec.side == "G" else 1.0 - m.gov_score
        results.setdefault(rec.person_id, []).append((m.date[:10], m.season, score))

    seasons = sorted({s for rows in hist.values() for _, s, _ in rows})
    eval_seasons = seasons[-7:]   # recent seasons; the checkpoint sits mid-season
                                  # so even the "current" one usually qualifies
    print(f"seasons in data: {seasons}")
    print(f"evaluating on: {eval_seasons}, checkpoint at {CHECKPOINT_FRAC:.0%} "
         f"of each season's rounds, follow-up window {FOLLOW_DAYS} days")

    pooled: dict[tuple, list] = {(w, k): [[], [], [], []]
                                 for w in CANDIDATE_WINDOWS for k in CANDIDATE_SHRINK_K}
    for season in eval_seasons:
        per = evaluate_season(season, hist, results)
        for key, (rwp, cwp, rdr, cdr) in per.items():
            pooled[key][0] += rwp
            pooled[key][1] += cwp
            pooled[key][2] += rdr
            pooled[key][3] += cdr

    def mean(xs):
        return sum(xs) / len(xs) if xs else float("nan")

    def sd(xs):
        if len(xs) < 2:
            return float("nan")
        m = mean(xs)
        return (sum((x - m) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5

    print()
    print(f"{'window':>8}{'shrink_k':>10}{'n':>6}{'riser_wp':>10}{'ctrl_wp':>10}"
         f"{'diff_wp':>9}{'se':>8}{'riser_dR':>10}{'ctrl_dR':>10}{'diff_dR':>9}")
    best = None
    for window in CANDIDATE_WINDOWS:
        for k in CANDIDATE_SHRINK_K:
            rwp, cwp, rdr, cdr = pooled[(window, k)]
            if len(rwp) < 10:
                continue
            diffs = [a - b for a, b in zip(rwp, cwp)]
            r_wp, c_wp = mean(rwp), mean(cwp)
            r_dr, c_dr = mean(rdr), mean(cdr)
            se = sd(diffs) / max(len(diffs), 1) ** 0.5
            print(f"{str(window):>8}{k:>10.1f}{len(rwp):>6}{r_wp:>10.3f}{c_wp:>10.3f}"
                 f"{r_wp - c_wp:>9.3f}{se:>8.3f}{r_dr:>10.2f}{c_dr:>10.2f}{r_dr - c_dr:>9.2f}")
            score = mean(diffs)
            if best is None or score > best[0]:
                best = (score, window, k, len(rwp), r_wp, c_wp, r_dr, c_dr, se)

    print()
    if best:
        score, window, k, n, r_wp, c_wp, r_dr, c_dr, se = best
        z = score / se if se == se and se > 0 else float("nan")
        print(f"best by pooled win-rate margin: window={window} shrink_k={k} "
             f"margin={score:+.4f} (se={se:.4f}, z={z:.2f}, n riser-season rows={n})")
        print(f"  riser follow-up win rate {r_wp:.3f} vs matched-control {c_wp:.3f}")
        print(f"  riser follow-up rating change {r_dr:+.2f} vs matched-control {c_dr:+.2f}")
    else:
        print("no candidate produced comparable groups (n >= 10)")


if __name__ == "__main__":
    main()
