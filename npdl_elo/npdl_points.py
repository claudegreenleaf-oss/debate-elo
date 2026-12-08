"""Port of the NPDL's points calculator and the rules it implements.

Two documents are the specification, both under ``docs/npdl/``:

- ``calculator.js`` is the NPDL's own points calculator, copied verbatim from
  parliamentarydebate.org/calculator. It IS the specification for XXI.2, 2.C,
  2.D, 2.E, 2.F, 3, and 5 (everything an invitational's points depend on),
  and is ported literally as ``calc_tournament_points`` below: same table,
  same arithmetic, same order of operations.
- ``article-xxi-xxii.txt`` is the governing text (League Rules, Article XXI
  Rankings and Article XXII TOC qualification). It covers what the
  calculator's free-form input boxes stand for (the number-of-prelims
  adjustment, the non-breaking prelim-record score, the points floor), plus
  everything the calculator has no UI for at all: eligibility (XXI.1), the
  NPDL TOC's own formula (XXI.4.A), CHSSA member-league tournaments
  (XXI.4.B), CHSSA/OSAA qualifiers (XXI.4.C), season totals (XXI.7),
  individual rank (XXI.8) and school points (XXI.9).

Every function here is a pure function of explicit inputs: no database, no
I/O, so each one can be tested against hand-built numbers and against the
calculator's own arithmetic directly. Building those inputs from
``data/npdl.sqlite`` is a separate concern, in ``npdl_points_db.py``.

No function in this module ever raises on a value it can score as zero (an
ineligible tournament scores 0 points, not an exception) but a caller passing
a structurally nonsensical combination - a negative field size, an
``elim_reached`` outside 1..8 - gets a ``ValueError`` rather than a silently
wrong number, per the "fail loudly" rule for this project.
"""
from __future__ import annotations

import bisect
import re
from dataclasses import dataclass, field

# =============================================================================
# XXI.2.B: the Elim Points Table (calculator.js `pointsTable`, verbatim).
# Columns: minimum combined field size, then points for the deepest elim
# reached - Triples(64), Doubles(32), Octos(16), Quarters(8), Semis(4),
# Finals(2), Champion(1) - and finally "did not break" (always 0; the DNB
# score instead comes from XXI.3.A, see `prelim_record_points`).
# =============================================================================
ELIM_POINTS_TABLE: tuple[tuple[int, ...], ...] = (
    (0,   0, 0, 0,  0,  0,  0,  0, 0),
    (10,  0, 0, 0,  3,  7,  11, 17, 0),
    (12,  0, 0, 0,  4,  8,  12, 18, 0),
    (14,  0, 0, 0,  5,  9,  13, 19, 0),
    (17,  0, 0, 2,  6,  10, 14, 20, 0),
    (20,  0, 0, 3,  7,  11, 15, 21, 0),
    (23,  0, 0, 4,  8,  12, 16, 22, 0),
    (28,  0, 0, 5,  9,  13, 17, 23, 0),
    (33,  0, 2, 6,  10, 14, 18, 24, 0),
    (39,  0, 3, 7,  11, 15, 19, 25, 0),
    (46,  0, 4, 8,  12, 16, 20, 26, 0),
    (55,  0, 5, 9,  13, 17, 21, 27, 0),
    (65,  2, 6, 10, 14, 18, 22, 28, 0),
    (78,  3, 7, 11, 15, 19, 23, 29, 0),
    (92,  4, 8, 12, 16, 20, 24, 30, 0),
    (110, 5, 9, 13, 17, 21, 25, 31, 0),
    (130, 6, 10, 14, 18, 22, 26, 32, 0),
    (155, 7, 11, 15, 19, 23, 27, 33, 0),
    (184, 8, 12, 16, 20, 24, 28, 34, 0),
    (219, 9, 13, 17, 21, 25, 29, 35, 0),
)

# calculator.js `breakPercentagePenaltyTable` (XXI.2.D).
BREAK_PENALTY_TABLE: tuple[tuple[float, int], ...] = (
    (0.0, 6), (4.8, 5), (6.7, 4), (9.5, 3), (13.5, 2), (19.0, 1), (26.9, 0),
)

