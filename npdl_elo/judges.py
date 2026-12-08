"""Judge profiles: workload, rating-adjusted side lean, panel agreement, and
speaker-point generosity, aggregated per judge across their whole recorded
career.

A judge appears on Tabroom as a numeric ``judge_id`` (``ballots.judge_id``,
``judge_activity.judge_id``) plus the name Tabroom recorded for them
(``ballots.judge_name``); both are already in the schema, so this module reads
them rather than resolving identity itself. Names are public on Tabroom, so a
profile ships a name, but only the aggregates below it - never a per-round
comment or note.

Two ideas do the real work:

**Rating-adjusted side lean.** A judge who has sat mostly strong-gov rounds by
chance will show a high raw gov win rate for a reason that has nothing to do
with the judge. The fix is the same one Elo already answers for free: compare
what actually happened under this judge to what the *ratings* expected to
happen in those same rounds. ``gov_lean`` is that difference. It uses each
debater's final, whole-career rating - not a pre-round snapshot - so it is a
descriptive summary ("did this judge's rounds skew gov relative to what the
model would have called them"), not a forecast and not a replay of the rating
engine's own history.

**Speaker-point generosity, in points.** ``speaks.py`` already separates judge
generosity from the quality of the debaters a judge saw, but it works in
z-score units normalised per event. This module reports the same idea in the
unit a judge's own profile should show it in - points - by comparing a
judge's own mean against the mean of every OTHER judge at the same
tournament-event, restricted to the judge's own dominant point scale so a
30-point career is never averaged against a 100-point one.
"""
from __future__ import annotations

import statistics
from collections import Counter, defaultdict

from .ratings import BASE_RATING, EloParams, expected, team_strength

# Below this many rounds judged, a rate or a generosity figure is mostly noise
# - a profile ships counts only (judge_id, name, rounds, seasons).
MIN_ROUNDS = 15
# A panel-agreement rate needs a few decisions to mean anything; below this
# many non-tied panel ballots it is left null rather than printed on 1-in-1.
MIN_PANEL = 6
# Matches speaks.MIN_SAMPLES: a tournament-event's own mean is not trustworthy
# as "what other judges gave" below this many valid awards.
MIN_GENEROSITY_GROUP = 12


def _match_expected_gov(conn, params: EloParams) -> dict[int, float]:
    """Expected gov win probability per match, from each side's final rating.

    Deliberately the *career-final* rating, not a pre-round snapshot: this is
    a descriptive baseline ("how strong did the ratings end up saying these
    two teams were") used to see whether a judge's rounds leaned gov beyond
    what the model would have called them, not a genuine forecast and not a
    replay of the engine's own history (which the engine's own predictions,
    made in-order as ratings evolve, already cover - see ratings.run_elo).
    """
    ratings = {
        row["person_id"]: row["elo"]
        for row in conn.execute(
            "SELECT person_id, elo FROM debater_ratings WHERE elo IS NOT NULL")
    }
    entry_people: dict[int, list[int]] = defaultdict(list)
    for row in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        entry_people[row["entry_id"]].append(row["person_id"])

    out: dict[int, float] = {}
    for row in conn.execute("SELECT match_id, gov_entry, opp_entry FROM matches"):
        gov = entry_people.get(row["gov_entry"])
        opp = entry_people.get(row["opp_entry"])
        if not gov or not opp:
            continue
        gr = [ratings.get(p, BASE_RATING) for p in gov]
        orr = [ratings.get(p, BASE_RATING) for p in opp]
        out[row["match_id"]] = expected(
            team_strength(gr, params.partner_alpha),
            team_strength(orr, params.partner_alpha),
            params.side_adv,
        )
    return out


def _dominant_scales(awards: list[dict]) -> dict[int, str]:
    counts: dict[int, Counter] = defaultdict(Counter)
    for a in awards:
        if a["valid"] and a["judge_id"]:
            counts[a["judge_id"]][a["scale"]] += 1
    return {jid: c.most_common(1)[0][0] for jid, c in counts.items() if c}


def _speaks_by_judge(awards: list[dict]) -> dict[int, dict]:
    """Per judge: own mean/spread and generosity, on their own dominant scale.

    Generosity is the judge's own mean at a tournament-event minus the mean of
    every judge (including this one) at that same tournament-event, averaged
    over every tournament-event this judge sat, so a judge who only ever sees
    one generous pool cannot be mistaken for a generous judge.
    """
    dominant = _dominant_scales(awards)

    # (tourn, event, scale) -> every valid award's points, for the "other
    # judges" baseline. Scale is part of the key defensively; an event has one
    # scale in practice, but a mixed one must never blend two number lines.
    group_vals: dict[tuple, list[float]] = defaultdict(list)
    for a in awards:
        if a["valid"]:
            group_vals[(a["tourn_id"], a["event_id"], a["scale"])].append(a["points"])
    group_mean = {
        k: statistics.fmean(v) for k, v in group_vals.items()
        if len(v) >= MIN_GENEROSITY_GROUP
    }

    own_pts: dict[int, list[float]] = defaultdict(list)
    own_diffs: dict[int, list[float]] = defaultdict(list)
    for a in awards:
        jid = a["judge_id"]
        if not a["valid"] or not jid or a["scale"] != dominant.get(jid):
            continue
        own_pts[jid].append(a["points"])
        gm = group_mean.get((a["tourn_id"], a["event_id"], a["scale"]))
        if gm is not None:
            own_diffs[jid].append(a["points"] - gm)

    out: dict[int, dict] = {}
    for jid, pts in own_pts.items():
        out[jid] = {
            "speaks_scale": dominant.get(jid),
            "speaks_n": len(pts),
            "speaks_mean": round(statistics.fmean(pts), 3),
            "speaks_sd": round(statistics.pstdev(pts), 3) if len(pts) > 1 else None,
            "speaks_generosity": (
                round(statistics.fmean(own_diffs[jid]), 3) if own_diffs.get(jid) else None
            ),
        }
    return out


