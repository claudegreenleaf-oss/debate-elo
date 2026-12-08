"""Speaker points: collection, cleaning and reporting.

Deliberately kept out of the rating system - these are recorded and reported as
their own dataset, not folded into Elo.

Speaker points are the dirtiest field on Tabroom. Different tournaments run
entirely different scales (a 30-point scale with everything between 26 and 30, a
100-point scale, occasionally a 0-50 or a rank), individual judges sit at wildly
different generosity levels, and there is a steady trickle of junk: zeros for
no-shows, placeholder values, forfeits recorded as full marks.

Cleaning therefore happens in two stages.

**Tournament.** Raw points are z-scored within each *event* - that is, each
division of each tournament, since a novice and an open pool at the same
tournament are marked on visibly different curves. This absorbs the scale
differences and the overall level of the field, so a 27.5 here and an 85 there
become comparable.

**Judge.** Judges differ enormously in generosity, and the naive fix - z-scoring
against each judge's own average - is wrong, because a judge who only sits
elimination panels legitimately sees better speakers. Subtracting their high
average would erase real quality. Instead the model is additive,

    points_z  =  judge_effect + debater_effect + noise

fitted by alternating least squares: estimate judge effects holding debaters
fixed, then debaters holding judges fixed, and repeat. That separates "this
judge marks high" from "this judge saw good debaters", because a generous judge
is identified by scoring *the same debaters* above what other judges gave them.
Judge effects are shrunk toward zero by ballot count, so a judge with three
rounds cannot acquire a large correction.
"""
from __future__ import annotations

import sqlite3
import statistics
from collections import defaultdict

# Plausible operating range for each scale family, used to spot junk.
SCALES = (
    ("30-point", 15.0, 30.5),
    ("50-point", 30.6, 50.5),
    ("100-point", 50.6, 100.5),
)
MIN_SAMPLES = 12   # below this an event's own mean/sd is not worth trusting
JUDGE_PRIOR = 8.0  # pseudo-ballots shrinking each judge effect toward zero
FIT_ROUNDS = 30    # alternating least-squares passes


def _classify(median: float) -> str:
    for name, lo, hi in SCALES:
        if lo <= median <= hi:
            return name
    return "unknown"


def event_scales(conn: sqlite3.Connection) -> dict[int, dict]:
    """Infer each event's speaker-point scale and spread.

    Normalisation is per *event* rather than per tournament: a novice and an
    open division at the same tournament are judged on visibly different curves.
    """
    raw: dict[int, list[float]] = defaultdict(list)
    sql = """
        SELECT m.event_id, sp.points
        FROM speaker_points sp
        JOIN ballots b ON b.ballot_id = sp.ballot_id
        JOIN matches m ON m.match_id = b.match_id
        WHERE sp.points IS NOT NULL
    """
    for row in conn.execute(sql):
        raw[row["event_id"]].append(row["points"])

    out: dict[int, dict] = {}
    for event_id, values in raw.items():
        clean = [v for v in values if v > 0]
        if not clean:
            out[event_id] = {"scale": "unknown", "n": 0, "usable": False}
            continue
        median = statistics.median(clean)
        scale = _classify(median)
        lo, hi = next(((a, b) for n, a, b in SCALES if n == scale), (0.0, 1e9))
        # Trim to the scale's plausible band before measuring the field, so a
        # handful of zeros or stray 99s do not set the normalisation.
        band = [v for v in clean if lo <= v <= hi]
        usable = len(band) >= MIN_SAMPLES
        out[event_id] = {
            "scale": scale,
            "n": len(values),
            "n_clean": len(band),
            "median": median,
            "mean": statistics.fmean(band) if band else None,
            "sd": statistics.pstdev(band) if len(band) > 1 else None,
            "lo": lo,
            "hi": hi,
            "usable": usable and bool(band),
        }
    return out


def is_plausible(points: float | None, scale: dict) -> bool:
    """Reject junk: missing, non-positive, or outside the event's scale band."""
    if points is None or points <= 0:
        return False
    return scale["lo"] <= points <= scale["hi"]