# XXI.2.E: the number-of-prelims adjustment, applied to breaking teams only.
# The calculator leaves this as a free-form number the user types in; this is
# what the rule says that number should be.
PRELIM_ADJUSTMENT: dict[int, int] = {3: -6, 4: -3, 5: 0, 6: 1}
PRELIM_ADJUSTMENT_7_PLUS = 3

# XXI.3.A: a non-breaking team's points, by prelim (wins, losses) record.
# Any record not listed (losing, even, or outside the range the article
# names) scores 0 - exactly the calculator's own default for that field.
PRELIM_RECORD_POINTS: dict[tuple[int, int], int] = {
    (2, 1): 4, (3, 0): 8, (3, 1): 7, (4, 0): 11, (3, 2): 4,
    (4, 1): 10, (5, 0): 14, (4, 2): 6, (5, 1): 12, (6, 0): 16,
}

# XXI.4.B: CHSSA member-league record points (first four rounds only).
CHSSA_LEAGUE_RECORD_POINTS: dict[tuple[int, int], int] = {
    (2, 1): 2, (3, 0): 5, (3, 1): 4, (4, 0): 9,
}

# The eleven CHSSA member leagues named in XXI.4.B.
CHSSA_LEAGUE_NAMES: tuple[str, ...] = (
    "CFL", "GGSA", "YFL", "SVFL Kern", "SVFL Redwood", "CVFL",
    "SCDL", "TCFL", "WBFL", "CBSR", "OCSL", "SDIVSL",
)

# calculator.js `elim_reached` <select> values, and the bracket size (number
# of teams) each corresponds to for the XXI.2.C top-third test.
DNB = 8
ELIM_VALUE: dict[str, int] = {
    "triples": 1, "doubles": 2, "octos": 3, "quarters": 4,
    "semis": 5, "finals": 6, "champion": 7, "dnb": 8,
}
ELIM_LABEL: dict[int, str] = {v: k for k, v in ELIM_VALUE.items()}
ELIM_SIZE: dict[int, int] = {1: 64, 2: 32, 3: 16, 4: 8, 5: 4, 6: 2, 7: 1}

# Season-total weights, XXI.7.A / XXI.8.A.
SEASON_WEIGHTS: tuple[float, ...] = (1.0, 0.9, 0.6, 0.3, 0.1)


# =============================================================================
# XXI.2.B/D/E, 3.A: the table lookups the rest of this module is built from.
# =============================================================================

def elim_points_row(combined_field_size: int) -> tuple[int, ...]:
    """XXI.2.B: the Elim Points Table row for a combined open+novice field.

    Ports ``pointsTable.filter(row => row[0] <= size).at(-1)`` from
    calculator.js: the last row whose minimum does not exceed the field.
    """
    if combined_field_size < 0:
        raise ValueError("combined_field_size cannot be negative")
    row = ELIM_POINTS_TABLE[0]
    for candidate in ELIM_POINTS_TABLE:
        if candidate[0] <= combined_field_size:
            row = candidate
        else:
            break
    return row


def break_percentage_penalty(break_percentage: float) -> int:
    """XXI.2.D: the penalty for breaking a lower share of the open field."""
    if break_percentage < 0:
        raise ValueError("break_percentage cannot be negative")
    penalty = BREAK_PENALTY_TABLE[0][1]
    for minimum, value in BREAK_PENALTY_TABLE:
        if minimum <= break_percentage:
            penalty = value
        else:
            break
    return penalty


def prelim_adjustment(num_prelims: int) -> int:
    """XXI.2.E: bonus/penalty from the number of preliminary rounds run."""
    if num_prelims >= 7:
        return PRELIM_ADJUSTMENT_7_PLUS
    return PRELIM_ADJUSTMENT.get(num_prelims, 0)


def prelim_record_points(wins: int, losses: int) -> int:
    """XXI.3.A: a non-breaking team's points from its preliminary record.

    A losing or even record - or any record the article does not list -
    scores 0.
    """
    if wins < 0 or losses < 0:
        raise ValueError("wins/losses cannot be negative")
    return PRELIM_RECORD_POINTS.get((wins, losses), 0)