def build_judge_profiles(
    conn, params: EloParams, awards: list[dict] | None = None,
    min_rounds: int = MIN_ROUNDS,
) -> list[dict]:
    """One row per judge with 1+ named ballots. See module docstring for the
    two derived ideas (rating-adjusted lean, points-scale generosity).

    ``awards`` lets a caller that already holds ``speaks.collect(conn)`` avoid
    paying for the five-way join and the 30-sweep ALS fit a second time.
    """
    if awards is None:
        from . import speaks as _speaks
        awards = _speaks.collect(conn)

    expected_gov = _match_expected_gov(conn, params)
    speaks_by_judge = _speaks_by_judge(awards)

    rows = conn.execute("""
        SELECT b.judge_id AS jid, b.judge_name AS name, b.match_id, b.side,
               b.won, m.gov_score, m.n_ballots, t.season, r.is_elim,
               en.school AS entry_school
        FROM ballots b
        JOIN matches m ON m.match_id = b.match_id
        JOIN rounds r ON r.round_id = m.round_id
        JOIN tournaments t ON t.tourn_id = m.tourn_id
        LEFT JOIN entries en ON en.entry_id = b.entry_id
        WHERE b.judge_id IS NOT NULL AND b.judge_name IS NOT NULL
        ORDER BY b.judge_id, b.match_id, b.side
    """).fetchall()

    names: dict[int, str] = {}
    schools: dict[int, Counter] = defaultdict(Counter)
    seasons: dict[int, set] = defaultdict(set)
    rounds_seen: dict[int, set] = defaultdict(set)
    gov_actual: dict[int, list[float]] = defaultdict(list)
    gov_exp: dict[int, list[float]] = defaultdict(list)
    panel: dict[int, list[int]] = defaultdict(lambda: [0, 0])   # [agree, n]
    elim: dict[int, list[int]] = defaultdict(lambda: [0, 0])    # [elim, n]

    # Both sides of every ballot count toward "schools seen" - a judge sees
    # both teams in the room - but the vote-based stats (lean, agreement,
    # elim share, round count) must count each round once per judge, so they
    # are keyed on the first row seen for a (judge, match) pair. ORDER BY side
    # above means that is the gov-side row when one exists.
    picked: set[tuple[int, int]] = set()

    for r in rows:
        jid = r["jid"]
        names.setdefault(jid, r["name"])
        if r["season"] is not None:
            seasons[jid].add(r["season"])
        if r["entry_school"]:
            schools[jid][r["entry_school"]] += 1

        key = (jid, r["match_id"])
        if key in picked:
            continue
        picked.add(key)
        rounds_seen[jid].add(r["match_id"])

        elim[jid][1] += 1
        if r["is_elim"]:
            elim[jid][0] += 1

        voted_gov = (r["side"] == 1) == (r["won"] == 1)
        e = expected_gov.get(r["match_id"])
        if e is not None:
            gov_actual[jid].append(1.0 if voted_gov else 0.0)
            gov_exp[jid].append(e)

        if r["n_ballots"] and r["n_ballots"] >= 3 and r["gov_score"] is not None \
                and r["gov_score"] != 0.5:
            majority_gov = r["gov_score"] > 0.5
            panel[jid][1] += 1
            if voted_gov == majority_gov:
                panel[jid][0] += 1

    profiles = []
    for jid, name in names.items():
        n_rounds = len(rounds_seen[jid])
        row = {
            "judge_id": jid,
            "name": name,
            "rounds": n_rounds,
            "seasons": sorted(seasons[jid]),
            "schools_top5": None,
            "gov_actual": None, "gov_expected": None, "gov_lean": None,
            "panel_n": 0, "panel_agreement": None,
            "speaks_scale": None, "speaks_mean": None, "speaks_sd": None,
            "speaks_generosity": None, "speaks_n": 0,
            "elim_share": None,
        }
        if n_rounds < min_rounds:
            # "Below that, counts only": a bare workload record, nothing that
            # implies a measured rate off a handful of rounds.
            profiles.append(row)
            continue

        row["schools_top5"] = schools[jid].most_common(5)

        if gov_actual[jid]:
            row["gov_actual"] = round(statistics.fmean(gov_actual[jid]), 4)
            row["gov_expected"] = round(statistics.fmean(gov_exp[jid]), 4)
            row["gov_lean"] = round(row["gov_actual"] - row["gov_expected"], 4)

        agree, n = panel[jid]
        if n >= MIN_PANEL:
            row["panel_n"] = n
            row["panel_agreement"] = round(agree / n, 4)

        sbj = speaks_by_judge.get(jid)
        if sbj:
            row.update(sbj)

        e_elim, n_elim = elim[jid]
        row["elim_share"] = round(e_elim / n_elim, 4) if n_elim else None

        profiles.append(row)

    profiles.sort(key=lambda r: r["judge_id"])
    return profiles