def fit_judge_effects(
    awards: list[dict],
    prior: float = JUDGE_PRIOR,
    rounds: int = FIT_ROUNDS,
) -> tuple[dict[int, float], dict[int, float]]:
    """Separate judge generosity from the quality of the debaters they saw.

    Alternating least squares on ``z = judge_effect + debater_effect``. A judge
    is only marked as generous if they score *the same debaters* higher than
    other judges did, so a judge whose average is high purely because they sat
    elimination rounds ends up with an effect near zero.

    Returns ``(judge_effects, debater_effects)``.
    """
    usable = [a for a in awards if a["valid"] and a["z"] is not None and a["judge_id"]]
    judge_effect: dict[int, float] = {}
    debater_effect: dict[int, float] = {}
    if not usable:
        return judge_effect, debater_effect

    # Compact integer ids and flat lists rather than dicts of dicts. The maths is
    # unchanged; the shape is not. This runs `rounds` (30) alternating sweeps
    # over every award, and the original did a dict item access and a dict.get
    # per award per side per sweep - 30 x 2 x 349k = ~21M dict operations for
    # parli alone, which made this ~47% of the entire publish. List indexing by
    # a dense integer is several times cheaper than hashing an arbitrary id.
    jid_of: dict[int, int] = {}
    pid_of: dict[int, int] = {}
    j_of_award: list[int] = []
    p_of_award: list[int] = []
    z_of_award: list[float] = []
    for a in usable:
        jid = a["judge_id"]
        j = jid_of.get(jid)
        if j is None:
            j = jid_of[jid] = len(jid_of)
        pid = a["person_id"]
        q = pid_of.get(pid)
        if q is None:
            q = pid_of[pid] = len(pid_of)
        j_of_award.append(j)
        p_of_award.append(q)
        z_of_award.append(a["z"])

    nj, npx = len(jid_of), len(pid_of)
    # Per judge, the debaters they saw; per debater, the judges who saw them.
    judge_partners: list[list[int]] = [[] for _ in range(nj)]
    debater_partners: list[list[int]] = [[] for _ in range(npx)]
    # sum(z) per judge and per debater is constant across sweeps, so it is
    # hoisted out of the loop entirely - the sweep only re-sums the effects.
    zsum_j = [0.0] * nj
    zsum_p = [0.0] * npx
    for k, z in enumerate(z_of_award):
        j, q = j_of_award[k], p_of_award[k]
        judge_partners[j].append(q)
        debater_partners[q].append(j)
        zsum_j[j] += z
        zsum_p[q] += z

    je = [0.0] * nj
    de = [0.0] * npx
    j_denom = [len(judge_partners[j]) + prior for j in range(nj)]
    p_denom = [float(len(debater_partners[q])) for q in range(npx)]

    for _ in range(rounds):
        for j in range(nj):
            resid = zsum_j[j]
            for q in judge_partners[j]:
                resid -= de[q]
            # Shrink by ballot count: three rounds cannot buy a big correction.
            je[j] = resid / j_denom[j]
        for q in range(npx):
            resid = zsum_p[q]
            for j in debater_partners[q]:
                resid -= je[j]
            de[q] = resid / p_denom[q]

    # Judge effects are only meaningful relative to each other; centre them so
    # the adjustment does not shift the whole population.
    if nj:
        mean = sum(je) / nj
        je = [x - mean for x in je]
    judge_effect = {jid: je[j] for jid, j in jid_of.items()}
    debater_effect = {pid: de[q] for pid, q in pid_of.items()}
    return judge_effect, debater_effect


