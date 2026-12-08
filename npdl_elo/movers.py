"""Rising-team / falling-team tracker (roadmap 2.14).

A coach asks two different questions of a rating: "how good are they" and "are
they getting better right now". The first is the number on the page. The
second needs a rate, and a naive rate - total rating change divided by rounds
played - is dominated by whoever happens to have played three rounds this
season, because K is largest exactly when a debater is new. A three-round
newcomer who ran hot is not "rising" in any sense a coach cares about; they are
a small sample.

``velocity`` is the shrunk rate: ``delta / (rounds + SHRINK_K)``. It behaves
like an empirical-Bayes estimate of the per-round rate, pulled toward zero in
proportion to how little evidence backs it - the same idea `prior_kappa` uses
for a debut rating, applied here to a rate of change instead of a level. A
three-round jump still shows up, but a thirty-round trend of the same total
size ranks higher, because thirty rounds of "was better than expected most of
the time" is a real signal and three rounds is mostly noise.

SHRINK_K and which window (30/60/90 days or the whole season) the shipped
velocity uses were chosen by `tools/movers_validate.py`, which is the
verification the roadmap item asked for: does a top riser go on to better
results than a matched control in the following two months?

The first attempt at that check anchored "the following two months" on each
season's own last active date - typically nationals in June - and found
almost nothing to measure: parli has a real summer off-season, so two months
after a season ends is mostly dead air. Anchoring instead at a checkpoint 60%
of the way through each season's rounds (i.e. testing the tracker the way it
is actually read - live, mid-season) and pooling seven recent seasons:
whole-season-to-date velocity with shrink_k=10, the settings shipped below,
gave top risers a 0.545 win rate in the following 60 days against 0.441 for
matched controls (same season, pre-checkpoint rating within 75 points, round
count within 6) - a +0.105 margin, z=8.15 over 307 riser-season rows, and the
best of every (window, shrink_k) combination tried. Rolling 30/60/90-day
windows were also tested and all showed a smaller, still-positive margin; the
season-to-date window won outright, which is why it is what `d_season` /
`n_season` feed into `velocity` below. The 30/60/90-day figures still ship
alongside it because they are what a scouting card actually wants to show
("form over the last month"), even though the ranking itself uses the whole
season.
"""
from __future__ import annotations

import datetime as _dt
from collections import defaultdict

# Rounds of shrinkage pulled toward "no trend yet". Calibrated by
# tools/movers_validate.py: see its docstring for the sweep and the numbers
# that picked this value over the alternatives tried.
SHRINK_K = 10.0

# Trailing windows reported alongside the season figure, in days.
WINDOW_DAYS = (30, 60, 90)

# How many risers and how many fallers ship per season, per entity kind.
TOP_N = 100

# A season with fewer than this many rounds is not "rising", it is a debut -
# the velocity shrinkage already discounts it, but a hard floor keeps a
# one-round fluke with an enormous K-driven swing out of the list entirely.
MIN_SEASON_ROUNDS = 3


def _date(s: str) -> _dt.date:
    return _dt.date.fromisoformat(s)


def season_reference_dates(*histories: dict) -> dict[int, str]:
    """The last date anything happened in each season, across every history.

    Trailing windows ("last 30 days") need an anchor. Using each entity's own
    last-active date would let two debaters in the same season answer "as of"
    two different calendar dates, which makes "top riser this season" mean a
    different window for each row. Anchoring on the season's own last active
    date, shared by everyone in it, keeps the comparison apples to apples -
    including for a season still in progress, where it is simply "today" in
    the data's own terms rather than the wall clock's.
    """
    last: dict[int, str] = {}
    for hist in histories:
        for rows in hist.values():
            for date_s, season, _delta in rows:
                if season not in last or date_s > last[season]:
                    last[season] = date_s
    return last


