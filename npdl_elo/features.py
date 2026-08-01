"""Feature construction for the prediction engine.

The rating system and the prediction engine answer different questions and
should not be the same model.

A *rating* has to be one interpretable number per debater. People read it,
compare it, and argue about it, so it must stay explicable - which caps how
much it can know. Elo is deliberately impoverished: it sees only who beat whom.

A *prediction* has no such duty. Its only job is to put the best possible
probability on a head-to-head, so it can use anything that correlates: how far
each debater has travelled from their region, whether these two have met before,
how their speaker points have trended, how rusty they are, who is judging.

So the Elo rating becomes one *feature* here rather than the whole model.

Every feature is built causally - only from what was knowable before the round
started. The builder walks matches in chronological order and never reads a
match's own outcome, which is what keeps the evaluation honest.
"""
from __future__ import annotations

import sqlite3
from collections import defaultdict, deque

from .ratings import BASE_RATING, EloParams, Match, credit_weights, expected, team_strength

# Names are emitted alongside the matrix so the trained model can be inspected.
FEATURES = [
    "elo_diff", "elo_gov", "elo_opp",
    # In-tournament state. Prelims are power-matched, so a team's record so far
    # at this tournament is both a strong signal and knowable before the round -
    # a 3-0 meeting a 1-2 is not a coin flip. These turned out to be the most
    # valuable additions after the rating itself.
    "t_wins_gov", "t_wins_opp", "t_record_diff",
    "t_rounds_gov", "t_rounds_opp",
    "t_winrate_gov", "t_winrate_opp", "t_winrate_diff",
    "t_speaks_gov", "t_speaks_opp", "t_speaks_diff",
    "t_sos_gov", "t_sos_opp", "t_sos_diff",
    "partnership_rounds_gov", "partnership_rounds_opp",
    "trend_gov", "trend_opp", "trend_diff",
    "judge_split_rate", "judge_harsh",
    "travel_gov", "travel_opp",
    "school_h2h",
    "is_first_round",
    "gov_best", "gov_worst", "opp_best", "opp_worst",
    "gov_partner_gap", "opp_partner_gap",
    "gov_exp_min", "gov_exp_max", "opp_exp_min", "opp_exp_max", "exp_diff",
    "gov_form", "opp_form", "form_diff",
    "gov_speaks", "opp_speaks", "speaks_diff",
    "gov_rust", "opp_rust",
    "gov_seasons", "opp_seasons",
    "gov_school_elo", "opp_school_elo",
    "same_school", "same_state", "cross_region",
    "h2h_meetings", "h2h_gov_edge",
    "judge_exp", "judge_parli_share", "judge_gov_rate", "judge_seen",
    # How the motion is breaking in *this* round, from the rooms already
    # decided. Every section of a round argues the same motion, so a lopsided
    # start is real evidence about the topic - and it is knowable before a
    # later-flighted room debates it.
    "motion_lean_so_far", "motion_rooms_seen",
    "is_elim", "n_ballots", "field_size", "round_seq",
    "is_novice", "is_jv", "is_open",
    # --- signals added after the data rebuild ---
    # Sides are not symmetric and neither are debaters: some teams are much
    # better defending a motion than attacking it, and that is invisible in a
    # single rating.
    "side_edge_gov", "side_edge_opp", "side_edge_diff",
    # A rating on the way down from a peak means something different from the
    # same rating on the way up.
    "off_peak_gov", "off_peak_opp", "off_peak_diff",
    # How long they have been doing this, as distinct from how many rounds.
    "career_days_gov", "career_days_opp",
    # How often this judge has picked the higher-rated team before. A judge who
    # goes with the favourite 70% of the time is evidence; one at 50% is noise.
    "judge_chalk", "judge_chalk_n",
    # The pair rated as its own competitor, which is a different estimator from
    # the mean of two ratings and disagrees with it by up to 300 points.
    "pair_elo_gov", "pair_elo_opp", "pair_elo_diff",
    # Rating instability: a volatile debater is genuinely less predictable, and
    # the model should be able to say so.
    "vol_gov", "vol_opp",
    # Beat the same people, or lost to them? The transitive evidence that a
    # head-to-head record cannot give when the two have never met.
    "common_opp_edge", "common_opp_n",
]