def collect(conn: sqlite3.Connection, adjust_judges: bool = True) -> list[dict]:
    """Every speaker-point award, tagged with its event scale and z-scores."""
    scales = event_scales(conn)
    sql = """
        SELECT sp.person_id, sp.points, sp.ballot_id, b.judge_id, b.side,
               m.event_id, m.tourn_id, m.match_id, r.is_elim,
               t.season, t.start AS date, e.division
        FROM speaker_points sp
        JOIN ballots b ON b.ballot_id = sp.ballot_id
        JOIN matches m ON m.match_id = b.match_id
        JOIN rounds r ON r.round_id = m.round_id
        JOIN tournaments t ON t.tourn_id = m.tourn_id
        JOIN events e ON e.event_id = m.event_id
    """
    out = []
    for row in conn.execute(sql):
        scale = scales.get(row["event_id"])
        if not scale:
            continue
        ok = is_plausible(row["points"], scale)
        z = None
        if ok and scale["usable"] and scale["sd"]:
            z = (row["points"] - scale["mean"]) / scale["sd"]
        out.append({
            "person_id": row["person_id"],
            "points": row["points"],
            "z": z,
            "valid": ok,
            "scale": scale["scale"],
            "event_id": row["event_id"],
            "tourn_id": row["tourn_id"],
            "season": row["season"],
            "date": (row["date"] or "")[:10],
            "division": row["division"],
            "is_elim": row["is_elim"],
            "judge_id": row["judge_id"],
            "match_id": row["match_id"],
            "z_adj": None,
            "points_adj": None,
        })

    if adjust_judges:
        judge_effect, _ = fit_judge_effects(out)
        for a in out:
            if a["z"] is not None:
                a["z_adj"] = a["z"] - judge_effect.get(a["judge_id"], 0.0)
                sc = scales.get(a["event_id"])
                # "What an average judge would have given": the same event
                # mean/sd the raw z came from, applied to the judge-corrected
                # z, so the units are points again rather than standard
                # deviations. Roadmap 2.17.
                if sc and sc.get("mean") is not None and sc.get("sd"):
                    a["points_adj"] = sc["mean"] + a["z_adj"] * sc["sd"]
    return out


def by_debater(
    conn: sqlite3.Connection,
    min_ballots: int = 10,
    season: int | None = None,
    division: str | None = None,
    awards: list[dict] | None = None,
) -> list[dict]:
    """Per-debater speaker-point summary, ranked by normalised score.

    ``awards`` lets a caller that already holds `collect(conn)` avoid paying for
    it again: collect re-runs a five-way join over every speaker point and a
    30-sweep alternating-least-squares judge fit, and publish needs the same
    awards three times over.
    """
    if awards is None:
        awards = collect(conn)
    people = {
        r["person_id"]: r for r in conn.execute("SELECT * FROM debaters")
    }

    grouped: dict[int, list[dict]] = defaultdict(list)
    for a in awards:
        if season is not None and a["season"] != season:
            continue
        if division and a["division"] != division:
            continue
        grouped[a["person_id"]].append(a)

    rows = []
    for pid, items in grouped.items():
        valid = [a for a in items if a["valid"]]
        zs = [a["z"] for a in valid if a["z"] is not None]
        zadj = [a["z_adj"] for a in valid if a["z_adj"] is not None]
        if len(valid) < min_ballots:
            continue
        raw = [a["points"] for a in valid]
        person = people.get(pid)
        # Trimmed mean on the dominant scale only, so mixed-scale careers do
        # not produce a meaningless average.
        scale_counts: dict[str, int] = defaultdict(int)
        for a in valid:
            scale_counts[a["scale"]] += 1
        main_scale = max(scale_counts, key=scale_counts.get) if scale_counts else None
        same = sorted(a["points"] for a in valid if a["scale"] == main_scale)
        trimmed = same[1:-1] if len(same) > 4 else same
        # Same dominant-scale restriction as `avg`: an "adjusted average" that
        # mixed a 30-point career with a 100-point one would be meaningless.
        padj = [a["points_adj"] for a in valid
                if a["scale"] == main_scale and a["points_adj"] is not None]

        rows.append({
            "person_id": pid,
            "name": (person["display_name"] if person else None) or f"Debater {pid}",
            "school": (person["school"] if person else None) or "",
            "z_mean": round(statistics.fmean(zs), 3) if zs else None,
            "z_adj_mean": round(statistics.fmean(zadj), 3) if zadj else None,
            "z_n": len(zs),
            "scale": main_scale,
            "avg": round(statistics.fmean(same), 2) if same else None,
            "avg_trimmed": round(statistics.fmean(trimmed), 2) if trimmed else None,
            "adjusted_mean": round(statistics.fmean(padj), 2) if padj else None,
            "best": round(max(same), 2) if same else None,
            "ballots": len(valid),
            "dropped": len(items) - len(valid),
            "raw_avg_all_scales": round(statistics.fmean(raw), 2) if raw else None,
        })

    rows.sort(key=lambda r: (r["z_adj_mean"] is None, -(r["z_adj_mean"] or 0)))
    for i, r in enumerate(rows, 1):
        r["rank"] = i
    return rows


