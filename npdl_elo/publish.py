"""Turn the raw ingest into a clean, directly queryable database.

`build` produces normalised but *raw* tables - they still carry Tabroom's
inconsistencies, and the ratings live only in Python. This module does the last
mile:

* a cleaning pass that quarantines the rows which should not be trusted,
* materialised ``debater_ratings`` / ``debater_speaks`` / ``partnerships``
  tables, so ratings can be queried in plain SQL,
* readable views that join the ids away, so nobody has to remember that
  ``entry_debaters`` exists.

After this, answering "who were the best debaters in 2024" is one SELECT.
"""
from __future__ import annotations

import json
import logging
import math
import random
import re
import sqlite3
import statistics

from . import report, speaks
from .config import DATA, REPORTS
from .ratings import (EloParams, GlickoParams, Match, glicko_rating,
                      load_matches, load_schools, load_speaks,
                      load_leagues, run_elo, run_glicko)

log = logging.getLogger(__name__)

# Tabroom is full of practice and scratch tournaments; they are real data but
# not competition results, and they distort everything downstream.
JUNK_NAME_RE = re.compile(
    r"\b(test|testing|practice|scrimmage|demo|sample|training|do not use|delete)\b",
    re.I,
)

CLEAN_SCHEMA = """
CREATE TABLE IF NOT EXISTS debater_ratings (
    person_id   INTEGER PRIMARY KEY,
    name        TEXT,
    last_name   TEXT,
    school      TEXT,
    elo         REAL,
    peak_elo    REAL,
    glicko2     REAL,
    glicko2_rd  REAL,
    rounds      INTEGER,
    wins        REAL,
    win_pct     REAL,
    first_season INTEGER,
    last_season  INTEGER,
    seasons     INTEGER,
    divisions   TEXT,
    name_certain INTEGER,
    sos         REAL,     -- mean opponent rating, at the rating they carried in
    prelim_w    REAL,     -- ballot share won in prelims; prelim_w + elim_w = wins
    prelim_l    REAL,
    elim_w      REAL,
    elim_l      REAL,
    best_break  TEXT,     -- deepest elimination round reached, e.g. 'quarters'
    elo_se      REAL,     -- split-half standard error of `elo`, in rating points
    elo_rel     REAL,     -- split-half reliability at this many rounds, 0..1
    elo_lcb     REAL,     -- elo - C/sqrt(rounds); a rating discounted for a thin record
    -- The RANK model (batch, time-dynamic Bradley-Terry). A different job from
    -- `elo`, which is current form over a trailing window: these answer "how good
    -- were they, ever", using evidence from both sides of each round.
    peak_posterior REAL,  -- max_t E[skill(t)]; no running-maximum selection bias
    peak_sd     REAL,     -- Laplace sd at the peak. NOT a 95% width - see peak_lcb
    peak_date   TEXT,     -- when the fitted peak fell
    peak_lcb    REAL,     -- CONFORMAL 5th percentile. The only one of these that
                          -- may be called a lower bound; coverage was measured
    rank_stat   REAL,     -- peak - 1.645*sd. Orders the headline list. A DISCOUNT,
                          -- never to be labelled with a confidence
    drift_band  REAL      -- era-linkage uncertainty of the peak's season.
                          -- DISPLAY ONLY; deliberately not in rank_stat
);

CREATE TABLE IF NOT EXISTS season_ratings (
    season      INTEGER,
    person_id   INTEGER,
    name        TEXT,
    school      TEXT,
    elo         REAL,       -- rating as the season finished
    start_elo   REAL,       -- rating on arrival that season
    change      REAL,
    peak        REAL,
    rounds      INTEGER,
    wins        REAL,
    win_pct     REAL,
    divisions   TEXT,
    rank        INTEGER,    -- rank within the season
    PRIMARY KEY (season, person_id)
);

CREATE TABLE IF NOT EXISTS debater_speaks (
    person_id    INTEGER PRIMARY KEY,
    z_adj_mean   REAL,
    z_mean       REAL,
    scale        TEXT,
    avg          REAL,
    avg_trimmed  REAL,
    best         REAL,
    ballots      INTEGER,   -- valid ballots; NOT the denominator of avg or z
    dropped      INTEGER,
    avg_n        INTEGER,   -- ballots on `scale`, which is what avg/best average
    z_n          INTEGER    -- ballots that produced a z, the n behind z_adj_mean
);

CREATE TABLE IF NOT EXISTS partnerships (
    person_a  INTEGER,
    person_b  INTEGER,
    team      TEXT,
    school    TEXT,
    team_elo  REAL,
    rounds    INTEGER,
    wins      REAL,
    win_pct   REAL,
    seasons   TEXT,
    PRIMARY KEY (person_a, person_b)
);

CREATE TABLE IF NOT EXISTS data_quality (
    check_name TEXT PRIMARY KEY,
    value      TEXT,
    detail     TEXT
);

CREATE INDEX IF NOT EXISTS ix_ratings_elo ON debater_ratings(elo DESC);
CREATE INDEX IF NOT EXISTS ix_speaks_z    ON debater_speaks(z_adj_mean DESC);
CREATE INDEX IF NOT EXISTS ix_season_rank ON season_ratings(season, rank);
"""