def _windows(rows: list[tuple], season: int, ref: _dt.date) -> list:
    """(d30, n30, d60, n60, d90, n90, d_season, n_season) for one entity."""
    acc = {w: [0.0, 0] for w in WINDOW_DAYS}
    d_season = 0.0
    n_season = 0
    for date_s, s, delta in rows:
        if s != season:
            continue
        d_season += delta
        n_season += 1
        try:
            days_ago = (ref - _date(date_s)).days
        except ValueError:
            continue
        if days_ago < 0:
            continue
        for w in WINDOW_DAYS:
            if days_ago <= w:
                acc[w][0] += delta
                acc[w][1] += 1
    out: list = []
    for w in WINDOW_DAYS:
        out += [round(acc[w][0], 1), acc[w][1]]
    out += [round(d_season, 1), n_season]
    return out


def velocity(delta_season: float, n_season: int, shrink_k: float = SHRINK_K) -> float:
    """Shrunk rate of change: see the module docstring for why."""
    return round(delta_season / (n_season + shrink_k), 3)


def _entity_rows(history: dict, seasons: list[int], ref_dates: dict[int, str],
                 min_rounds: int = MIN_SEASON_ROUNDS) -> list[dict]:
    rows = []
    for entity, hist in history.items():
        ent_seasons = {s for _, s, _ in hist}
        for season in seasons:
            if season not in ent_seasons or season not in ref_dates:
                continue
            ref = _date(ref_dates[season])
            d30, n30, d60, n60, d90, n90, d_season, n_season = _windows(hist, season, ref)
            if n_season < min_rounds:
                continue
            rows.append({
                "season": season, "entity": entity,
                "d30": d30, "n30": n30, "d60": d60, "n60": n60,
                "d90": d90, "n90": n90,
                "d_season": d_season, "n_season": n_season,
                "velocity": velocity(d_season, n_season),
            })
    return rows


def _top_table(rows: list[dict], seasons: list[int], id_of) -> list[list]:
    """Top TOP_N risers then top TOP_N fallers, per season, as flat rows.

    Sorted deterministically: by velocity, then by the entity's own id tuple
    as a tiebreaker, so two entities tied to three decimal places still come
    out in the same order on every rebuild.
    """
    out: list[list] = []
    for season in seasons:
        srows = [r for r in rows if r["season"] == season]
        srows.sort(key=lambda r: (-r["velocity"], id_of(r["entity"])))
        risers = srows[:TOP_N]
        srows.sort(key=lambda r: (r["velocity"], id_of(r["entity"])))
        fallers = srows[:TOP_N]
        for kind, group in (("riser", risers), ("faller", fallers)):
            for r in group:
                out.append([season, kind, *id_of(r["entity"]),
                           r["d30"], r["n30"], r["d60"], r["n60"],
                           r["d90"], r["n90"], r["d_season"], r["n_season"],
                           r["velocity"]])
    return out


def build_movers(debater_history: dict[int, list], partner_history: dict[tuple, list],
                 seasons: list[int]) -> dict:
    """The `movers` bundle key: top risers and fallers, debaters and teams.

    ``debater_history``/``partner_history``: entity -> [(date, season, delta), ...]
    in match order, exactly what enrich.replay's ``history`` and
    enrich.partnership_ratings' ``history`` (with ``record_history=True``)
    already produce - see bundle.py for how they are adapted into this shape.

    ``seasons``: the seasons to report on, most recent first. The roadmap item
    asks for the current season and the previous one; the caller decides which
    those are, since "current" depends on what is in the database, not on
    anything this module can know.
    """
    ref_dates = season_reference_dates(debater_history, partner_history)
    deb_rows = _entity_rows(debater_history, seasons, ref_dates)
    par_rows = _entity_rows(partner_history, seasons, ref_dates)

    fields = ["season", "kind", "d30", "n30", "d60", "n60", "d90", "n90",
             "d_season", "n_season", "velocity"]
    return {
        "meta": {
            "shrink_k": SHRINK_K,
            "window_days": list(WINDOW_DAYS),
            "top_n": TOP_N,
            "min_season_rounds": MIN_SEASON_ROUNDS,
        },
        "debaters": {
            "fields": ["season", "kind", "person_id"] + fields[2:],
            "rows": _top_table(deb_rows, seasons, lambda pid: (pid,)),
        },
        "partnerships": {
            "fields": ["season", "kind", "person_a", "person_b"] + fields[2:],
            "rows": _top_table(par_rows, seasons, lambda t: tuple(t)),
        },
    }