def walkover_adjustment(got_walked_over: int, walked_over_others: int, closeout: int) -> int:
    """XXI.5.C: same-school walkover/closeout adjustment, already signed.

    calculator.js sums three raw numbers (``got_walked_over`` +2 per
    occurrence, ``walked_over_others`` -2 per occurrence, ``closeout`` -3 per
    occurrence); callers are expected to have applied those signs already,
    exactly as a human filling in the calculator's three boxes would.
    """
    return got_walked_over + walked_over_others + closeout


# =============================================================================
# XXI.2/3/5: one invitational, one team.
# =============================================================================

@dataclass
class CalcResult:
    """Everything ``calc_tournament_points`` shows on the calculator page."""
    points: float
    unadjusted_elim_points: int
    combined_field_size: int
    break_percentage: float
    break_percentage_penalty: int
    top_third: str            # 'N/A' | 'Yes' | 'No'
    zeroed_reason: str | None
    floored: bool


def calc_tournament_points(
    *, open_field_size: int, novice_field_size: int, first_elim_size: int,
    elim_reached: int, number_of_prelims_adjustment: int, prelim_record_value: int,
    lowest_breaking: int, got_walked_over: int = 0, walked_over_others: int = 0,
    closeout: int = 0, five_schools: bool = True,
) -> CalcResult:
    """Literal port of calculator.js `calcTournamentPoints()`.

    Every parameter here is exactly one input box on the NPDL's own
    calculator page: ``number_of_prelims_adjustment`` is the free-form number
    a user would type (see XXI.2.E / `prelim_adjustment` for what it should
    be), and likewise ``prelim_record_value`` is the points a non-breaking
    record earns (XXI.3.A / `prelim_record_points`), not the record itself.
    This function exists so the port can be checked against the calculator's
    own arithmetic one line at a time; `invitational_points` below is the
    rule-level API that fills these boxes in from real facts.
    """
    if open_field_size < 0 or novice_field_size < 0 or first_elim_size < 0:
        raise ValueError("field sizes cannot be negative")
    if elim_reached not in range(1, 9):
        raise ValueError("elim_reached must be 1..8 (see ELIM_VALUE)")

    combined_field_size = open_field_size + novice_field_size
    row = elim_points_row(combined_field_size)
    points: float = row[elim_reached]
    unadjusted_elim_points = points

    break_percentage = (
        (first_elim_size / open_field_size * 100) if open_field_size else 0.0
    )
    penalty = break_percentage_penalty(break_percentage)

    wo = walkover_adjustment(got_walked_over, walked_over_others, closeout)
    points = points - penalty + number_of_prelims_adjustment + wo
    floored = points < lowest_breaking
    points = max(points, lowest_breaking)

    if elim_reached == DNB:
        points = prelim_record_value
        floored = False

    zeroed_reason = None
    top_third = "N/A"
    # XXI.2.C: a losing/even prelim record only keeps its break points if the
    # elim reached was within the top third of the open field. calculator.js
    # tests this off the *typed* prelim_record value being 0, which is the
    # correct proxy: XXI.3.A's table has no zero-point winning record.
    if prelim_record_value == 0 and elim_reached != DNB:
        bracket = ELIM_SIZE[elim_reached]
        reached_size = min(bracket, first_elim_size) if first_elim_size else bracket
        top_third = "Yes" if reached_size < (open_field_size / 3) else "No"
        if top_third == "No":
            points = 0
            zeroed_reason = "XXI.2.C: broke outside the top third with a losing/even record"

    if not five_schools:
        points = 0
        zeroed_reason = "XXI.1.D: fewer than 5 schools"
    if open_field_size < 10:
        points = 0
        zeroed_reason = "XXI.1.D: open field under 10 teams"

    return CalcResult(
        points=points, unadjusted_elim_points=unadjusted_elim_points,
        combined_field_size=combined_field_size, break_percentage=break_percentage,
        break_percentage_penalty=penalty, top_third=top_third,
        zeroed_reason=zeroed_reason, floored=floored,
    )