VIEWS = """
DROP VIEW IF EXISTS v_debaters;
CREATE VIEW v_debaters AS
SELECT r.person_id, r.name, r.school, r.elo, r.peak_elo, r.elo_se, r.elo_rel,
       r.elo_lcb,
       r.glicko2,
       r.glicko2_rd, r.rounds, r.wins, r.win_pct, r.sos,
       r.prelim_w, r.prelim_l, r.elim_w, r.elim_l, r.best_break,
       r.first_season, r.last_season, r.seasons,
       r.divisions, r.name_certain,
       s.z_adj_mean AS speaks_z, s.avg AS speaks_avg, s.scale AS speaks_scale,
       s.ballots AS speaks_ballots, s.avg_n AS speaks_avg_n
FROM debater_ratings r
LEFT JOIN debater_speaks s USING (person_id);

DROP VIEW IF EXISTS v_season_ranks;
CREATE VIEW v_season_ranks AS
SELECT season, rank, name, school, elo, change, peak, rounds, wins, win_pct,
       divisions, person_id
FROM season_ratings ORDER BY season DESC, rank;

DROP VIEW IF EXISTS v_matches;
CREATE VIEW v_matches AS
SELECT m.match_id, t.name AS tournament, t.season, t.start AS date,
       e.name AS event, e.division, rd.label AS round, rd.type AS round_type,
       rd.is_elim,
       ge.code AS gov_code, ge.name AS gov_team, ge.school AS gov_school,
       oe.code AS opp_code, oe.name AS opp_team, oe.school AS opp_school,
       m.gov_ballots, m.opp_ballots, m.n_ballots, m.gov_score,
       CASE WHEN m.gov_score > 0.5 THEN 'GOV'
            WHEN m.gov_score < 0.5 THEN 'OPP' ELSE 'SPLIT' END AS winner,
       m.gov_entry, m.opp_entry, m.tourn_id, m.event_id, m.round_id
FROM matches m
JOIN tournaments t USING (tourn_id)
JOIN events e USING (event_id)
JOIN rounds rd USING (round_id)
LEFT JOIN entries ge ON ge.entry_id = m.gov_entry
LEFT JOIN entries oe ON oe.entry_id = m.opp_entry;

DROP VIEW IF EXISTS v_debater_rounds;
CREATE VIEW v_debater_rounds AS
SELECT ed.person_id, d.display_name AS name, d.school,
       v.match_id, v.tournament, v.season, v.date, v.division, v.round,
       v.is_elim, v.n_ballots,
       'GOV' AS side,
       v.gov_score AS score,
       v.opp_team AS opponent
FROM v_matches v
JOIN entry_debaters ed ON ed.entry_id = v.gov_entry
JOIN debaters d USING (person_id)
UNION ALL
SELECT ed.person_id, d.display_name, d.school,
       v.match_id, v.tournament, v.season, v.date, v.division, v.round,
       v.is_elim, v.n_ballots,
       'OPP',
       1.0 - v.gov_score,
       v.gov_team
FROM v_matches v
JOIN entry_debaters ed ON ed.entry_id = v.opp_entry
JOIN debaters d USING (person_id);

DROP VIEW IF EXISTS v_speaker_points;
CREATE VIEW v_speaker_points AS
SELECT sp.person_id, d.display_name AS name, d.school, sp.points,
       t.name AS tournament, t.season, e.division, e.name AS event,
       b.judge_name, b.judge_id, r.is_elim
FROM speaker_points sp
JOIN ballots b ON b.ballot_id = sp.ballot_id
JOIN matches m ON m.match_id = b.match_id
JOIN rounds r ON r.round_id = m.round_id
JOIN tournaments t ON t.tourn_id = m.tourn_id
JOIN events e ON e.event_id = m.event_id
LEFT JOIN debaters d ON d.person_id = sp.person_id;

DROP VIEW IF EXISTS v_tournaments;
CREATE VIEW v_tournaments AS
SELECT t.tourn_id, t.name, t.season, t.start AS date, t.city, t.state, t.source,
       COUNT(DISTINCT e.event_id) AS events,
       COUNT(DISTINCT m.match_id) AS matches,
       COUNT(DISTINCT ed.person_id) AS debaters
FROM tournaments t
LEFT JOIN events e USING (tourn_id)
LEFT JOIN matches m ON m.event_id = e.event_id
LEFT JOIN entries en ON en.tourn_id = t.tourn_id
LEFT JOIN entry_debaters ed ON ed.entry_id = en.entry_id
GROUP BY t.tourn_id;

DROP VIEW IF EXISTS v_schools;
CREATE VIEW v_schools AS
SELECT school,
       COUNT(*) AS debaters,
       ROUND(AVG(elo), 1) AS avg_elo,
       ROUND(MAX(elo), 1) AS best_elo,
       SUM(rounds) AS rounds
FROM debater_ratings
WHERE school IS NOT NULL AND school <> ''
GROUP BY school;
"""


# --- derived per-debater metrics ---------------------------------------------

# How deep a break was is not in the round label - Tabroom's elimination rounds
# are bare ordinals ("7", "8") whose meaning depends on how many prelims came
# first. What does say it is how many rooms the round ran. Partial breaks are
# common (a 3-room quarterfinal, a 7-room octofinal), so the room count is
# rounded UP to the next power of two: a partial octofinal is still an octofinal.
BREAK_ROUNDS = ((1, "final"), (2, "semis"), (4, "quarters"), (8, "octos"),
                (16, "double octos"), (32, "triple octos"))


def break_label(sections: int | None) -> str | None:
    """Name the elimination round that ran ``sections`` rooms."""
    if not sections or sections < 1:
        return None
    for rooms, label in BREAK_ROUNDS:
        if sections <= rooms:
            return label
    return None


def split_records(matches: list[Match]) -> dict[int, list]:
    """Prelim and elimination record per debater, and the deepest break.

    Wins are ballot share, exactly as ``debater_ratings.wins`` is, so
    ``prelim_w + elim_w`` is that column to the last decimal and there is never
    a second definition of "a win" on the site to reconcile. A 2-1 decision is
    0.67 of a win to one side and 0.33 to the other; a genuinely split panel is
    half a win each. Byes and forfeits never appear here at all - an entry with
    nobody identified on one side is dropped by ``load_matches``, so it is in
    neither the round count nor the record.

    Returns ``pid -> [prelim_w, prelim_l, elim_w, elim_l, fewest_rooms]``.
    """
    out: dict[int, list] = {}
    for m in matches:
        for pids, score in ((m.gov, m.gov_score), (m.opp, 1.0 - m.gov_score)):
            for pid in pids:
                rec = out.setdefault(pid, [0.0, 0.0, 0.0, 0.0, None])
                if m.is_elim:
                    rec[2] += score
                    rec[3] += 1.0 - score
                    if m.elim_sections:
                        rec[4] = (m.elim_sections if rec[4] is None
                                  else min(rec[4], m.elim_sections))
                else:
                    rec[0] += score
                    rec[1] += 1.0 - score
    return out