def tournament_awards(
    conn: sqlite3.Connection, awards: list[dict] | None = None,
) -> list[dict]:
    """Roadmap 2.17's per-tournament half: who won speaks at each
    tournament-event, judge-corrected, best adjusted average first.

    A speaker award at a single tournament is normally handed out on the raw
    total - so a debater who happened to draw a generous judge wins it purely
    on that draw. This orders the same field on ``points_adj`` instead: each
    ballot's points with that judge's fitted effect (see the module
    docstring's ``points_z = judge_effect + debater_effect``) removed. Ties in
    the raw total that a harsh-versus-generous draw created are exactly what
    this is meant to break.

    One row per (tourn_id, event_id, rank); ``adjusted_points``/``raw_points``
    are that debater's own mean over their valid ballots at that tournament
    only - a career average would defeat the point of a *per-tournament*
    award.
    """
    if awards is None:
        awards = collect(conn)
    people = {r["person_id"]: r for r in conn.execute("SELECT * FROM debaters")}

    groups: dict[tuple, list[dict]] = defaultdict(list)
    for a in awards:
        if a["valid"] and a["points_adj"] is not None:
            groups[(a["tourn_id"], a["event_id"], a["person_id"])].append(a)

    by_event: dict[tuple, list[dict]] = defaultdict(list)
    for (tid, eid, pid), items in groups.items():
        person = people.get(pid)
        by_event[(tid, eid)].append({
            "tourn_id": tid,
            "event_id": eid,
            "division": items[0]["division"],
            "person_id": pid,
            "name": (person["display_name"] if person else None) or f"Debater {pid}",
            "school": (person["school"] if person else None) or "",
            "adjusted_points": round(statistics.fmean(a["points_adj"] for a in items), 2),
            "raw_points": round(statistics.fmean(a["points"] for a in items), 2),
            "ballots": len(items),
        })

    out = []
    for key in sorted(by_event.keys()):
        rows = by_event[key]
        rows.sort(key=lambda r: (-r["adjusted_points"], r["person_id"]))
        for i, r in enumerate(rows, 1):
            r["rank"] = i
            out.append(r)
    return out