@dataclass
class Walkovers:
    """XXI.5: same-school walkover/closeout counts for one team at one
    tournament (a team can rack up more than one across a single bracket run).

    XXI.5.C is explicit about which side each adjustment belongs to, and it is
    the opposite way round from what the names suggest at a glance: "being
    walked over: 2-point bonus, walking over another team: 2-point penalty".
    The team that STEPS ASIDE is bonused; the team that ADVANCES without
    debating is penalised. The NPDL's own per-team tab agrees on every one of
    the 45 walkover rows in the 2025 season.
    """
    got_walked_over: int = 0        # times this team stepped aside for a
                                     # same-school opponent (+2 each, 5.C)
    walked_over_others_times: int = 0   # times this team advanced over a
                                         # same-school opponent (-2 each, 5.C)
    closeouts: int = 0              # count of finals closeouts this team was
                                     # part of (-3 each, 5.C/5.D)

    def as_adjustment(self) -> int:
        return walkover_adjustment(
            2 * self.got_walked_over, -2 * self.walked_over_others_times,
            -3 * self.closeouts,
        )


def compute_points_floor(breaking_teams_records: list[tuple[int, int]]) -> int:
    """XXI.3.B.2: the points floor every breaking team's score is raised to.

    "the lowest-seeded breaking team that had a winning record ... would have
    received ... had it not broken." This dataset carries prelim records but
    not always tournament seeds, so the lowest-seeded team is approximated by
    the breaking, winning-record team whose record earns the FEWEST points
    under XXI.3.A - seed and prelim record correlate closely enough at these
    tournaments that the two selections coincide in practice, and taking the
    minimum is the conservative (smaller, i.e. never-too-generous) choice
    when they do not.

    ``breaking_teams_records`` should include only teams that broke to elims;
    non-winning records are dropped here because XXI.3.B only ever refers to
    a breaking team "that had a winning record in prelims".
    """
    scores = [prelim_record_points(w, l) for w, l in breaking_teams_records if w > l]
    return min(scores) if scores else 0


@dataclass
class InvitationalResult:
    points: float
    calc: CalcResult
    rule_notes: dict

    @property
    def base_points(self) -> float:
        """The sheet's `base_points` column: what the team scored before the
        walkover and prelim/break adjustments. That is the elim table entry
        for a team that broke, and its prelim record's value for one that did
        not (the calculator replaces the table entry outright in that case,
        which is why this is not always `unadjusted_elim_points`)."""
        if self.calc.zeroed_reason:
            return 0.0
        return float(self.rule_notes["prelim_record_points_xxi_3_a"]
                     if self.rule_notes["elim_reached"] == DNB
                     else self.calc.unadjusted_elim_points)

    @property
    def adjustment(self) -> float:
        """The sheet's `prelim/break percentage adj` column: XXI.2.E's prelim
        adjustment less XXI.2.D's break-percentage penalty. A team that did
        not break gets neither - the calculator overwrites its points with the
        record value after both have been applied."""
        if self.calc.zeroed_reason or self.rule_notes["elim_reached"] == DNB:
            return 0.0
        return float(self.rule_notes["prelim_adjustment_xxi_2_e"]
                     - self.calc.break_percentage_penalty)

    @property
    def walkover_points(self) -> float:
        """The sheet's `walkover_adjustment` column (XXI.5.C)."""
        if self.calc.zeroed_reason or self.rule_notes["elim_reached"] == DNB:
            return 0.0
        return float(self.rule_notes["walkover_adjustment_xxi_5_c"])