def strength_of_schedule(state) -> dict[int, float]:
    """Mean rating of the opposition faced, as it stood before each round.

    The engine already accumulates this causally - every round adds the other
    side's team mean at the rating it carried INTO the round - so this reads
    that accumulator rather than making a second, subtly different pass.

    Doing it from final ratings instead, which is what the bundle used to ship,
    leaks the future: a schedule looks strong because the opponents got good
    afterwards. On the real database the two differ by 35 points on average.
    """
    return {pid: state.sos_sum[pid] / n
            for pid, n in state.sos_n.items() if n}


# Buckets for the split-half measurement below. Log-ish, because reliability
# moves fast over the first few rounds and slowly after that.
SE_BUCKETS = ((1, 1), (2, 2), (3, 3), (4, 5), (6, 8), (9, 13), (14, 20),
              (21, 30), (31, 45), (46, 70), (71, 10 ** 9))


def _se_bucket(n: int) -> int:
    for i, (lo, hi) in enumerate(SE_BUCKETS):
        if lo <= n <= hi:
            return i
    return len(SE_BUCKETS) - 1


def fit_elo_se(
    matches: list[Match],
    params: EloParams,
    *,
    schools: dict | None = None,
    leagues: dict | None = None,
    speaks: dict | None = None,
    seeds: int = 3,
    min_bucket: int = 30,
    sd_pop: float | None = None,
) -> dict | None:
    """How much of a published rating is evidence and how much is noise.

    Split the match record into two disjoint random halves and rate everybody
    twice, from scratch, on each. For a debater who appears in both, the two
    ratings are independent estimates of the same quantity. Everything below
    comes out of that one comparison; nothing is a prior or a guess at how
    noisy Elo ought to be. The numbers compared are ``display`` values - the
    fused rating the site actually publishes - because that is what the error
    bar is for.

    Two quantities fall out, and they are NOT interchangeable. Confusing them
    is how an error bar ends up looking inverted, so both are published:

    ``se = sd(A - B) / sqrt(2)`` is the standard error in rating points: how
    far this debater's number would actually move had we seen the other half of
    the results. This is what a plus-or-minus printed beside a rating means,
    and it is ``elo_se``.

    ``rho``, the correlation between the two halves, is reliability: the share
    of the spread in ratings that is signal rather than noise. It is
    scale-free, and it is ``elo_rel``.

    They are one measurement in two units, related by
    ``se = sd_bucket * sqrt(1 - rho)`` - an identity that holds here to three
    decimal places in every bucket. Because ``sd_bucket`` differs enormously by
    group, the two can and do move in opposite directions: an experienced
    debater's ratings range far more widely than a newcomer's clustered near
    1500, so they can carry both a LARGER error in points and a HIGHER
    reliability, with no contradiction. Read ``se`` for "how precise is this
    number" and ``rho`` for "how much of this ranking is real".

    Bucketing by rounds gives both curves, and a smooth function is fitted
    through each so a debater's value moves continuously in rounds rather than
    jumping at a bucket edge.

    Returns the fit and the bucket table it came from, or None if the record is
    too thin to measure anything (which is the case in the unit-test fixtures).
    """
    obs: dict[int, list[tuple[int, float, float]]] = {}
    for seed in range(max(seeds, 0)):
        rng = random.Random(seed)
        left, right = [], []
        for m in matches:
            (left if rng.random() < 0.5 else right).append(m)
        # Both halves keep the chronological order of the full list, so each is
        # a legitimate history in its own right rather than a shuffled one.
        state_l, _ = run_elo(left, params, schools=schools, leagues=leagues,
                             speaks=speaks)
        state_r, _ = run_elo(right, params, schools=schools, leagues=leagues,
                             speaks=speaks)
        for pid in state_l.rating:
            if pid not in state_r.rating:
                continue
            n = min(state_l.games.get(pid, 0), state_r.games.get(pid, 0))
            if n < 1:
                continue
            obs.setdefault(_se_bucket(n), []).append(
                (n, state_l.display(pid), state_r.display(pid)))

    if sd_pop is None:
        # The spread of the published rating across the whole field. Falling
        # back to the half-ratings' own spread keeps the unit tests meaningful.
        every = [v for vals in obs.values() for _, a, b in vals for v in (a, b)]
        sd_pop = statistics.pstdev(every) if len(every) > 1 else 0.0

    points = []
    for i, (lo, hi) in enumerate(SE_BUCKETS):
        vals = obs.get(i, [])
        if len(vals) < min_bucket:
            continue
        left_r = [a for _, a, _ in vals]
        right_r = [b for _, _, b in vals]
        diffs = [a - b for a, b in zip(left_r, right_r)]
        # Clamped to [0, 1]: a negative split-half correlation is noise either
        # side of zero, not evidence that a rating is worse than useless, and
        # letting it through would put the error bar above the whole
        # population's spread.
        rho_raw = _pearson(left_r, right_r)
        rho = min(max(rho_raw, 0.0), 1.0)
        points.append({
            "band": f"{lo}-{hi}" if hi < 10 ** 9 else f"{lo}+",
            "rounds": round(statistics.fmean([n for n, _, _ in vals]), 1),
            "debaters": len(diffs),
            "rho": round(rho, 3),
            "rho_raw": round(rho_raw, 3),
            # The published error bar: rating points, this bucket's own spread.
            "se": round(statistics.pstdev(diffs) / math.sqrt(2), 1),
            # The same thing rescaled onto the whole field's spread, which is
            # the classical standard error of measurement. Kept for reference
            # because it answers a different question and the two get confused.
            "se_pop_scale": round(sd_pop * math.sqrt(1.0 - rho), 1),
            "sd_bucket": round(statistics.pstdev(left_r + right_r), 1),
            "bias": round(statistics.fmean(diffs), 1),
        })
    if len(points) < 2:
        return None

    # Neither curve is a decaying 1/sqrt(n), so neither is fitted as one.
    # The error in points RISES with experience, from about 75 at three rounds
    # to about 100 at forty, because experienced debaters' ratings occupy a much
    # wider range. Reliability rises with experience too, 0.32 to about 0.62.
    # Both are true at once and the identity above is why.
    #
    # Season carry contributes to the shape but is not the main driver: taking
    # it from 0.90 to 1.25 moves reliability at 20+ rounds only from 0.611 to
    # 0.588. Mostly this is just what an exponentially weighted filter does -
    # Elo never converges the way a mean over n observations would.
    #
    # A quadratic in log rounds is used because it can bend either way; forcing
    # a/sqrt(n)+c through these shapes returns a near-constant and throws the
    # measurement away.
    deg = 2 if len(points) >= 3 else 1
    xs = [math.log(p["rounds"]) for p in points]
    ys = [p["se"] for p in points]
    ws = [float(p["debaters"]) for p in points]
    coef = _wpolyfit(xs, ys, ws, deg)
    rel_coef = _wpolyfit(xs, [p["rho"] for p in points], ws, deg)
    if coef is None or rel_coef is None:
        return None

    # C for the conservative rating below, calibrated rather than chosen: the
    # weighted least-squares C for which C/sqrt(rounds) best reproduces the
    # measured curve. Buckets are in rounds per half, so the career-rounds
    # equivalent of bucket n is 2n.
    num = den = 0.0
    for p in points:
        x = 1.0 / math.sqrt(2 * p["rounds"])
        num += p["debaters"] * x * p["se"]
        den += p["debaters"] * x * x
    lcb_c = num / den if den else 0.0
    # How badly a single C fits: 1.0 would mean C/sqrt(n) explains the measured
    # curve exactly, 0 that it explains none of its variation.
    mean_se = sum(p["debaters"] * p["se"] for p in points) / sum(ws)
    ss_res = sum(p["debaters"] * (lcb_c / math.sqrt(2 * p["rounds"]) - p["se"]) ** 2
                 for p in points)
    ss_tot = sum(p["debaters"] * (p["se"] - mean_se) ** 2 for p in points)
    return {
        "coef": [round(c, 4) for c in coef],
        "rel_coef": [round(c, 5) for c in rel_coef],
        "n_lo": min(p["rounds"] for p in points),
        "n_hi": max(p["rounds"] for p in points),
        "se_lo": min(ys), "se_hi": max(ys),
        "rel_lo": min(p["rho"] for p in points),
        "rel_hi": max(p["rho"] for p in points),
        "sd_pop": round(sd_pop, 1),
        "lcb_c": round(lcb_c, 1),
        "lcb_r2": round(1 - ss_res / ss_tot, 3) if ss_tot else None,
        "seeds": int(seeds), "matches": len(matches), "points": points,
    }


