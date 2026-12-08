"""The prediction model that ships beside the Elo.

The Elo rating is the ranking, and it stays the ranking: one interpretable
number per debater that people read and argue about. This module is the other
job. It puts a probability on a head-to-head and is free to use anything that
correlates, because nobody reads a forecast as a verdict on their career.

It is a **regularised logistic model over per-person features, blended with the
raw Elo forecast by how much evidence exists about the least-established
debater in the round.** Three things follow from that shape and all three were
chosen deliberately:

1. **Linear, not a forest.** A gradient-boosted version was fitted and measured
   under the same protocol and is worth about 0.001 nats more, which does not
   pay for shipping a forest to a browser. The linear form is a dozen lines of
   JavaScript and can be written down as a formula, so `site/predict.js` is
   verifiably the same model rather than an approximation of it.
2. **Per-person features only.** Every feature is a property of a debater, a
   school, or the round's context, so the site carries one small row per person
   and assembles a matchup from two of them. Head-to-head records, common
   opponents and per-judge history are real signal and were measured; they are
   worth about 0.001 nats and would need an O(n^2) lookup in the bundle.
3. **One implementation of the features.** `assemble` is called by the training
   walk and by inference, so the model cannot be trained on one definition of
   "recent form" and served another. That class of bug is silent: every array
   stays the right length and only the accuracy quietly rots.

Everything here is causal. The walk reads a match's features from state built
only from earlier matches and never touches its own outcome. See
`docs/MODELING.md` for the evaluation protocol and the numbers.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass
from datetime import date as _date

from .ratings import BASE_RATING, EloParams, Match, expected, team_strength

# Feature order is part of the published contract: `bundle.params.predictor`
# carries coefficients in this order and `site/predict.js` assembles its vector
# in this order. Appending is safe, reordering is not.
FEATURES = [
    "elo_diff",          # team strength gap, in hundreds of rating points
    "elo_mean",          # how strong the round is overall
    "gap_gov", "gap_opp",        # within-partnership rating spread
    "exp_gov", "exp_opp", "exp_diff",      # log rounds of the least-seen member
    "form_gov", "form_opp", "form_diff",   # recent win rate, centred
    "speaks_gov", "speaks_opp", "speaks_diff",  # recent speaker-point z
    "rust_gov", "rust_opp",      # log days since the last round
    "school_diff",               # school mean rating gap
    "side_edge_gov", "side_edge_opp",  # this side versus their own average
    "offpeak_gov", "offpeak_opp",      # distance below career peak
    "vol_gov", "vol_opp",              # mean absolute rating move per round
    "career_gov", "career_opp",        # log days since first round
    "seasons_gov", "seasons_opp",      # seasons competed
    "sos_gov", "sos_opp", "sos_diff",  # mean rating of the field faced so far
    "mov_gov", "mov_opp", "mov_diff",  # mean ballot-share margin won by
    "same_school",
    "is_elim", "log_ballots", "log_field", "round_seq",
    "is_novice", "is_jv",        # open is the reference level
]

# Experience buckets for the blend with the raw Elo. Boundaries match the
# README's table so the two can be read against each other.
GATE_EDGES = (3, 10, 25, 50)

# Recent form and recent speaks both look back this far. Twenty rounds is about
# two tournaments, which is the horizon a coach would use.
FORM_WINDOW = 20

_EPOCH = _date(2000, 1, 1).toordinal()


def _days(date: str) -> int:
    return _date(int(date[0:4]), int(date[5:7]), int(date[8:10])).toordinal() - _EPOCH


@dataclass
class PersonState:
    """Everything the predictor knows about one debater, before a round.

    Deliberately small and all scalar: this is exactly what gets shipped in the
    bundle, one row per debater, so the browser can rebuild a matchup from two
    of them without any history.
    """
    rating: float = BASE_RATING
    peak: float = BASE_RATING
    rounds: int = 0
    wins: float = 0.0
    form_wins: float = 0.0
    form_n: int = 0
    speak_sum: float = 0.0
    speak_n: int = 0
    gov_rounds: int = 0
    gov_wins: float = 0.0
    move_sum: float = 0.0
    move_n: int = 0
    opp_rating_sum: float = 0.0
    margin_sum: float = 0.0
    first_day: int = 0
    last_day: int = 0
    seasons: int = 0
    last_season: int = 0

    def to_row(self) -> list[float]:
        return [getattr(self, f) for f in SNAPSHOT_FIELDS]

    @staticmethod
    def from_row(row) -> "PersonState":
        return PersonState(**{f: (int(v) if f in _INT_FIELDS else float(v))
                              for f, v in zip(SNAPSHOT_FIELDS, row)})


# The bundle ships one row per debater in exactly this order.
SNAPSHOT_FIELDS = ["rating", "peak", "rounds", "wins", "form_wins", "form_n",
                   "speak_sum", "speak_n", "gov_rounds", "gov_wins", "move_sum",
                   "move_n", "opp_rating_sum", "margin_sum", "first_day",
                   "last_day", "seasons", "last_season"]
_INT_FIELDS = {"rounds", "form_n", "speak_n", "gov_rounds", "move_n",
               "first_day", "last_day", "seasons", "last_season"}


@dataclass(frozen=True)
class Context:
    """What is known about the round itself when the pairing goes up."""
    day: int                 # days since 2000-01-01
    is_elim: int = 0
    n_ballots: int = 1
    field_size: int = 0
    round_seq: int = 1       # 1-based index of this round at this tournament
    division: str = "open"
    school_gov: str = ""
    school_opp: str = ""
    school_elo_gov: float = BASE_RATING
    school_elo_opp: float = BASE_RATING


def _team(states: list[PersonState], alpha: float) -> float:
    return team_strength([s.rating for s in states], alpha)


def _mean(values) -> float:
    values = list(values)
    return sum(values) / len(values) if values else 0.0


def assemble(gov: list[PersonState], opp: list[PersonState], ctx: Context,
             partner_alpha: float) -> list[float]:
    """The feature vector, in `FEATURES` order.

    Called by the training walk and by inference, so there is exactly one
    definition of every feature. `site/predict.js` mirrors this function line
    for line and `tools/predict_conformance.py` checks that it still does.

    Ratings are divided by 100 and counts are passed through log1p, so no
    feature is orders of magnitude larger than the rest and the L2 penalty is
    shared out evenly. Nothing here reads the round's outcome.
    """
    if not gov or not opp:
        raise ValueError("both teams need at least one debater")

    t_gov = _team(gov, partner_alpha)
    t_opp = _team(opp, partner_alpha)

    def gap(team):
        rs = [s.rating for s in team]
        return (max(rs) - min(rs)) / 100.0

    def exp_of(team):
        return math.log1p(min(s.rounds for s in team))

    def form_of(team):
        # A debater with no window yet contributes 0, which is "no information"
        # rather than "loses half the time": the intercept already carries the
        # base rate and a debut should not drag the team toward it twice.
        return _mean(s.form_wins / s.form_n - 0.5 if s.form_n else 0.0 for s in team)

    def speaks_of(team):
        return _mean(s.speak_sum / s.speak_n if s.speak_n else 0.0 for s in team)

    def rust_of(team):
        return _mean(math.log1p(max(0, ctx.day - s.last_day)) if s.rounds else 0.0
                     for s in team)

    def side_edge(team, is_gov: bool):
        out = []
        for s in team:
            if s.rounds < 5 or s.gov_rounds < 2 or s.rounds - s.gov_rounds < 2:
                out.append(0.0)
                continue
            overall = s.wins / s.rounds
            on_side = (s.gov_wins / s.gov_rounds if is_gov
                       else (s.wins - s.gov_wins) / (s.rounds - s.gov_rounds))
            out.append(on_side - overall)
        return _mean(out)

    def offpeak(team):
        return _mean(max(0.0, s.peak - s.rating) / 100.0 for s in team)

    def vol(team):
        return _mean(s.move_sum / s.move_n / 100.0 if s.move_n else 0.0 for s in team)

    def career(team):
        return _mean(math.log1p(max(0, ctx.day - s.first_day)) if s.rounds else 0.0
                     for s in team)

    def seasons(team):
        return _mean(float(s.seasons) for s in team)

    def sos(team):
        # Strength of schedule, as the mean rating of everyone faced so far.
        # This is the first-order version of a PageRank on the win graph: the
        # eigenvector form cannot be shipped as a per-person number and the Elo
        # already propagates transitive strength through its own updates, so
        # what is left to test is whether the raw field strength adds anything
        # the rating has not already absorbed.
        return _mean((s.opp_rating_sum / s.rounds - BASE_RATING) / 100.0
                     if s.rounds else 0.0 for s in team)

    def mov(team):
        # Margin of victory from ballot counts: a 3-0 and a 2-1 are both wins
        # and the rating treats them almost alike, so the average margin a
        # debater has been winning by is information the rating discards.
        return _mean(s.margin_sum / s.rounds if s.rounds else 0.0 for s in team)

    exp_gov, exp_opp = exp_of(gov), exp_of(opp)
    form_gov, form_opp = form_of(gov), form_of(opp)
    speaks_gov, speaks_opp = speaks_of(gov), speaks_of(opp)
    sos_gov, sos_opp = sos(gov), sos(opp)
    mov_gov, mov_opp = mov(gov), mov(opp)

    return [
        (t_gov - t_opp) / 100.0,
        ((t_gov + t_opp) / 2.0 - BASE_RATING) / 100.0,
        gap(gov), gap(opp),
        exp_gov, exp_opp, exp_gov - exp_opp,
        form_gov, form_opp, form_gov - form_opp,
        speaks_gov, speaks_opp, speaks_gov - speaks_opp,
        rust_of(gov), rust_of(opp),
        (ctx.school_elo_gov - ctx.school_elo_opp) / 100.0,
        side_edge(gov, True), side_edge(opp, False),
        offpeak(gov), offpeak(opp),
        vol(gov), vol(opp),
        career(gov), career(opp),
        seasons(gov), seasons(opp),
        sos_gov, sos_opp, sos_gov - sos_opp,
        mov_gov, mov_opp, mov_gov - mov_opp,
        1.0 if (ctx.school_gov and ctx.school_gov == ctx.school_opp) else 0.0,
        float(ctx.is_elim), math.log(max(1, ctx.n_ballots)),
        math.log1p(max(0, ctx.field_size)), math.log1p(max(0, ctx.round_seq)),
        1.0 if ctx.division == "novice" else 0.0,
        1.0 if ctx.division == "jv" else 0.0,
    ]


@dataclass
class Predictor:
    """The fitted model: standardisation, coefficients, and the Elo gate.

    `gate` is the weight on this model, per experience bucket; the remainder
    goes to the raw Elo forecast. The bucket is chosen by the least-established
    debater in the round, which is the quantity the Elo is worst at.
    """
    features: list[str]
    mean: list[float]
    scale: list[float]
    coef: list[float]
    intercept: float
    gate_edges: list[int]
    gate: list[float]
    partner_alpha: float
    side_adv: float
    # Which entries of the full `FEATURES` vector this model actually uses.
    # The shipped model is a ten-feature subset chosen by the size rule in
    # docs/MODELING.md, so `assemble` still returns all of them and the model
    # picks. Keeping the selection as explicit indices rather than as a name
    # lookup is what lets `site/predict.js` do the same thing without shipping
    # a string table it could disagree with.
    columns: list[int] | None = None
    version: int = 2

    def cols(self) -> list[int]:
        return list(range(len(self.coef))) if self.columns is None else self.columns

    def score(self, x: list[float]) -> float:
        """Raw model probability from a full assembled feature vector.

        ``x`` is always the complete `FEATURES` vector, whatever subset the
        model was fitted on, so a caller never has to know which features
        survived selection.
        """
        cols = self.cols()
        if len(cols) != len(self.coef):
            raise ValueError(f"{len(cols)} columns for {len(self.coef)} coefficients")
        if len(x) != len(FEATURES):
            raise ValueError(f"expected {len(FEATURES)} features, got {len(x)}")
        z = self.intercept
        for j, c in enumerate(cols):
            z += self.coef[j] * (x[c] - self.mean[j]) / self.scale[j]
        return 1.0 / (1.0 + math.exp(-max(-40.0, min(40.0, z))))

    def gate_weight(self, min_rounds: int) -> float:
        for i, edge in enumerate(self.gate_edges):
            if min_rounds < edge:
                return self.gate[i]
        return self.gate[len(self.gate_edges)]

    def blend(self, p_model: float, p_elo: float, min_rounds: int) -> float:
        w = self.gate_weight(min_rounds)
        return w * p_model + (1.0 - w) * p_elo

    def predict(self, gov: list[PersonState], opp: list[PersonState],
                ctx: Context) -> float:
        """P(Government wins), gate and all. The shipped forecast."""
        x = assemble(gov, opp, ctx, self.partner_alpha)
        p_model = self.score(x)
        p_elo = expected(_team(gov, self.partner_alpha),
                         _team(opp, self.partner_alpha), self.side_adv)
        return self.blend(p_model, p_elo,
                          min(s.rounds for s in gov + opp))

    def to_json(self) -> dict:
        d = asdict(self)
        d["features"] = list(self.features)
        return d

    @staticmethod
    def from_json(d: dict) -> "Predictor":
        """Extra keys are ignored on purpose: the shipped file also carries
        provenance (`trained_through`, `measured_test_log_loss`) that is for a
        reader rather than for the arithmetic, and a new one appearing must not
        break every consumer."""
        fields = set(Predictor.__dataclass_fields__)
        return Predictor(**{k: v for k, v in d.items() if k in fields})


def load(path) -> Predictor:
    with open(path) as f:
        return Predictor.from_json(json.load(f))


# --- the ship gate -----------------------------------------------------------
#
# One fixed test era is not enough evidence for a model with this many
# coefficients, and choosing a winner from a table of test-era scores is itself
# a selection on the test set. So what decides whether this model may ship is a
# rolling-origin evaluation, refitted from scratch on every fold, and the
# criterion is checked here rather than by a person reading a table. A future
# refit that stops generalising cannot get past `tools/fit_predictor.py --final`.

ROLLING_FOLDS = (2022, 2023, 2024, 2025)
ROLLING_MIN_SIGNIFICANT = 3     # folds whose CI must exclude zero
ROLLING_SIZE_RULE = 0.80        # share of the gain a smaller model must reach


def rolling_gate(report: dict, variant: str = "predictor") -> tuple[bool, str]:
    """Does a rolling-origin report clear the criterion fixed in docs/MODELING.md?

    ``report`` is what `tools/rolling_eval.py` writes: ``{"folds": [{"season":
    int, "delta": float, "lo": float, "hi": float, "<variant>": {...}}, ...]}``
    where ``delta`` is that model's mean log loss minus the re-tuned Elo's on
    that fold, so negative is the model winning.

    ``variant`` picks which model in the report is being judged, and it matters:
    what ships is the ten-feature subset, so gating on the thirty-nine-feature
    one would be certifying a model nobody runs. The caller passes the shape it
    is about to write out.

    Returns ``(passed, reason)``. The reason is written into the failure so
    whoever hits it does not have to re-derive which half of the rule broke.
    """
    # Read-only by contract. An earlier version pulled the variant's sub-dict
    # out and called setdefault("season", ...) on it, which mutated the caller's
    # report in place: the evidence file written next to the model came out
    # carrying a key the merged report did not have, and judging two variants in
    # a row polluted the first one's numbers with the second's. A validator that
    # edits what it is validating is the wrong shape whatever the edit is.
    raw_folds = report.get("folds") or []
    folds = []
    for raw in raw_folds:
        sub = raw.get(variant)
        row = dict(sub) if isinstance(sub, dict) else dict(raw)
        row.setdefault("season", raw.get("season"))
        folds.append(row)
    if any(f.get("season") is None for f in folds):
        return False, "the rolling report has a fold with no season on it"
    have = sorted(int(f["season"]) for f in folds)
    if have != sorted(ROLLING_FOLDS):
        return False, (f"rolling report covers seasons {have}, "
                       f"the criterion needs {sorted(ROLLING_FOLDS)}")
    wrong_sign = [int(f["season"]) for f in folds if f["delta"] >= 0]
    if wrong_sign:
        return False, (f"the predictor does not beat the re-tuned Elo on "
                       f"season {wrong_sign}, and the sign must never flip")
    significant = [int(f["season"]) for f in folds if f["hi"] < 0]
    if len(significant) < ROLLING_MIN_SIGNIFICANT:
        return False, (f"only {len(significant)} of {len(folds)} folds have an "
                       f"interval excluding zero, and the criterion needs "
                       f"{ROLLING_MIN_SIGNIFICANT}")
    return True, (f"the {variant} beats the re-tuned Elo on all {len(folds)} folds, "
                  f"{len(significant)} of them with the interval excluding zero")


# --- speaker points, standardised without reading forward ---------------------
#
# `ratings.load_speaks` standardises a speaker score inside its (event, judge)
# cell using EVERY ballot that judge ever cast, including ones after the round
# being scored. For the Elo that is harmless, because the shipped parameters
# give speaker points no weight in the update at all. For a predictor feature it
# is a leak: the score is from the right round, but its normalising constants
# are not, and a bounded leak in a production feature is still a leak.
#
# This is the same idea done causally. Each ballot is standardised against what
# was known about that judge *strictly before* the round it was cast in, as an
# expanding window. A judge with few prior ballots has an unreliable mean and a
# worse standard deviation, so both are shrunk toward the event's running
# statistics, and the event's toward the whole pool's - which is the same
# fallback ladder `load_speaks` uses, just evaluated at the right moment.

SPEAK_JUDGE_KAPPA = 8.0   # prior ballots a judge needs to be trusted on its own
SPEAK_EVENT_KAPPA = 20.0  # and the same for an event against the global pool
SPEAK_Z_CLIP = 4.0


class _Running:
    """Count, mean and variance, maintained by Welford so one pass suffices."""

    __slots__ = ("n", "mean", "m2")

    def __init__(self) -> None:
        self.n = 0
        self.mean = 0.0
        self.m2 = 0.0

    def add(self, x: float) -> None:
        self.n += 1
        d = x - self.mean
        self.mean += d / self.n
        self.m2 += d * (x - self.mean)

    @property
    def var(self) -> float:
        return self.m2 / self.n if self.n > 1 else 0.0


def _shrink(child: _Running, parent_mean: float, parent_var: float,
            kappa: float) -> tuple[float, float]:
    """Blend a cell's own statistics toward its parent's by evidence count."""
    w = child.n / (child.n + kappa)
    mean = w * child.mean + (1.0 - w) * parent_mean
    var = w * child.var + (1.0 - w) * parent_var
    return mean, var


def load_causal_speaks(conn, matches: list[Match]) -> dict[tuple[int, int], float]:
    """(match, debater) -> speaker-score z, using only earlier ballots.

    ``matches`` fixes the chronological order, so this agrees exactly with the
    order the rating engine replays in. Rounds are processed whole: every ballot
    in a round is standardised against statistics that exclude the entire round,
    so two debaters in the same room cannot normalise each other either.

    A round with nothing to standardise against - the first ballots a judge, an
    event and the pool have ever seen - yields no entry at all, which the
    feature reads as "no information" rather than as an average performance.
    """
    raw: dict[int, list[tuple[int, int, float, int]]] = {}
    for r in conn.execute("""
            SELECT b.match_id, b.judge_id, sp.person_id, sp.points, m.event_id
            FROM speaker_points sp
            JOIN ballots b ON b.ballot_id = sp.ballot_id
            JOIN matches m ON m.match_id = b.match_id
            WHERE sp.points IS NOT NULL"""):
        raw.setdefault(r["match_id"], []).append(
            (r["judge_id"], r["person_id"], float(r["points"]), r["event_id"]))

    judges: dict[int, _Running] = {}
    events: dict[int, _Running] = {}
    pool = _Running()
    out: dict[tuple[int, int], float] = {}

    for m in matches:
        rows = raw.get(m.match_id)
        if not rows:
            continue
        acc: dict[int, list[float]] = {}
        for judge_id, person_id, points, event_id in rows:
            if pool.n < 2 or pool.var <= 1e-9:
                continue
            ev = events.get(event_id)
            e_mean, e_var = (_shrink(ev, pool.mean, pool.var, SPEAK_EVENT_KAPPA)
                             if ev is not None else (pool.mean, pool.var))
            ju = judges.get(judge_id)
            mu, var = (_shrink(ju, e_mean, e_var, SPEAK_JUDGE_KAPPA)
                       if ju is not None else (e_mean, e_var))
            if var <= 1e-9:
                continue
            z = (points - mu) / math.sqrt(var)
            acc.setdefault(person_id, []).append(
                max(-SPEAK_Z_CLIP, min(SPEAK_Z_CLIP, z)))
        for person_id, zs in acc.items():
            out[(m.match_id, person_id)] = sum(zs) / len(zs)
        # Absorb the whole round only after every ballot in it has been scored.
        for judge_id, _person_id, points, event_id in rows:
            judges.setdefault(judge_id, _Running()).add(points)
            events.setdefault(event_id, _Running()).add(points)
            pool.add(points)
    return out


# --- the causal walk ---------------------------------------------------------

def walk(matches: list[Match], params: EloParams, schools: dict[int, str],
         speaks=None, leagues=None, on_row=None, feature_speaks=None):
    """Replay every match, emitting the feature vector as it stood beforehand.

    The Elo ratings come from `run_elo` itself, through its `on_predict` hook,
    so the rating feature is exactly the number the site displays rather than a
    second implementation of the same arithmetic drifting away from it. Every
    other piece of state is maintained here.

    ``speaks`` is handed to the engine unchanged, so the ratings are exactly the
    ones the site displays. ``feature_speaks`` is what the speaker-point features
    accumulate from, and should be `load_causal_speaks`: the engine's table is
    standardised over the whole database, which the Elo does not care about
    because speaker points carry no weight in its update, and which a predictor
    feature must not inherit.

    Returns ``(rows, meta, states, school_elo)``: the feature matrix, one meta
    dict per row, the final per-person snapshot and the final per-school mean.
    Both snapshots are what gets exported to the bundle.
    """
    from .ratings import run_elo

    if feature_speaks is None:
        feature_speaks = speaks

    states: dict[int, PersonState] = {}
    school_sum: dict[str, float] = {}
    school_n: dict[str, int] = {}
    round_seq: dict[tuple[int, int], int] = {}
    rows: list[list[float]] = []
    meta: list[dict] = []

    def school_elo(pids) -> float:
        """Running mean of the last known rating of everyone from that school.

        Maintained incrementally below rather than recomputed, because the only
        alternative at this size is a second full pass per round.
        """
        vals = []
        for p in pids:
            s = schools.get(p)
            if s and school_n.get(s):
                vals.append(school_sum[s] / school_n[s])
        return _mean(vals) if vals else BASE_RATING

    def observe(pid: int, r: float, day: int) -> PersonState:
        """Fold in the rating this debater carries INTO the round.

        A pre-round rating is knowable before the round, so peak, volatility and
        the school mean may all use it without leaking anything.
        """
        st = states.get(pid)
        school = schools.get(pid)
        if st is None:
            st = PersonState(rating=r, peak=r, first_day=day, last_day=day)
            states[pid] = st
            if school:
                school_sum[school] = school_sum.get(school, 0.0) + r
                school_n[school] = school_n.get(school, 0) + 1
        else:
            if school:
                school_sum[school] += r - st.rating
            st.move_sum += abs(r - st.rating)
            st.move_n += 1
            st.rating = r
            if r > st.peak:
                st.peak = r
        return st

    def on_predict(m: Match, gov_ratings, opp_ratings, state, lg):
        day = _days(m.date[:10])
        gov = [observe(pid, r, day) for pid, r in zip(m.gov, gov_ratings)]
        opp = [observe(pid, r, day) for pid, r in zip(m.opp, opp_ratings)]

        key = (m.tourn_id, m.event_id)
        seq = round_seq.get(key, 0) + 1
        round_seq[key] = seq
        ctx = Context(
            day=day, is_elim=int(m.is_elim), n_ballots=max(1, int(m.n_ballots)),
            field_size=int(m.field_size), round_seq=seq, division=m.division,
            school_gov=schools.get(m.gov[0], ""), school_opp=schools.get(m.opp[0], ""),
            school_elo_gov=school_elo(m.gov), school_elo_opp=school_elo(m.opp))

        x = assemble(gov, opp, ctx, params.partner_alpha)
        p_elo = expected(_team(gov, params.partner_alpha),
                         _team(opp, params.partner_alpha), params.side_adv)
        row_meta = {"match_id": m.match_id, "tourn_id": m.tourn_id,
                    "date": m.date[:10], "season": m.season, "y": m.gov_score,
                    "p_elo": p_elo,
                    "min_rounds": min(s.rounds for s in gov + opp)}
        rows.append(x)
        meta.append(row_meta)
        if on_row is not None:
            on_row(x, row_meta)

        # --- absorb the result. Everything above this line is causal. ---
        faced = {True: _team(opp, params.partner_alpha),
                 False: _team(gov, params.partner_alpha)}
        for side, team, pids, won in ((True, gov, m.gov, m.gov_score),
                                      (False, opp, m.opp, 1.0 - m.gov_score)):
            for st, pid in zip(team, pids):
                st.rounds += 1
                st.wins += won
                st.opp_rating_sum += faced[side]
                st.margin_sum += 2.0 * won - 1.0
                st.form_wins += won
                st.form_n += 1
                if st.form_n > FORM_WINDOW:
                    # A plain window, kept as running totals rather than a deque
                    # so the state stays exportable as a fixed row of numbers.
                    # Dropping the AVERAGE rather than the oldest observation is
                    # the price of that, and it is an exponential-ish window in
                    # practice.
                    st.form_wins -= st.form_wins / st.form_n
                    st.form_n -= 1
                if side:
                    st.gov_rounds += 1
                    st.gov_wins += won
                if feature_speaks is not None:
                    v = feature_speaks.get((m.match_id, pid))
                    if v is not None:
                        z = v[0] if isinstance(v, tuple) else v
                        st.speak_sum += z
                        st.speak_n += 1
                        if st.speak_n > FORM_WINDOW:
                            st.speak_sum -= st.speak_sum / st.speak_n
                            st.speak_n -= 1
                st.last_day = day
                # Matches arrive in date order, so a season that is not the one
                # last seen is a new one; no set is needed and the state stays
                # exportable as a fixed row of numbers.
                if m.season != st.last_season:
                    st.last_season = m.season
                    st.seasons += 1

    final_state, _preds = run_elo(matches, params, predict_from=None,
                                  schools=schools, leagues=leagues, speaks=speaks,
                                  on_predict=on_predict)

    # The snapshot that ships has to describe the debater AFTER their last round,
    # and the walk only ever saw pre-round ratings, so the final ratings are
    # folded in here. Everything else is already up to date.
    for pid in sorted(states):
        st = states[pid]
        r = final_state.rating.get(pid)
        if r is None:
            continue
        school = schools.get(pid)
        if school:
            school_sum[school] += r - st.rating
        st.move_sum += abs(r - st.rating)
        st.move_n += 1
        st.rating = r
        if r > st.peak:
            st.peak = r

    school_elo_final = {s: school_sum[s] / school_n[s]
                        for s in sorted(school_sum) if school_n[s]}
    return rows, meta, states, school_elo_final