def invitational_points(
    *, open_field_size: int, novice_field_size: int, first_elim_size: int,
    elim_reached: int, num_prelims: int, prelim_wins: int, prelim_losses: int,
    points_floor: int, five_schools: bool = True,
    walkovers: Walkovers | None = None,
) -> InvitationalResult:
    """XXI.2, 2.C, 2.D, 2.E, 2.F, 3, 5: one team's points at one invitational.

    This is the rule-level entry point: it takes the facts a database can
    supply (real field sizes, the actual elim round reached, the actual
    prelim record and round count) and translates them into the calculator's
    input boxes via XXI.2.E (`prelim_adjustment`), XXI.3.A
    (`prelim_record_points`) and XXI.5.C (`Walkovers`) before calling
    `calc_tournament_points`.
    """
    walkovers = walkovers or Walkovers()
    calc = calc_tournament_points(
        open_field_size=open_field_size, novice_field_size=novice_field_size,
        first_elim_size=first_elim_size, elim_reached=elim_reached,
        number_of_prelims_adjustment=prelim_adjustment(num_prelims),
        prelim_record_value=prelim_record_points(prelim_wins, prelim_losses),
        lowest_breaking=points_floor,
        # The calculator's three walkover boxes take POINTS, not counts - it
        # simply sums them (calculator.js line 54) - so XXI.5.C's 2/2/3 are
        # applied here. Passing the bonus as a bare count paid +1 for a
        # walkover the NPDL's tab pays +2 for.
        got_walked_over=2 * walkovers.got_walked_over,
        walked_over_others=-2 * walkovers.walked_over_others_times,
        closeout=-3 * walkovers.closeouts,
        five_schools=five_schools,
    )
    return InvitationalResult(
        points=calc.points, calc=calc,
        rule_notes={
            "prelim_adjustment_xxi_2_e": prelim_adjustment(num_prelims),
            "prelim_record_points_xxi_3_a": prelim_record_points(prelim_wins, prelim_losses),
            "walkover_adjustment_xxi_5_c": walkovers.as_adjustment(),
            "elim_reached": elim_reached,
        },
    )


# =============================================================================
# XXI.4.A: the NPDL Tournament of Champions.
# =============================================================================

def toc_points(
    *, prelim_ballots_won: int, broke: bool, elim_wins: int, champion: bool,
    open_field_size: int, first_elim_size: int,
) -> int:
    """XXI.4.A: 2 per prelim ballot won, +2 for breaking, 4 per elim win, +2
    for the championship, minus the XXI.2.D break-percentage penalty
    (breaking teams only, identical formula to invitationals).

    XXI.2.F ("no team shall lose points from attending") floors the result
    at 0, as it does for invitationals.
    """
    if prelim_ballots_won < 0 or elim_wins < 0:
        raise ValueError("ballot/win counts cannot be negative")
    points = 2 * prelim_ballots_won
    if broke:
        points += 2
    # XXI.4.A: "Break percentage penalties shall be the same as for
    # invitationals (see 2.D)", and XXI.2.D subtracts from every team's
    # tournament score, not only a breaking team's. The 2025 TOC tab charges
    # its -1 to all 66 teams, non-breaking 4-10 records included.
    pct = (first_elim_size / open_field_size * 100) if open_field_size else 0.0
    points -= break_percentage_penalty(pct)
    points += 4 * elim_wins
    if champion:
        points += 2
    return max(points, 0)


# =============================================================================
# XXI.4.B: CHSSA member-league regular-season tournaments.
# =============================================================================

def chssa_league_points(wins: int, losses: int) -> int:
    """XXI.4.B: points from one of a member league's first three tournaments
    of the season, counting only the first four rounds (all of which are
    prelims - a CHSSA league day has no elims)."""
    if wins < 0 or losses < 0:
        raise ValueError("wins/losses cannot be negative")
    return CHSSA_LEAGUE_RECORD_POINTS.get((wins, losses), 0)


def is_chssa_league(name: str) -> bool:
    """Whether a tournament name names one of the eleven CHSSA member leagues
    of XXI.4.B. A name match, not a membership check - see the module
    docstring on why this project cannot verify host affiliation directly."""
    return any(re.search(rf"\b{re.escape(lg)}\b", name or "", re.I)
               for lg in CHSSA_LEAGUE_NAMES)


# =============================================================================
# XXI.4.C: CHSSA state qualifiers and OSAA district tournaments.
# =============================================================================