def _pearson(xs: list[float], ys: list[float]) -> float:
    n = len(xs)
    if n < 2:
        return 0.0
    mx, my = sum(xs) / n, sum(ys) / n
    sx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    sy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if sx <= 0 or sy <= 0:
        return 0.0
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / (sx * sy)


def elo_rel_for(fit: dict | None, rounds: int) -> float | None:
    """Split-half reliability at this many rounds: the share of a rating that
    is signal rather than noise. Scale-free, so it is the honest answer to
    "how much should I trust this number" - unlike a figure in rating points,
    it cannot be inflated by the debater simply sitting further from average."""
    if not fit or rounds < 1 or "rel_coef" not in fit:
        return None
    n = min(max(rounds / 2.0, fit["n_lo"]), fit["n_hi"])
    u = math.log(n)
    val = sum(c * u ** i for i, c in enumerate(fit["rel_coef"]))
    return round(min(max(val, fit["rel_lo"]), fit["rel_hi"]), 3)


def _wpolyfit(xs: list[float], ys: list[float], ws: list[float],
              deg: int) -> list[float] | None:
    """Weighted least squares polynomial, by normal equations and elimination.

    Small and self-contained on purpose: publishing should not need a linear
    algebra stack to draw one curve through eleven points.
    """
    n = deg + 1
    a = [[sum(w * x ** (i + j) for x, w in zip(xs, ws)) for j in range(n)]
         + [sum(w * y * x ** i for x, y, w in zip(xs, ys, ws))] for i in range(n)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-12:
            return None
        a[col], a[piv] = a[piv], a[col]
        for r in range(n):
            if r == col:
                continue
            f = a[r][col] / a[col][col]
            for c in range(col, n + 1):
                a[r][c] -= f * a[col][c]
    return [a[i][n] / a[i][i] for i in range(n)]


def se_formula(fit: dict | None) -> str:
    if not fit:
        return "insufficient data"
    terms = ["%+.1f" % fit["coef"][0]]
    for i, c in enumerate(fit["coef"][1:], 1):
        terms.append("%+.1f*ln(n)%s" % (c, f"^{i}" if i > 1 else ""))
    return (f"se(n) = {' '.join(terms)}, n = rounds/2, "
            f"measured {fit['n_lo']}..{fit['n_hi']} rounds per half")


def elo_se_for(fit: dict | None, rounds: int) -> float | None:
    """The standard error of the published rating, in rating points.

    How far this debater's number would actually move had the other half of
    the results been the ones we saw. It RISES with experience, and that is
    correct rather than inverted: an experienced debater's rating ranges over a
    far wider band than a newcomer's, which sits pinned near the base rating.
    ``elo_rel`` is the companion figure that answers "how much of this is
    signal", and it rises with experience too.

    The curve was measured on ratings built from HALF the record, so it is read
    at half this debater's rounds - that is how much evidence each of the two
    ratings being compared actually had. The real rating has twice as much, so
    this is an upper bound on its error rather than a point estimate, which is
    the right way round for something drawn as an error bar.

    It is never extrapolated: outside the range that was measured, and outside
    the range of values that were measured, it is clamped. An error bar
    invented by a polynomial running off the end of its data is worse than no
    error bar.
    """
    if not fit or rounds < 1:
        return None
    n = min(max(rounds / 2.0, fit["n_lo"]), fit["n_hi"])
    u = math.log(n)
    val = sum(c * u ** i for i, c in enumerate(fit["coef"]))
    return round(min(max(val, fit["se_lo"]), fit["se_hi"]), 1)


def elo_lcb_for(fit: dict | None, elo: float, rounds: int) -> float | None:
    """A conservative rating: what a record is worth at least, given its length.

    ``elo - C / sqrt(rounds)``, so a thin record is discounted more than a long
    one and the two can be ranked on the same axis.

    ``C`` is calibrated, not chosen: it is the value for which ``C/sqrt(n)``
    best reproduces the standard error of measurement that was measured, and
    ``lcb_r2`` records how much of that curve a single ``C`` actually explains.

    Read that R2 before labelling this column. The measured error falls only
    gently with experience - reliability rises from 0.32 to about 0.62 by
    twenty rounds and then FALLS BACK to 0.53 for the heaviest competitors, so
    the standard error goes 111 points to 92 and no further. A ``C`` large
    enough to visibly reorder the all-time table is several standard errors of
    discount: a deliberate preference for proven volume, not a confidence
    bound. If that is what is wanted it is one constant, but it must not be
    presented as uncertainty.
    """
    if not fit or elo is None or rounds < 1:
        return None
    return round(elo - fit.get("lcb_c", 0.0) / math.sqrt(rounds), 1)


def _speaks_denominators(conn: sqlite3.Connection) -> dict[int, int]:
    """How many ballots actually stand behind ``avg`` - which is not ``ballots``.

    ``speaks.by_debater`` counts every valid award in ``ballots``, but averages
    only the ones on the debater's dominant scale, because a career that mixes
    a 30-point tournament with a 100-point one has no meaningful mean. For
    anyone with a mixed record those two numbers differ, and showing the larger
    one beside the average overstates the evidence behind it.

    The judge fit is skipped here: it only ever touches ``z_adj``, never which
    awards are valid or what scale they were on.
    """
    per: dict[int, dict[str, int]] = {}
    for a in speaks.collect(conn, adjust_judges=False):
        if not a["valid"]:
            continue
        counts = per.setdefault(a["person_id"], {})
        counts[a["scale"]] = counts.get(a["scale"], 0) + 1
    return {pid: max(counts.values()) for pid, counts in per.items() if counts}


def _inseparable_partners(matches: list[Match], min_rounds: int = 12) -> int:
    """Debaters with a real record who never once competed without one partner.

    Such a pair cannot be told apart by a rating fitted to team results - every
    round, every K and every update is shared - so they finish on the identical
    number and tie permanently. Counting them makes the ties explainable instead
    of surprising.

    Gated on ``min_rounds`` on purpose. Ungated the count is 8,104 of 12,388, but
    that figure is meaningless: it is mostly debaters who turned up to one
    tournament with one partner and never came back, for whom "inseparable" is
    trivially true and a leaderboard tie is irrelevant. The gate restricts it to
    records long enough to reach a title or a leaderboard, which is where an
    unbreakable tie actually shows.
    """
    mates: dict[int, set[int]] = {}
    rounds: dict[int, int] = {}
    solo: set[int] = set()
    for m in matches:
        for team in (m.gov, m.opp):
            for pid in team:
                others = set(team) - {pid}
                if not others:
                    solo.add(pid)
                mates.setdefault(pid, set()).update(others)
                rounds[pid] = rounds.get(pid, 0) + 1
    return sum(1 for pid, ms in mates.items()
               if len(ms) == 1 and pid not in solo
               and rounds.get(pid, 0) >= min_rounds)


def _name_certain(display: str) -> int:
    """Is this display name actually a resolved person, or just a surname?

    ``identity.py`` marks a name it could not disambiguate with a "?", and that
    used to be the only signal here. It misses a second, quieter failure: 189
    debaters came through as a bare surname with no first name and no school
    ("Gorelik", "Rothrock"), and were being reported as CERTAIN. A surname alone
    does not identify anybody - there is nothing distinguishing that row from any
    other Gorelik - so it is not certain, and the page needs to know in order to
    render it as provisional rather than as a person.
    """
    text = (display or "").strip()
    if not text or "?" in text:
        return 0
    # A resolved name has at least a forename and a surname. "Debater 12345" is
    # the placeholder for a person with no name material at all.
    if " " not in text or text.startswith("Debater "):
        return 0
    return 1


def _recover_school_labels(conn: sqlite3.Connection, rankings, index: dict,
                           table: str) -> tuple[int, int]:
    """Pull a real school out of a string that is really a whole entry label.

    Registrations sometimes put "<school> <name> & <name>" in the school field, so
    a debater arrives filed under "Yorba Linda Jonathan Chi & Brian".

    ``rankings.canonicalise`` already resolves these: it falls back to prefix
    matching against the NPDL directory, which is exactly the shape of the problem,
    and returns the canonical record. An earlier version of this function walked
    progressively shorter prefixes itself and asked only whether each *matched* -
    which quietly did nothing, because the full noisy string matches on the very
    first try and the loop then kept the raw text it was supposed to replace. Use
    the returned record, not the fact that one exists.

    ``display_name`` carries the same string in parentheses, so it is rewritten in
    step; otherwise the school is fixed in one column and still wrong in the one
    the page actually prints.

    Returns ``(fixed, nulled)``.
    """
    fixed = nulled = 0
    suspects = [r["school"] for r in conn.execute(
        f"SELECT DISTINCT school FROM {table} WHERE school IS NOT NULL"
        " AND school LIKE '% & %'")]
    has_name = table == "debaters"
    for raw in suspects:
        rec = rankings.canonicalise(raw, index)
        if rec is None:
            # canonicalise's fuzzy branch ignores directory keys shorter than four
            # characters, so a genuinely short school name ("BOW") is only found by
            # its exact-match branch - which needs the school on its own. Walking
            # the prefixes gives it that chance before giving up and nulling.
            toks = raw.split()
            for k in range(len(toks) - 1, 0, -1):
                rec = rankings.canonicalise(" ".join(toks[:k]), index)
                if rec is not None:
                    break
        good = (rec["short"] or rec["name"]) if rec else None
        if good and good != raw:
            conn.execute(f"UPDATE {table} SET school=? WHERE school=?", (good, raw))
            fixed += 1
        elif not good:
            conn.execute(f"UPDATE {table} SET school=NULL WHERE school=?", (raw,))
            nulled += 1
        else:
            continue
        if has_name:
            # Only the exact parenthetical is touched, so "Liu/Chen? #1234" and
            # any other identity marker is left alone.
            conn.execute(
                "UPDATE debaters SET display_name = REPLACE(display_name, ?, ?)"
                " WHERE display_name LIKE ?",
                (f"({raw})", f"({good})" if good else "", f"%({raw})%"))
    if has_name:
        conn.execute("UPDATE debaters SET display_name = TRIM(display_name)")
    return fixed, nulled


def _ensure_columns(conn: sqlite3.Connection, table: str,
                    columns: dict[str, str]) -> list[str]:
    """Add any column the schema has grown since this database was created.

    ``CREATE TABLE IF NOT EXISTS`` silently leaves an existing table alone, so
    a new column would otherwise only appear on a database built from scratch.
    """
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    added = []
    for name, decl in columns.items():
        if name not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
            added.append(name)
    return added


# --- cleaning ---------------------------------------------------------------

def clean(conn: sqlite3.Connection) -> dict:
    """Quarantine rows that should not be trusted, and tidy the text fields."""
    stats: dict[str, int] = {}

    # 1. Practice / test tournaments are not competition results.
    junk = [
        r["tourn_id"] for r in conn.execute("SELECT tourn_id, name FROM tournaments")
        if JUNK_NAME_RE.search(r["name"] or "")
    ]
    if junk:
        marks = ",".join("?" * len(junk))
        conn.execute(
            f"DELETE FROM speaker_points WHERE ballot_id IN (SELECT ballot_id"
            f" FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks})))", junk)
        conn.execute(
            f"DELETE FROM ballots WHERE match_id IN (SELECT match_id FROM matches"
            f" WHERE tourn_id IN ({marks}))", junk)
        for table in ("matches", "rounds", "entry_debaters", "entries", "events"):
            col = "entry_id IN (SELECT entry_id FROM entries WHERE tourn_id IN" \
                  f" ({marks}))" if table == "entry_debaters" else f"tourn_id IN ({marks})"
            conn.execute(f"DELETE FROM {table} WHERE {col}", junk)
        conn.execute(f"DELETE FROM tournaments WHERE tourn_id IN ({marks})", junk)
    stats["junk_tournaments_removed"] = len(junk)

    # 2. Tidy school names: stray whitespace and duplicated spacing make the
    #    same school look like three different ones.
    for row in conn.execute(
        "SELECT DISTINCT school FROM entries WHERE school IS NOT NULL"
    ).fetchall():
        raw = row["school"]
        tidy = re.sub(r"\s+", " ", raw).strip(" -–—,")
        if tidy != raw:
            conn.execute("UPDATE entries SET school=? WHERE school=?", (tidy, raw))
    conn.execute("UPDATE entries SET school=NULL WHERE TRIM(COALESCE(school,''))=''")

    # 2b. Some registrations put the whole ENTRY LABEL in the school field, so the
    #     school comes through as "Yorba Linda Jonathan Chi & Brian" - a school
    #     followed by the partnership. Left alone it reaches the page as a school
    #     name, which is how a debater ended up filed under "Caleb Wang & Jacob Su".
    #
    #     The fix is data-driven rather than a regex on names: take the longest
    #     PREFIX of the string that matches the NPDL's own school directory. That
    #     recovers "Yorba Linda", "Lowell", "BOW" and so on, and correctly yields
    #     nothing for a label that is only names ("Mayukha Talinki & Tanvi"), where
    #     NULL is the honest answer.
    fixed = nulled = 0
    try:
        from . import rankings
        index = rankings.school_lookup()
    except Exception as exc:                      # offline, or the sheet moved
        log.warning("school directory unavailable (%s); skipping label recovery",
                    exc)
        index = None
    if index:
        # Both tables: `entries.school` is what the ratings fall back to, and
        # `debaters.school` is what the page shows. Fixing only one leaves the
        # other visibly wrong.
        for table in ("entries", "debaters"):
            f, n = _recover_school_labels(conn, rankings, index, table)
            fixed += f
            nulled += n
    stats["entry_labels_in_school_fixed"] = fixed
    stats["entry_labels_in_school_nulled"] = nulled

    # 3. Speaker points that no scale can explain are not worth keeping.
    bad = conn.execute(
        "SELECT COUNT(*) FROM speaker_points WHERE points IS NOT NULL"
        " AND (points < 0 OR points > 100)"
    ).fetchone()[0]
    conn.execute(
        "DELETE FROM speaker_points WHERE points IS NOT NULL"
        " AND (points < 0 OR points > 100)"
    )
    stats["impossible_speaks_removed"] = bad

    # 4. Tournaments that survived ingest but produced no contested match carry
    #    no information; drop them so counts mean what they say.
    empty = conn.execute(
        "SELECT tourn_id FROM tournaments WHERE tourn_id NOT IN"
        " (SELECT DISTINCT tourn_id FROM matches)"
    ).fetchall()
    for row in empty:
        conn.execute("DELETE FROM entry_debaters WHERE entry_id IN"
                     " (SELECT entry_id FROM entries WHERE tourn_id=?)", (row[0],))
        conn.execute("DELETE FROM entries WHERE tourn_id=?", (row[0],))
        # Rounds reference events, so they have to go first.
        conn.execute("DELETE FROM rounds WHERE tourn_id=?", (row[0],))
        conn.execute("DELETE FROM events WHERE tourn_id=?", (row[0],))
        conn.execute("DELETE FROM tournaments WHERE tourn_id=?", (row[0],))
    stats["empty_tournaments_removed"] = len(empty)

    # 5. Debaters left with no linked entry (all their entries were removed).
    orphans = conn.execute(
        "DELETE FROM debaters WHERE person_id NOT IN"
        " (SELECT DISTINCT person_id FROM entry_debaters)"
    ).rowcount
    stats["orphan_debaters_removed"] = max(0, orphans)

    conn.commit()
    return stats


# --- materialisation --------------------------------------------------------

def publish(conn: sqlite3.Connection, params: EloParams,
            se_seeds: int = 3, se_min_bucket: int = 30,
            lcb_c: float | None = None) -> dict:
    """Compute ratings and speaker summaries, and write them into the database."""
    conn.executescript(CLEAN_SCHEMA)
    _ensure_columns(conn, "debater_ratings", {
        "sos": "REAL", "prelim_w": "REAL", "prelim_l": "REAL", "elim_w": "REAL",
        "elim_l": "REAL", "best_break": "TEXT", "elo_se": "REAL",
        "elo_rel": "REAL", "elo_lcb": "REAL",
        # The RANK model's fields. Listed here as well as in CLEAN_SCHEMA
        # because CREATE TABLE IF NOT EXISTS leaves an existing database alone,
        # so without this the columns appear only on a rebuild from scratch and
        # the INSERT below fails on every already-published copy.
        "peak_posterior": "REAL", "peak_sd": "REAL", "peak_date": "TEXT",
        "peak_lcb": "REAL", "rank_stat": "REAL", "drift_band": "REAL"})
    _ensure_columns(conn, "debater_speaks", {"avg_n": "INTEGER", "z_n": "INTEGER"})
    matches = load_matches(conn)
    if not matches:
        raise SystemExit("No matches to publish - run `build` first.")

    # speaks= is not optional: without it the fusion parameters sit in
    # elo_params.json doing nothing, which is how home_league_adj nearly
    # shipped inert. The same three arguments have to reach every run_elo in
    # this module, including the split-half fit below - a rating measured
    # under different parameters is not an error bar for this one.
    schools, leagues = load_schools(conn), load_leagues(conn)
    speak_z = load_speaks(conn)
    state, _ = run_elo(matches, params, schools=schools,
                       leagues=leagues, speaks=speak_z)
    players, _ = run_glicko(matches, GlickoParams(side_adv=params.side_adv))
    glicko = {pid: glicko_rating(g) for pid, g in players.items()}

    sos = strength_of_schedule(state)
    records = split_records(matches)
    # The error bar is expressed on the scale of the published ratings, so the
    # spread of those ratings is what it is measured against.
    shown = [state.display(p) for p in state.rating]
    sd_pop = statistics.pstdev(shown) if len(shown) > 1 else None
    se_fit = fit_elo_se(matches, params, schools=schools, leagues=leagues,
                        speaks=speak_z, seeds=se_seeds,
                        min_bucket=se_min_bucket, sd_pop=sd_pop)
    if se_fit and lcb_c is not None:
        # An explicit C is an editorial choice about how much a long record is
        # worth, which is a legitimate thing to want and a different thing from
        # the measurement. Recorded as such, so the two never get confused.
        se_fit = {**se_fit, "lcb_c": float(lcb_c), "lcb_source": "chosen"}
    elif se_fit:
        se_fit = {**se_fit, "lcb_source": "calibrated"}

    # --- the batch RANK model: built, measured, and NOT shipped -------------
    # A time-dynamic Bradley-Terry fit lives in npdl_elo/rankmodel.py, with a real
    # posterior, a conformally calibrated lower bound and era-drift bands. On the
    # metrics it beat the online rating at its own job. Its LISTS were rejected on
    # inspection, which is the gate that outranks the metrics here, so rankings and
    # displays run on the simplified Elo instead.
    #
    # It is off rather than deleted: the modules and reports/ are the evidence for
    # why, and a measurement that cannot be re-run stops being evidence. Turn it
    # back on by setting RANK_MODEL to a WHRParams config and restoring the columns
    # to bundle.py - the database columns are still there and still NULL.
    rank_fields: dict[int, dict] = {}

    seasons: dict[int, set[int]] = {}
    divisions: dict[int, set[str]] = {}
    for m in matches:
        for pid in m.gov + m.opp:
            seasons.setdefault(pid, set()).add(m.season)
            divisions.setdefault(pid, set()).add(m.division)

    people = {r["person_id"]: r for r in conn.execute("SELECT * FROM debaters")}
    # Fall back to whichever school a debater most often entered under, so the
    # school column is populated even if identity resolution never ran.
    entry_school = {
        r["person_id"]: r["school"]
        for r in conn.execute(
            "SELECT ed.person_id, e.school, COUNT(*) n FROM entry_debaters ed"
            " JOIN entries e USING (entry_id) WHERE e.school IS NOT NULL"
            " GROUP BY ed.person_id, e.school ORDER BY n"
        )
    }

    conn.execute("DELETE FROM debater_ratings")
    for pid in state.rating:
        rating = state.display(pid)
        person = people.get(pid)
        games = state.games.get(pid, 0)
        wins = state.wins.get(pid, 0.0)
        display = (person["display_name"] if person else None) or f"Debater {pid}"
        g_rating, g_rd = glicko.get(pid, (None, None))
        pw, pl, ew, el, rooms = records.get(pid, (0.0, 0.0, 0.0, 0.0, None))
        rk = rank_fields.get(pid, {})
        conn.execute(
            "INSERT OR REPLACE INTO debater_ratings (person_id, name, last_name,"
            " school, elo, peak_elo, glicko2, glicko2_rd, rounds, wins, win_pct,"
            " first_season, last_season, seasons, divisions, name_certain, sos,"
            " prelim_w, prelim_l, elim_w, elim_l, best_break, elo_se, elo_rel,"
            " elo_lcb, peak_posterior, peak_sd, peak_date, peak_lcb, rank_stat,"
            " drift_band)"
            " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,"
            "?,?,?,?,?,?)",
            (pid, display, person["last_name"] if person else None,
             (person["school"] if person else None) or entry_school.get(pid),
             round(rating, 1), round(state.peak.get(pid, rating), 1),
             round(g_rating, 1) if g_rating else None,
             round(g_rd, 1) if g_rd else None,
             games, round(wins, 2), round(100 * wins / games, 1) if games else None,
             min(seasons.get(pid, {0})), max(seasons.get(pid, {0})),
             len(seasons.get(pid, ())),
             ",".join(sorted(divisions.get(pid, ()))),
             _name_certain(display),
             round(sos[pid], 1) if pid in sos else None,
             round(pw, 2), round(pl, 2), round(ew, 2), round(el, 2),
             break_label(rooms), elo_se_for(se_fit, games),
             elo_rel_for(se_fit, games),
             elo_lcb_for(se_fit, round(rating, 1), games),
             rk.get("peak_posterior"), rk.get("peak_sd"), rk.get("peak_date"),
             rk.get("peak_lcb"), rk.get("rank_stat"), rk.get("drift_band")),
        )

    conn.execute("DELETE FROM season_ratings")
    for season in sorted({m.season for m in matches}):
        for row in report.season_leaderboard(
            conn, matches, params, season=season, min_games=1, limit=10**9,
            state=state,
        ):
            conn.execute(
                "INSERT OR REPLACE INTO season_ratings VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (season, row["person_id"], row["name"], row["school"], row["elo"],
                 row["start_elo"], row["change"], row["peak"], row["rounds"],
                 row["wins"], row["win_pct"], row["divisions"], row["rank"]),
            )

    conn.execute("DELETE FROM debater_speaks")
    avg_n = _speaks_denominators(conn)
    for row in speaks.by_debater(conn, min_ballots=1):
        conn.execute(
            "INSERT OR REPLACE INTO debater_speaks (person_id, z_adj_mean,"
            " z_mean, scale, avg, avg_trimmed, best, ballots, dropped, avg_n,"
            " z_n) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (row["person_id"], row["z_adj_mean"], row["z_mean"], row["scale"],
             row["avg"], row["avg_trimmed"], row["best"], row["ballots"],
             row["dropped"], avg_n.get(row["person_id"]), row["z_n"]),
        )

    conn.execute("DELETE FROM partnerships")
    for row in report.team_table(conn, matches, params, min_rounds=1, limit=10**9):
        a, b = sorted(row["person_ids"])
        conn.execute(
            "INSERT OR REPLACE INTO partnerships VALUES (?,?,?,?,?,?,?,?,?)",
            (a, b, row["team"], row["school"], row["team_elo"], row["rounds"],
             row["wins"], row["win_pct"], row["seasons"]),
        )

    conn.executescript(VIEWS)

    audit = speaks.audit(conn)
    q = lambda s: conn.execute(s).fetchone()[0]  # noqa: E731
    facts = {
        "tournaments": q("SELECT COUNT(*) FROM tournaments"),
        "matches": q("SELECT COUNT(*) FROM matches"),
        # Not every match can be rated: an entry with nobody identified on it
        # (a bye, or a roster Tabroom never published) leaves the round with
        # only one side, and load_matches drops it. Ratings, records and round
        # counts are all built on this smaller number, so it has to be visible
        # next to the raw match count rather than implied by it.
        "matches_rated": len(matches),
        "debaters": q("SELECT COUNT(*) FROM debater_ratings"),
        "debaters_named": q("SELECT COUNT(*) FROM debater_ratings WHERE name_certain=1"),
        "partnerships": q("SELECT COUNT(*) FROM partnerships"),
        "season_ratings": q("SELECT COUNT(*) FROM season_ratings"),
        "speaker_awards": audit["awards_total"],
        "speaker_awards_valid": audit["awards_valid"],
        "seasons": q("SELECT COUNT(DISTINCT season) FROM tournaments"),
        "gov_win_rate": q("SELECT ROUND(AVG(gov_score),4) FROM matches"),
        # The engine's own side split, over the rounds it actually saw.
        "gov_win_rate_rated": round(
            sum(m.gov_score for m in matches) / len(matches), 4),
        "elo_se_fit": se_formula(se_fit),
        # R^2 below zero means C/sqrt(rounds) tracks the measured curve worse
        # than a flat line does, which is the case here: the split-half error
        # does not fall with rounds, so this discount is a length preference
        # rather than a confidence interval. Published so nobody has to take
        # that on trust.
        "elo_lcb_c": (f"{se_fit['lcb_c']} ({se_fit['lcb_source']}), R2 vs the"
                      f" measured curve {se_fit['lcb_r2']}" if se_fit else "n/a"),
        # Two debaters who never competed apart are not separable by any rating
        # built on team results: they share every round, every K and every delta,
        # so they end on the identical number and will tie forever. That is a
        # property of the evidence, not a bug, but it surprises anyone who reads a
        # leaderboard as a strict order - so it is counted and published rather
        # than left to be discovered.
        "inseparable_partners": _inseparable_partners(matches),
    }
    conn.execute("DELETE FROM data_quality")
    for k, v in {**facts, **audit}.items():
        conn.execute("INSERT OR REPLACE INTO data_quality VALUES (?,?,?)",
                     (k, str(v), None))
    if se_fit:
        # The measured curve is kept beside the fit, so the error bars on the
        # site can be checked against the split-half table they came from.
        conn.execute("UPDATE data_quality SET detail=? WHERE check_name=?",
                     (json.dumps(se_fit["points"]), "elo_se_fit"))
    conn.commit()
    return facts


def export_csv(conn: sqlite3.Connection) -> list[str]:
    """Dump the useful views to CSV for anyone who would rather not use SQL."""
    written = []
    for view, filename in (
        ("v_debaters", "debaters.csv"),
        ("v_matches", "matches.csv"),
        ("v_tournaments", "tournaments.csv"),
        ("v_schools", "schools.csv"),
        ("partnerships", "partnerships.csv"),
        ("v_season_ranks", "season_rankings.csv"),
        ("v_speaker_points", "speaker_points_raw.csv"),
    ):
        rows = [dict(r) for r in conn.execute(f"SELECT * FROM {view}")]
        if rows:
            written.append(report.write_csv(rows, filename, list(rows[0])))
    return written