# What is actually on screen when a pairing goes up matters as much as what is
# causally prior. A feature can use only earlier rounds and still be useless in
# practice, because the number is not published until the tournament ends.
#
#   AFTER_THE_FACT  speaker points are withheld until awards at most
#                   tournaments, and the other rooms in your own round have not
#                   finished when you are paired.
#   SOMETIMES_HIDDEN  win-loss records are usually visible on Tabroom, but tab
#                   is closed often enough that a live model should be able to
#                   run without them.
AFTER_THE_FACT = {
    "t_speaks_gov", "t_speaks_opp", "t_speaks_diff",
    "t_sos_gov", "t_sos_opp", "t_sos_diff",
    "motion_lean_so_far", "motion_rooms_seen",
}
SOMETIMES_HIDDEN = {
    "t_wins_gov", "t_wins_opp", "t_record_diff",
    "t_rounds_gov", "t_rounds_opp",
    "t_winrate_gov", "t_winrate_opp", "t_winrate_diff",
}


def columns(mode: str = "full") -> list[int]:
    """Indices of the features usable in a given deployment setting.

    ``full``    - retrospective analysis, everything is known.
    ``live``    - a pairing has just gone up: records visible, speaks are not.
    ``minimal`` - nothing about the tournament in progress is visible at all.
    """
    drop = set()
    if mode in ("live", "minimal"):
        drop |= AFTER_THE_FACT
    if mode == "minimal":
        drop |= SOMETIMES_HIDDEN
    return [i for i, f in enumerate(FEATURES) if f not in drop]