def qualifier_points(role: str, entries: int) -> tuple[int, bool]:
    """XXI.4.C: qualifier/alternate points, minimum entries required.

    Returns ``(points, counts_toward_toc_qualification)``. The second value
    is always False: XXI.4.C explicitly excludes these points from TOC
    qualification (XXII) regardless of how many are earned; keeping it in the
    return value stops a caller from having to remember that separately.
    """
    role = (role or "").strip().lower()
    if entries < 0:
        raise ValueError("entries cannot be negative")
    if role == "alternate":
        return (4, False) if entries >= 20 else (0, False)
    if role == "qualifier":
        return (8, False) if entries >= 10 else (0, False)
    return (0, False)


_QUALIFIER_NAME_RE = re.compile(
    r"\b(chssa\s+state|state\s+qualif\w*|district\s+qualif\w*|osaa\s+district)\b", re.I,
)
_TOC_NAME_RE = re.compile(r"\bnpdl\b.*\b(toc|tournament\s+of\s+champions)\b", re.I)


def classify_tournament_kind(name: str) -> str:
    """Best-effort routing of a tournament to its XXI.4 category by name.

    Returns 'toc', 'qualifier', 'chssa_league', or 'invitational' (the
    default, which XXI.1's ordinary invitational gate still has to confirm).
    This is pattern matching on the Tabroom title, not a lookup against NPDL
    board minutes, so it is reported as a classification in the materialised
    table (`rule` column) rather than assumed silently correct.

    XXI.4.B's member-league route is deliberately NOT taken by name alone.
    The league's own per-team tab scores every CHSSA member-league tournament
    on the ordinary invitational record table (XXI.3.A): across the 2024 and
    2025 tabs, all 191 rows at a league-named tournament with a W-L record use
    XXI.3.A's values (2-1 = 4, 3-1 = 7, 3-0 = 8) and NONE use XXI.4.B's (2, 4,
    5), at all 24 such tournaments - CFL, GGSA, YFL, CVFL, SCDL, TCFL, WBFL,
    CBSR, OCSL and SDIVSL alike. XXI.4.B says it applies to a league's first
    three tournaments of the season, which is a fact about the league's
    calendar that a Tabroom title does not carry, and guessing it wrong turns
    a 7 into a 4. `chssa_league_points` and `is_chssa_league` stay as the
    rule's implementation for a caller that knows a tournament qualifies.
    """
    name = name or ""
    if _TOC_NAME_RE.search(name):
        return "toc"
    if _QUALIFIER_NAME_RE.search(name):
        return "qualifier"
    return "invitational"


# =============================================================================
# XXI.1: eligibility.
# =============================================================================

def _is_dead_day(date_str: str | None) -> bool:
    if not date_str or len(date_str) < 10:
        return False
    month, day = int(date_str[5:7]), int(date_str[8:10])
    if month in (6, 7, 8):
        return True
    return (month == 12 and day >= 24) or (month == 1 and day <= 2)


def in_offseason(date_str: str | None, end_date: str | None = None) -> bool:
    """XXI.1.H: June, July, August, or December 24 through January 2.

    A tournament that STARTS inside the dead period but ends outside it is
    not held in the offseason: the Harvard Season Opener runs August 30 to
    September 1 and the NPDL scores it (78 teams, on its own 2025 tournament
    tab), while the three genuinely summer tournaments in this database sit
    wholly inside June or July. So the dead period only disqualifies a
    tournament every day of which falls in it.
    """
    if not _is_dead_day(date_str):
        return False
    return _is_dead_day(end_date) if end_date else True


@dataclass
class EligibilityFacts:
    """What XXI.1 needs to know about one tournament (one open division)."""
    division: str
    is_invitational: bool
    # None when the data cannot say how many schools attended: Tabroom lets a
    # tournament anonymise its entry codes ("AF Noonan & Scott", "Ethan Cai &
    # Kellan Chen"), and at 114 open events in this database not one entry
    # carries a school at all. XXI.1.D's 5-school test is then unevaluable,
    # and `invitational_eligible` skips it rather than reading "no schools
    # recorded" as "fewer than five schools attended" - the NPDL scored every
    # one of those tournaments on its own sheet.
    open_schools: int | None
    open_teams: int
    num_prelims: int
    team_size: int
    start_date: str | None
    host_kind: str | None       # 'school' | 'college' | 'league5' | 'udl' | None
    announced_in_time: bool = True
    end_date: str | None = None