def validate_adjustment(conn: sqlite3.Connection, awards: list[dict] | None = None,
                        min_prior: int = 1) -> dict:
    """Held-out check for roadmap 2.17: does the judge correction actually
    help predict a debater's speaks, or does it just move the numbers around?

    The judge-effect fit itself uses the FULL history (as the roadmap item
    asks) - that part is not held out. What is held out is the *use* of the
    fitted numbers: for every debater who has a tournament preceded by at
    least ``min_prior`` earlier ones, this predicts their mean z at the next
    tournament two ways - the mean of their prior RAW z's, and the mean of
    their prior JUDGE-ADJUSTED z's - and scores each against what actually
    happened there. Both predictors and the target are in z-score units (the
    same event-normalised scale speaks.py already uses), so a 30-point career
    and a 100-point one compare on equal footing; "raw speaks" here means the
    unadjusted z, not the adjusted one, on both sides of the comparison.

    Returns MAE and R^2 for each predictor plus the improvement, and the
    number of (debater, tournament) transitions the comparison rests on.
    """
    if awards is None:
        awards = collect(conn)

    by_person_tourn: dict[tuple, list[dict]] = defaultdict(list)
    for a in awards:
        if a["valid"] and a["z"] is not None:
            by_person_tourn[(a["person_id"], a["tourn_id"])].append(a)

    per_person: dict[int, list[tuple]] = defaultdict(list)
    for (pid, tid), items in by_person_tourn.items():
        date = items[0]["date"]
        z_mean = statistics.fmean(a["z"] for a in items)
        adj = [a["z_adj"] for a in items if a["z_adj"] is not None]
        z_adj_mean = statistics.fmean(adj) if adj else z_mean
        per_person[pid].append((date, tid, z_mean, z_adj_mean))

    baseline_err, adjusted_err, actual_vals = [], [], []
    for pid, tourns in per_person.items():
        tourns.sort(key=lambda t: (t[0], t[1]))   # chronological, ties by tourn_id
        for i in range(min_prior, len(tourns)):
            prior = tourns[:i]
            actual = tourns[i][2]                  # target: that tournament's raw mean z
            baseline_pred = statistics.fmean(t[2] for t in prior)
            adjusted_pred = statistics.fmean(t[3] for t in prior)
            baseline_err.append(actual - baseline_pred)
            adjusted_err.append(actual - adjusted_pred)
            actual_vals.append(actual)

    n = len(actual_vals)
    if n == 0:
        return {"n": 0}

    def mae(errs):
        return statistics.fmean(abs(e) for e in errs)

    def r2(errs, actuals):
        mean_a = statistics.fmean(actuals)
        ss_res = sum(e * e for e in errs)
        ss_tot = sum((a - mean_a) ** 2 for a in actuals)
        return 1.0 - ss_res / ss_tot if ss_tot > 0 else None

    def _round(v):
        return round(v, 4) if v is not None else None

    baseline_mae, adjusted_mae = mae(baseline_err), mae(adjusted_err)
    return {
        "n": n,
        "baseline_mae": round(baseline_mae, 4),
        "adjusted_mae": round(adjusted_mae, 4),
        "mae_improvement": round(baseline_mae - adjusted_mae, 4),
        "baseline_r2": _round(r2(baseline_err, actual_vals)),
        "adjusted_r2": _round(r2(adjusted_err, actual_vals)),
    }


def audit(conn: sqlite3.Connection, awards: list[dict] | None = None) -> dict:
    """Data-quality report on the speaker-point corpus."""
    scales = event_scales(conn)
    if awards is None:
        awards = collect(conn)

    by_scale: dict[str, int] = defaultdict(int)
    for s in scales.values():
        by_scale[s.get("scale", "unknown")] += 1

    invalid = [a for a in awards if not a["valid"]]
    zeros = sum(1 for a in awards if a["points"] is not None and a["points"] == 0)
    missing = sum(1 for a in awards if a["points"] is None)
    negative = sum(1 for a in awards if a["points"] is not None and a["points"] < 0)
    out_of_band = len(invalid) - zeros - missing - negative

    judge_effect, _ = fit_judge_effects(awards)
    spread = (
        statistics.pstdev(judge_effect.values()) if len(judge_effect) > 1 else 0.0
    )
    unusable_events = [e for e, s in scales.items() if not s.get("usable")]
    return {
        "judges_modelled": len(judge_effect),
        "judge_effect_sd": round(spread, 3),
        "judge_effect_range": (
            round(min(judge_effect.values()), 2) if judge_effect else None,
            round(max(judge_effect.values()), 2) if judge_effect else None,
        ),
        "events_with_speaks": len(scales),
        "events_by_scale": dict(by_scale),
        "events_unnormalisable": len(unusable_events),
        "awards_total": len(awards),
        "awards_valid": len(awards) - len(invalid),
        "awards_rejected": len(invalid),
        "rejected_missing": missing,
        "rejected_zero": zeros,
        "rejected_negative": negative,
        "rejected_out_of_band": out_of_band,
        "normalised": sum(1 for a in awards if a["z"] is not None),
    }