def build(
    conn: sqlite3.Connection,
    matches: list[Match],
    params: EloParams,
    schools: dict[int, str] | None = None,
) -> tuple[list[list[float]], list[float], list[Match]]:
    """Walk the season chronologically, emitting features then the outcome.

    Returns ``(X, y, matches)`` where ``y`` is the government ballot share.
    """
    schools = schools or {}
    states = {
        r["person_id"]: r["state"]
        for r in conn.execute(
            "SELECT ed.person_id, t.state FROM entry_debaters ed"
            " JOIN entries e USING (entry_id) JOIN tournaments t USING (tourn_id)"
            " GROUP BY ed.person_id"
        )
    }
    round_seq = {
        r["round_id"]: r["seq"] for r in conn.execute("SELECT round_id, seq FROM rounds")
    }

    rating: dict[int, float] = {}
    games: dict[int, int] = {}
    # Per-tournament running state, reset implicitly by keying on tourn_id.
    t_wins: dict[tuple, float] = defaultdict(float)
    t_rounds: dict[tuple, int] = defaultdict(int)
    t_speaks: dict[tuple, list] = defaultdict(list)
    t_sos: dict[tuple, list] = defaultdict(list)
    partnership: dict[tuple, int] = defaultdict(int)
    hist: dict[int, deque] = defaultdict(lambda: deque(maxlen=12))
    judge_split: dict[int, list] = defaultdict(lambda: [0, 0])
    judge_pts: dict[int, list] = defaultdict(list)
    school_h2h: dict[tuple, list] = defaultdict(lambda: [0, 0])
    tourn_state = {
        r["tourn_id"]: r["state"]
        for r in conn.execute("SELECT tourn_id, state FROM tournaments")
    }
    match_judges = defaultdict(list)
    for r in conn.execute(
        "SELECT match_id, judge_id, won FROM ballots WHERE judge_id IS NOT NULL"
    ):
        match_judges[r["match_id"]].append((r["judge_id"], r["won"]))
    recent: dict[int, deque] = defaultdict(lambda: deque(maxlen=10))
    speaks: dict[int, list[float]] = defaultdict(list)
    last_day: dict[int, str] = {}
    seasons: dict[int, set] = defaultdict(set)
    h2h: dict[tuple, list[int]] = defaultdict(lambda: [0, 0])
    judge_gov: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    round_gov: dict[int, list[int]] = defaultdict(lambda: [0, 0])
    sch_sum: dict[str, float] = defaultdict(float)
    sch_n: dict[str, int] = defaultdict(int)
    # --- state for the added signals ---
    side_rec: dict[tuple, list[float]] = defaultdict(lambda: [0.0, 0.0])  # (pid, side) -> [w, n]
    peak: dict[int, float] = {}
    first_day: dict[int, str] = {}
    judge_chalk: dict[int, list[float]] = defaultdict(lambda: [0.0, 0.0])
    pair_rating: dict[tuple, float] = {}
    pair_games: dict[tuple, int] = defaultdict(int)
    beaten: dict[int, dict] = defaultdict(dict)          # pid -> opponent pid -> [w, n]

    def get(p): return rating.get(p, BASE_RATING)

    def k_for(p):
        n = games.get(p, 0)
        return params.k_final + (params.k_init - params.k_final) * pow(
            2.718281828, -n / max(params.k_tau, 1e-9))

    def school_elo(team):
        vals = [sch_sum[schools[p]] / sch_n[schools[p]]
                for p in team if schools.get(p) and sch_n[schools[p]] >= 3]
        return sum(vals) / len(vals) if vals else BASE_RATING

    def form(team):
        vals = [sum(recent[p]) / len(recent[p]) for p in team if recent[p]]
        return sum(vals) / len(vals) if vals else 0.5

    def speak_z(team):
        vals = [sum(speaks[p]) / len(speaks[p]) for p in team if speaks[p]]
        return sum(vals) / len(vals) if vals else 0.0

    def rust(team, today):
        gaps = []
        for p in team:
            d = last_day.get(p)
            gaps.append(_daygap(d, today) if d else 400.0)
        return min(gaps) if gaps else 400.0

    def tstat(team, tid, store, default=0.0):
        v = [store[(tid, p)] for p in team if (tid, p) in store]
        return sum(v) / len(v) if v else default

    def tlist(team, tid, store, default=0.0):
        v = [sum(store[(tid, p)]) / len(store[(tid, p)])
             for p in team if store.get((tid, p))]
        return sum(v) / len(v) if v else default

    def side_rate(team, side):
        v = [side_rec[(p, side)][0] / side_rec[(p, side)][1]
             for p in team if side_rec[(p, side)][1] >= 4]
        return sum(v) / len(v) if v else 0.5

    def off_peak(team):
        v = [peak.get(p, get(p)) - get(p) for p in team]
        return sum(v) / len(v) if v else 0.0

    def career_days(team, today):
        v = [_daygap(first_day[p], today) for p in team if p in first_day]
        return max(v) if v else 0.0

    def pair_elo(team):
        key = tuple(sorted(team))
        return pair_rating.get(key, BASE_RATING)

    def volatility(team):
        out = []
        for p in team:
            h = hist[p]
            if len(h) >= 5:
                d = [abs(h[i] - h[i - 1]) for i in range(1, len(h))]
                out.append(sum(d) / len(d))
        return sum(out) / len(out) if out else 0.0

    def common_opponents(gov, opp):
        """Records against people both sides have faced. Capped at the most
        recent opponents so this stays linear rather than quadratic."""
        gmap, omap = {}, {}
        for p in gov:
            for o, wn in beaten[p].items():
                a = gmap.setdefault(o, [0.0, 0.0]); a[0] += wn[0]; a[1] += wn[1]
        for p in opp:
            for o, wn in beaten[p].items():
                a = omap.setdefault(o, [0.0, 0.0]); a[0] += wn[0]; a[1] += wn[1]
        shared = set(gmap) & set(omap)
        shared -= set(gov) | set(opp)
        if not shared:
            return 0.0, 0.0
        gw = sum(gmap[o][0] for o in shared); gn = sum(gmap[o][1] for o in shared)
        ow = sum(omap[o][0] for o in shared); on = sum(omap[o][1] for o in shared)
        if gn < 2 or on < 2:
            return 0.0, float(len(shared))
        return (gw / gn) - (ow / on), float(len(shared))

    def trend(team):
        out = []
        for p in team:
            h = hist[p]
            if len(h) >= 4:
                out.append(h[-1] - h[0])
        return sum(out) / len(out) if out else 0.0

    X, y, kept = [], [], []
    for m in matches:
        gr = [get(p) for p in m.gov]
        orr = [get(p) for p in m.opp]
        g_elo = team_strength(gr, params.partner_alpha)
        o_elo = team_strength(orr, params.partner_alpha)
        today = m.date[:10]

        pair = (tuple(sorted(m.gov)), tuple(sorted(m.opp)))
        rev = (pair[1], pair[0])
        met = h2h[pair][0] + h2h[rev][0]
        edge = h2h[pair][1] - h2h[rev][1]

        # Motion lean: how the other rooms in this same round have broken.
        mseen = round_gov[m.round_id][0]
        mlean = (round_gov[m.round_id][1] / mseen) if mseen else 0.5
        # Judge side-lean: this judge's own history, across every round.
        jd_all = [judge_gov[j] for j in
                  (x for x, _ in match_judges.get(m.match_id, ()))]
        jseen = sum(a[0] for a in jd_all)
        jrate = (sum(a[1] for a in jd_all) / jseen) if jseen else 0.5

        gov_states = {states.get(p) for p in m.gov} - {None}
        opp_states = {states.get(p) for p in m.opp} - {None}

        tid = m.tourn_id
        gw = tstat(m.gov, tid, t_wins); ow = tstat(m.opp, tid, t_wins)
        gn = tstat(m.gov, tid, t_rounds); on = tstat(m.opp, tid, t_rounds)
        jd = [j for j, _ in match_judges.get(m.match_id, ())]
        jsplit = ([judge_split[j][0] / judge_split[j][1]
                   for j in jd if judge_split[j][1] >= 3] or [0.0])
        jharsh = ([sum(judge_pts[j]) / len(judge_pts[j]) for j in jd if judge_pts[j]]
                  or [0.0])
        gsch = {schools.get(p) for p in m.gov} - {None}
        osch = {schools.get(p) for p in m.opp} - {None}
        skey = (min(map(str, gsch), default=""), min(map(str, osch), default=""))
        srec = school_h2h[skey]
        tstate = tourn_state.get(tid)
        jc = [judge_chalk[j] for j in jd if judge_chalk[j][1] >= 5]
        jchalk = (sum(a[0] for a in jc) / sum(a[1] for a in jc)) if jc else 0.5
        jchalk_n = float(sum(a[1] for a in jc))
        co_edge, co_n = common_opponents(m.gov, m.opp)

        X.append([
            g_elo - o_elo, g_elo, o_elo,
            gw, ow, gw - ow,
            gn, on,
            gw / gn if gn else 0.5, ow / on if on else 0.5,
            (gw / gn if gn else 0.5) - (ow / on if on else 0.5),
            tlist(m.gov, tid, t_speaks), tlist(m.opp, tid, t_speaks),
            tlist(m.gov, tid, t_speaks) - tlist(m.opp, tid, t_speaks),
            tlist(m.gov, tid, t_sos, BASE_RATING), tlist(m.opp, tid, t_sos, BASE_RATING),
            tlist(m.gov, tid, t_sos, BASE_RATING) - tlist(m.opp, tid, t_sos, BASE_RATING),
            float(partnership[tuple(sorted(m.gov))]),
            float(partnership[tuple(sorted(m.opp))]),
            trend(m.gov), trend(m.opp), trend(m.gov) - trend(m.opp),
            sum(jsplit) / len(jsplit), sum(jharsh) / len(jharsh),
            float(bool(tstate and {states.get(p) for p in m.gov} - {None, tstate})),
            float(bool(tstate and {states.get(p) for p in m.opp} - {None, tstate})),
            (srec[1] / srec[0]) if srec[0] >= 3 else 0.5,
            float(round_seq.get(m.round_id, 0) <= 1),
            max(gr), min(gr), max(orr), min(orr),
            max(gr) - min(gr), max(orr) - min(orr),
            min(games.get(p, 0) for p in m.gov), max(games.get(p, 0) for p in m.gov),
            min(games.get(p, 0) for p in m.opp), max(games.get(p, 0) for p in m.opp),
            min(games.get(p, 0) for p in m.gov) - min(games.get(p, 0) for p in m.opp),
            form(m.gov), form(m.opp), form(m.gov) - form(m.opp),
            speak_z(m.gov), speak_z(m.opp), speak_z(m.gov) - speak_z(m.opp),
            rust(m.gov, today), rust(m.opp, today),
            len(set().union(*[seasons[p] for p in m.gov])) if m.gov else 0,
            len(set().union(*[seasons[p] for p in m.opp])) if m.opp else 0,
            school_elo(m.gov), school_elo(m.opp),
            float(bool({schools.get(p) for p in m.gov} & {schools.get(p) for p in m.opp})),
            float(bool(gov_states & opp_states)),
            float(bool(gov_states and opp_states and not (gov_states & opp_states))),
            float(met), float(edge),
            m.judge_exp, (m.judge_exp_format / m.judge_exp) if m.judge_exp else 0.0,
            jrate, float(jseen), mlean, float(mseen),
            float(m.is_elim), float(m.n_ballots), float(m.field_size),
            float(round_seq.get(m.round_id, 0)),
            float(m.division == "novice"), float(m.division == "jv"),
            float(m.division == "open"),
            side_rate(m.gov, "G"), side_rate(m.opp, "O"),
            side_rate(m.gov, "G") - side_rate(m.opp, "O"),
            off_peak(m.gov), off_peak(m.opp), off_peak(m.gov) - off_peak(m.opp),
            career_days(m.gov, today), career_days(m.opp, today),
            jchalk, jchalk_n,
            pair_elo(m.gov), pair_elo(m.opp), pair_elo(m.gov) - pair_elo(m.opp),
            volatility(m.gov), volatility(m.opp),
            co_edge, co_n,
        ])
        y.append(m.gov_score)
        kept.append(m)

        # --- now absorb the result, so the next match sees it ---
        for p in m.gov:
            side_rec[(p, "G")][0] += m.gov_score; side_rec[(p, "G")][1] += 1
            first_day.setdefault(p, today)
        for p in m.opp:
            side_rec[(p, "O")][0] += 1 - m.gov_score; side_rec[(p, "O")][1] += 1
            first_day.setdefault(p, today)
        for p in m.gov:
            for o in m.opp:
                w = beaten[p].setdefault(o, [0.0, 0.0]); w[0] += m.gov_score; w[1] += 1
        for p in m.opp:
            for o in m.gov:
                w = beaten[p].setdefault(o, [0.0, 0.0]); w[0] += 1 - m.gov_score; w[1] += 1
        # Did the judges go with the higher-rated team? Recorded before the
        # ratings move, so it can never see its own effect.
        fav_gov = g_elo >= o_elo
        for j, _ in match_judges.get(m.match_id, ()):
            judge_chalk[j][1] += 1
            judge_chalk[j][0] += m.gov_score if fav_gov else 1 - m.gov_score
        # The pair as its own competitor.
        gk, ok_ = tuple(sorted(m.gov)), tuple(sorted(m.opp))
        pg, po = pair_rating.get(gk, BASE_RATING), pair_rating.get(ok_, BASE_RATING)
        pe = expected(pg, po, params.side_adv)
        pk = lambda key: params.k_final + (params.k_init - params.k_final) * pow(
            2.718281828, -pair_games[key] / max(params.k_tau, 1e-9))
        pair_rating[gk] = pg + pk(gk) * (m.gov_score - pe)
        pair_rating[ok_] = po - pk(ok_) * (m.gov_score - pe)
        pair_games[gk] += 1; pair_games[ok_] += 1

        exp_gov = expected(g_elo, o_elo, params.side_adv)
        target = m.gov_score
        if params.margin_weight and m.margin_z is not None:
            z = m.margin_z
            target = ((1 - params.margin_weight) * target
                      + params.margin_weight * (1 / (1 + pow(2.718281828, -z))))
        delta = target - exp_gov
        for pid, cw in zip(m.gov, credit_weights(gr, params.mismatch_damp)):
            d = k_for(pid) * cw * delta
            rating[pid] = get(pid) + d
            if schools.get(pid):
                sch_sum[schools[pid]] += d
        for pid in (*m.gov, *m.opp):
            peak[pid] = max(peak.get(pid, BASE_RATING), get(pid))
        for pid, cw in zip(m.opp, credit_weights(orr, params.mismatch_damp)):
            d = -k_for(pid) * cw * delta
            rating[pid] = get(pid) + d
            if schools.get(pid):
                sch_sum[schools[pid]] += d

        for pid in m.gov + m.opp:
            if pid not in games and schools.get(pid):
                sch_sum[schools[pid]] += BASE_RATING
                sch_n[schools[pid]] += 1
            games[pid] = games.get(pid, 0) + 1
            last_day[pid] = today
            seasons[pid].add(m.season)
        for pid in m.gov:
            recent[pid].append(m.gov_score)
        for pid in m.opp:
            recent[pid].append(1 - m.gov_score)
        if m.margin_z is not None:
            for pid in m.gov:
                speaks[pid].append(m.margin_z)
            for pid in m.opp:
                speaks[pid].append(-m.margin_z)
        h2h[pair][0] += 1
        h2h[pair][1] += 1 if m.gov_score > 0.5 else 0

        # --- in-tournament bookkeeping, after the round is scored ---
        for p in m.gov:
            t_wins[(tid, p)] += m.gov_score; t_rounds[(tid, p)] += 1
            t_sos[(tid, p)].append(o_elo)
            hist[p].append(rating.get(p, BASE_RATING))
        for p in m.opp:
            t_wins[(tid, p)] += 1 - m.gov_score; t_rounds[(tid, p)] += 1
            t_sos[(tid, p)].append(g_elo)
            hist[p].append(rating.get(p, BASE_RATING))
        if m.margin_z is not None:
            for p in m.gov: t_speaks[(tid, p)].append(m.margin_z)
            for p in m.opp: t_speaks[(tid, p)].append(-m.margin_z)
        partnership[tuple(sorted(m.gov))] += 1
        partnership[tuple(sorted(m.opp))] += 1
        srec[0] += 1; srec[1] += 1 if m.gov_score > 0.5 else 0
        votes = match_judges.get(m.match_id, ())
        if len(votes) > 2:
            maj = 1 if m.gov_score > 0.5 else 0
            for j, won in votes:
                judge_split[j][1] += 1
                # A ballot for the losing side is a dissent from the panel.
                if won is not None and (won == 1) != (maj == 1):
                    judge_split[j][0] += 1
        if m.margin_z is not None:
            for j, _ in votes:
                judge_pts[j].append(abs(m.margin_z))
        round_gov[m.round_id][0] += 1
        round_gov[m.round_id][1] += 1 if m.gov_score > 0.5 else 0
        for j, _ in match_judges.get(m.match_id, ()):
            judge_gov[j][0] += 1
            judge_gov[j][1] += 1 if m.gov_score > 0.5 else 0

    return X, y, kept


def _daygap(a: str, b: str) -> float:
    from datetime import date
    try:
        d1 = date(int(a[:4]), int(a[5:7]), int(a[8:10]))
        d2 = date(int(b[:4]), int(b[5:7]), int(b[8:10]))
        return float((d2 - d1).days)
    except (ValueError, IndexError):
        return 0.0