def invitational_eligible(f: EligibilityFacts) -> tuple[bool, str]:
    """XXI.1: is this an eligible invitational? Returns (eligible, reason).

    Applies only to tournaments routed to the 'invitational' path by
    `classify_tournament_kind`; the NPDL TOC, CHSSA league days and
    qualifiers are separately eligible under XXI.4 (XXI.1.B) and are not
    subject to the 5-school/10-team/3-prelim gate here, which XXI.1.D states
    only for invitationals.
    """
    if f.division != "open":
        return False, "XXI.1.A: only the open division counts"
    if f.team_size != 2:
        return False, "XXI.1.G: only two-person teams are eligible"
    if in_offseason(f.start_date, f.end_date):
        return False, "XXI.1.H: held in the summer or the winter dead period"
    if not f.is_invitational:
        return False, "XXI.1.B/C: not an invitational and not named in XXI.4"
    if f.open_schools is not None and f.open_schools < 5:
        return False, "XXI.1.D: fewer than 5 schools in the open division"
    if f.open_teams < 10:
        return False, "XXI.1.D: fewer than 10 teams in the open division"
    if f.num_prelims < 3:
        return False, "XXI.1.D: fewer than 3 preliminary rounds"
    if not f.announced_in_time:
        return False, "XXI.1.F: not announced far enough in advance"
    if f.host_kind is None:
        return False, "XXI.1.I: host affiliation could not be determined"
    return True, "eligible"


def eligible_field_count(entries: list[dict]) -> int:
    """XXI.2.A: field size, excluding teams that forfeited 2+ prelims.

    ``entries`` is a list of ``{"prelim_forfeits": int}`` for one division of
    one tournament.
    """
    return sum(1 for e in entries if (e.get("prelim_forfeits") or 0) < 2)


def hidden_elim_kind(has_regular_elims: bool) -> str:
    """XXI.6.A: a tournament's hidden elims count as prelims if it has no
    regular elims, otherwise as regular elims."""
    return "elim" if has_regular_elims else "prelim"


# =============================================================================
# XXI.5.G: same-school detection.
# =============================================================================

def same_school(team_a_schools: tuple[str | None, str | None],
                 team_b_schools: tuple[str | None, str | None]) -> bool:
    """XXI.5.G: two teams count as the same school if any partner on one
    shares a school with any partner on the other - covers hybrid teams."""
    a = {s for s in team_a_schools if s}
    b = {s for s in team_b_schools if s}
    return bool(a & b)


# =============================================================================
# XXI.7: team rankings. XXI.8: individual rankings (same formula, a
# debater's hypothetical results with one partner throughout). XXI.9: school
# rankings (unweighted, hybrids at half value).
# =============================================================================

def season_total(tournament_points: list[float]) -> float:
    """XXI.7.A / XXI.8.A: best five results, weighted 1, 0.9, 0.6, 0.3, 0.1."""
    top5 = sorted(tournament_points, reverse=True)[:5]
    total = sum(p * w for p, w in zip(top5, SEASON_WEIGHTS))
    return round(total, 1)


def rank_by_score(scores: dict) -> dict:
    """XXI.7.B / XXI.8.A: rank = (count of entries strictly ahead) + 1.

    Standard competition ranking: ties share a rank, and the next distinct
    score skips the tied places (1, 1, 3, ...). Used identically for team
    ranks and individual ranks, since XXI.8.A defines an individual's rank as
    "the hypothetical team rank" - the same formula, over a different total.
    """
    values = sorted(scores.values())
    n = len(values)

    def higher_count(v):
        return n - bisect.bisect_right(values, v)

    return {key: higher_count(v) + 1 for key, v in scores.items()}


def school_points(team_contributions: list[tuple[float, float]]) -> float:
    """XXI.9.B/C: sum of ALL (unweighted) per-tournament points across a
    school's teams - every result, not just the best five - with hybrid-team
    results counted at half value for both schools.

    ``team_contributions`` is a list of ``(points, weight)`` pairs, weight
    1.0 for a team entirely from this school and 0.5 for a hybrid team.
    """
    return sum(p * w for p, w in team_contributions)
