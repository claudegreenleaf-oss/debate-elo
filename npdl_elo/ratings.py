"""Rating engines for parliamentary debate.

Design notes
------------

*Individuals, not teams.* Parli partnerships rotate constantly - within a
season, sometimes within a tournament - so a rating attached to a partnership
decays into noise. Each debater carries their own rating and partnership
ratings are a derived view (see team_table).

*Unequal partners.* Two mechanisms were built here and both are now OFF,
because an ablation across rolling windows found neither paid for itself.

For the *expectation*, ``team_strength`` can weight the stronger partner above
the mean (``partner_alpha``), on the theory that a strong debater lifts a weak
one further than the average implies. Fitted, alpha came back to 0.5 - the flat
mean - so the team is simply the average of its two debaters.

For *blame*, ``credit_weights`` can damp the update of a debater carrying a much
weaker partner (``mismatch_damp``), the result being largely decided by the weak
link. That is also off. Per-debater K decay turns out to do the work already:
the novice with four rounds behind them moves on a far larger K than their
partner with eighty, so the learning lands where the uncertainty is without a
separate term for it.

Both parameters remain, because the cs_* sweeps in tools/ are the evidence that
they should stay at zero, and a deleted parameter cannot be re-measured. Both
cost nothing at runtime while they are off.

*Rounds, not ballots.* A 3-judge panel is one debate, not three. The ballot
split is used as a fractional score (3-0 -> 1.0, 2-1 -> 0.667), which keeps the
information that a 2-1 was close without triple-counting the round. Panel size
separately scales the update size, because a 3-0 and a 1-0 produce the same
score of 1.0 but are not equally strong evidence.

*Side advantage and topic imbalance.* Government and opposition do not win
equally often, so the expected score carries a fitted side term. That one is
live.

The per-motion correction on top of it (``motion_shrink``) is OFF. The idea was
that every section of a round argues the same motion, so the round's aggregate
result estimates that motion's lean, shrunk toward the global side rate by how
few rooms back it up, and applied when *crediting* a result rather than when
forecasting it - winning on a broken topic should earn less, but at prediction
time nobody knows yet how a motion will break. It measured as worth nothing, so
it is switched off and its per-round pre-pass no longer runs.

*Seasons.* Debaters graduate and improve over a summer, so ratings are pulled
part-way back to the mean at each season boundary; how far is a tuned
parameter.
"""
from __future__ import annotations

import datetime
import math
import sqlite3
from dataclasses import dataclass, field, replace

_DATE = datetime.date
_DATE_CACHE: dict[str, datetime.date] = {}


def _date(s: str):
    """YYYY-MM-DD to a date.

    Called twice per debater per round against a few hundred distinct strings,
    so both the import and the parse are hoisted out of the hot path. A
    malformed string still raises, before anything is cached, so callers that
    catch the parse failure keep behaving as they did.
    """
    d = _DATE_CACHE.get(s)
    if d is None:
        d = _DATE(int(s[0:4]), int(s[5:7]), int(s[8:10]))
        _DATE_CACHE[s] = d
    return d


BASE_RATING = 1500.0
SCALE = 400.0

# Shared all-ones credit vectors, indexed by team size. With mismatch_damp off -
# which is how it ships - credit_weights returns nothing but ones, so the hot
# loop reaches for one of these instead of calling it and allocating a fresh
# list for every side of every round.
#
# Sized past any real entry rather than to the formats' nominal team sizes.
# Tabroom links a debater to an entry through their speaker-point rows, so a
# partnership that substituted a member mid-tournament arrives as a
# three- or four-person entry. Parli tops out at three, which is why a table of
# four was enough until policy - which has six four-person entries - was rated.
# The lookup below still falls back rather than raising, because the ceiling is
# a property of someone else's data and can move again.
_ONES: tuple[tuple[float, ...], ...] = tuple(
    tuple(1.0 for _ in range(n)) for n in range(9)
)


def _ones(n: int) -> tuple[float, ...]:
    return _ONES[n] if n < len(_ONES) else (1.0,) * n


@dataclass(frozen=True)
class EloParams:
    k_init: float = 40.0        # K for a brand-new debater
    k_final: float = 16.0       # K once established
    k_tau: float = 20.0         # rounds over which K decays from init to final
    # K also shrinks as a rating gets high, the way USCF and FIDE drop K in
    # bands. The round-count decay above cannot tell a genuinely strong debater
    # from one riding a short streak - both are early in their career - while a
    # rating-linked damp acts only at the top of the scale, which is where the
    # leaderboard is decided and where a spike does visible harm. It leaves the
    # mid-pool, most of the matches and most of the predictive signal, alone.
    # Disabled at k_rating_tau = 0.
    k_rating_r0: float = 1900.0   # rating at which the damping starts
    k_rating_tau: float = 0.0     # rating points over which K halves past r0
    side_adv: float = 0.0       # rating-point advantage of government
    panel_exp: float = 0.0      # K scales with n_ballots ** panel_exp
    season_carry: float = 0.80  # fraction of rating-above-mean kept across seasons
    elim_weight: float = 1.0    # K multiplier for elimination rounds
    partner_alpha: float = 0.5  # Weight on the STRONGER partner. 0.5 is a flat
                                # mean; the parli fit in data/elo_params.json
                                # ships 0.8, so the stronger partner carries
                                # most of the team rating there. Swept by
                                # cs_partner.py, cs_bandfit.py and cs_tune.py;
                                # free at runtime while it sits at 0.5.
    mismatch_damp: float = 0.0  # Damps the update for a debater carrying a much
                                # weaker partner. Default off; the parli fit
                                # ships 2.0. Swept by cs_ablate.py,
                                # cs_partner.py, cs_bandfit.py and cs_tune.py.
                                # At 0 the hot loop skips credit_weights
                                # entirely rather than multiplying by ones.
    motion_shrink: float = 0.0  # Pseudo-rounds of shrinkage for the per-motion
                                # side bias. Default off, which also skips the
                                # per-round pre-pass over every match; the
                                # parli fit ships 25.
                                # Swept by cs_ablate.py, cs_bandfit.py and
                                # cs_tune.py.
    elim_depth_exp: float = 0.0  # SHIPPED AT 0.0 (off); elim_weight alone sets
                                # what an elimination round is worth. Swept by
                                # cs_ablate.py and cs_top.py.
                                # How much more a LATE elimination round counts
                                # than an early one, as (2 / rooms) ** this, so
                                # semis is the reference, a final counts more
                                # and a partial double-octo less. elim_weight
                                # sets the level for elims as a whole; this
                                # sets the gradient through the bracket.
    field_exp: float = 0.0      # K scales with (field size / 32) ** field_exp.
                                # The NSD/DebateDrills rankings weight rounds by
                                # tournament prestige; this is the testable
                                # version of that idea - 0 leaves it off.
    time_k: float = 0.0         # SHIPPED AT 0.0 (off), so rust_mult never runs.
                                # season_carry already handles the same idea at
                                # a coarser grain. Swept by cs_ablate.py,
                                # cs_bandfit.py and cs_tune.py.
                                # K grows with the gap since a debater's last round:
                                # multiplier (1 + days/30) ** time_k, capped by
                                # time_cap. 0 disables it. season_carry is a
                                # discrete stand-in for the same idea - a debater
                                # who missed one weekend and one who missed eight
                                # months are otherwise treated identically, then
                                # both adjusted at an arbitrary calendar date.
    home_league_adj: float = 0.0  # Rating points added for competing in the league
                                # a debater actually competes in, scaled by
                                # their share of prior rounds there minus a half.
                                # A regional specialist gets a boost at home and
                                # a penalty away; a generalist gets nothing.
                                # Frozen-rating residuals say NYPDL regulars beat
                                # their rating by 3 points of win probability MORE
                                # inside NYPDL than outside (t = 3.88, n = 373).
    time_cap: float = 3.0       # ceiling on that multiplier, so a debater
                                # returning after two years is uncertain, not
                                # unbounded
    prior_kappa: float = 0.0    # Default off; the parli fit in
                                # data/elo_params.json ships 20, so a debut is
                                # rated as their programme for its first rounds.
                                # tools/cs_calib.py and tools/cs_bandfit.py
                                # sweep it.
                                # Hierarchical shrinkage toward a debater's
                                # school mean, in pseudo-rounds. A debater with
                                # n rounds is predicted at
                                #   (n*own + kappa*school) / (n + kappa)
                                # so a newcomer is rated as their programme and
                                # an established debater purely on their record.
                                # 0 disables the pooling entirely.
    judge_parli_weight: float = 1.0  # INERT AS SHIPPED, and the one parameter
                                # here whose file value misleads: elo_params.json
                                # sets it to 3.0, but it is read only inside
                                # `if judge_exp_weight:`, which is 0.0. It has
                                # therefore never affected a published number.
                                # KEPT rather than deleted because cs_tune.py
                                # sweeps it and refine.py sweeps it jointly with
                                # its gate - the pair is what gets measured, and
                                # this one alone means nothing. Do not read the
                                # 3.0 as a live weighting; it is a parked value
                                # waiting on judge_exp_weight.
                                # How much a judge's *parli* rounds count
                                # toward their experience relative to their
                                # rounds in other formats. 1.0 treats a policy
                                # round as worth the same as a parli round;
                                # above 1.0 says format-specific experience is
                                # what actually makes a judge reliable here.
    judge_exp_weight: float = 0.0  # OFF in the shipped fit (0.0), kept because
                                # tools/cs_tune.py sweeps it. NOTE: this also
                                # gates judge_parli_weight, which the shipped
                                # params file sets to 3.0 - that 3.0 currently
                                # does nothing, and will keep doing nothing
                                # until this is non-zero.
                                # K scales with the panel's experience, as
                                # (panel rounds judged / median) ** this. A
                                # first-time parent judge is a noisier read on
                                # who was actually better than a judge with
                                # three hundred rounds behind them. 0 = off.
    margin_ramp: float = 0.0    # Rounds over which the speaker-point margin
                                # fades in. Measured per experience band, the
                                # margin is worth nothing for a debater's first
                                # rounds and most for someone around 10-24 in:
                                # early on their speaker points say more about
                                # the judge's scale than about them. 0 applies
                                # the margin from the very first round.
    # --- speaks as an independent estimator ---------------------------------
    # margin_weight below uses the TEAM's points difference to nudge the update
    # target. These four instead build a second estimate of each DEBATER from
    # their own scores, standardised within the (event, judge) cell that
    # produced them, and fuse it into the rating they are carried at. A thin
    # win record is six bits; six rounds of speaker points is far more, which
    # is why the weight is largest exactly where Elo knows least.
    speak_gamma: float = 0.0    # rating points per standard deviation of speaks
    speak_a: float = 0.0        # ceiling on the fusion weight. 0 disables it.
    speak_ke: float = 12.0      # win-record rounds at which speaks holds half
                                # the weight it holds for a debutant
    speak_ks: float = 1.0       # scored rounds needed before speaks is trusted
    monotone_result: bool = False  # Never let a debater lose rating in a round
                                # their side won, or gain in one they lost.
                                # margin_weight blends the speaker-point margin
                                # into the update target, so a team that takes
                                # the ballot while being outspoken can end up
                                # with a target below its own expectation;
                                # partner_split can do the same to whichever
                                # partner scored lower. Both are defensible as
                                # estimation and indefensible as something to
                                # show a competitor, who reads "I won and lost
                                # rating" as the system being broken.
    # --- experience ramps ---------------------------------------------------
    # Swept band by band, these two are the only CONSTANTS whose best value
    # moves cleanly and monotonically with experience (partner_split 0.25 for a
    # thin record down to 0.07 for a veteran; season_carry 1.35 down to 1.00).
    # Everything else that looked band-dependent was either already a function
    # of n - k_init, k_tau, speak_ke - or non-monotone enough to be noise.
    # Ramps rather than steps, because a step function makes a debater's
    # behaviour jump at a threshold, which cost real accuracy when
    # speak_max_games did it.
    partner_split_end: float = -1.0  # value approached at high experience;
                                # negative means "no ramp, hold partner_split"
    partner_split_tau: float = 12.0  # rounds at which it is halfway there
    season_carry_end: float = -1.0   # likewise for season_carry. Novices
                                # improve over a summer far more than veterans,
                                # and one regression is currently applied to
                                # everybody.
    season_carry_tau: float = 12.0
    # Scales each partner's OWN share of the result by their own speaker score,
    # independently of the other's. Unlike partner_split it is not zero-sum:
    # neither partner has to lose for the other to gain.
    #
    # d_i = k * w * max(0, 1 + speak_credit * z_i) * cw_i * delta
    #
    # READ THE FORMULA, NOT A STORY ABOUT CREDIT. `delta` is signed by SURPRISE,
    # not by side, so the multiplier scales the MAGNITUDE of whatever move the
    # result implies, in whichever direction it points. A debater who speaks
    # well and loses is therefore moved DOWN harder, not spared. This is a
    # confidence weight on the round ("this result is more informative about
    # this debater"), not a reward. An earlier version of this comment claimed
    # the directional reading - that a pair winning while out-spoken gains less
    # - and that is a DIFFERENT term which is not implemented here and has not
    # been measured. The grid in tools/speak_credit_sweep.py runs negative as
    # well as positive so the data, not the story, picks the sign.
    #
    # Three things the old comment got wrong, all measured on the live DB
    # (see reports/speak_credit.json):
    #  - "the multiplier averages to 1 across the field" is FALSE where it
    #    matters. z is centred over scored ballots, not over the moves it
    #    multiplies: mean clamped own-z is +0.418 on the side that WON and
    #    -0.407 on the side that LOST. Gains are inflated and losses damped by
    #    nearly the same fraction, so the pool gains rating every round. Log
    #    loss cannot see this - every metric reads rating DIFFERENCES - but
    #    title cutoffs (data/titles.json) are absolute, which is why the sweep
    #    reports career peak and holder counts next to the losses.
    #  - the clamp inside _own_z bounds z, not the multiplier. 1 + c*z goes
    #    negative for |c| > 0.5, which would invert the update. The call sites
    #    floor the multiplier at 0 so a freak score can at worst discard the
    #    round for that debater; it can never pay them for losing.
    #  - z is standardised within (event, judge), NOT within the round, so
    #    about a third of its variance (per-round mean sd 0.58 against total sd
    #    0.99) is a round-level "this judge scored this room high" effect shared
    #    by all four debaters. That part is an undeclared round-quality weight
    #    sitting on top of panel_exp/field_exp, not per-debater credit.
    #
    # 82.4% of debater-rounds carry a z; the rest get multiplier 1.0, i.e. they
    # degrade to current behaviour. Coverage is structural, not random: 93% in
    # 2015-2017 falling to 74.9% in 2023, so the term's effective dose differs
    # between the era it is fitted on and the history it is applied to.
    #
    # MEASURED, ON BOTH ENGINES, AND IT STAYS OFF (0.0). Tuned on validation,
    # reported once on the untouched test era; epsilon 0.62362 stated in advance
    # by tools/baseline.py on the same split (val 2023-10-07 / test 2025-02-15).
    #   simple  (reports/speak_credit.json)          val opt 0.40
    #   predict (reports/speak_credit_predict.json)  val opt 0.30
    # Both show a large, clean Elo-surface gain (-0.0046 z -5.3 simple,
    # -0.0040 z -4.0 predict) that almost entirely fails to reach the surface
    # that actually ships: on the hybrid it is -0.00049 (z -2.3) and -0.00046
    # (z -1.9), the latter missing the pre-stated z <= -2 bar outright. The
    # gradient booster already reads speaker points as features, so the rating
    # channel is re-deriving something the predict stack has.
    #
    # What it is really doing is inflating the SCALE, exactly as the corrected
    # note above predicts from the +0.418/-0.407 winner/loser z asymmetry:
    #   simple  c=0.40  mean career peak +57.6, p99 +101, GM holders 166 -> 804
    #   predict c=0.30  mean career peak +43.1, p99 +132, GM holders 201 -> 683
    # Title cutoffs in data/titles.json are ABSOLUTE, so tripling to quintupling
    # the GM population is not a rescaling artefact to be normalised away - it is
    # the term handing out titles. Widening the rating spread is also why log
    # loss improves: the Elo surface was underconfident, and a temperature
    # increase buys nats there while making the forecast more extreme. On the
    # predict engine that overshoots - worst calibration bucket 1.17x -> 1.22x
    # (ECE 0.0116 -> 0.0135), breaching the 1.20x ceiling, which is a hard
    # constraint and fails the variant on its own regardless of log loss.
    #
    # So: not a per-debater credit signal, a rating-scale temperature knob that
    # log loss rewards and every absolute quantity punishes. Keep it at 0.0.
    #
    # That last sentence is not an inference from the scale table, it is
    # measured directly. tools/speak_credit_controls.py runs the simple engine
    # four times on four speaks maps of IDENTICAL coverage, each removing one
    # component of z (reports/speak_credit_controls.json, validation era, the
    # test era having already been spent). At the winning c=0.40:
    #   real          -0.00461   z as load_speaks returns it
    #   outcome       -0.00602   z replaced by the mean z for that side's
    #                            RESULT: no per-debater information at all
    #   outcome_all   -0.00685   the same, on every debater-round rather than
    #                            the 82.4% that carry a score
    #   centred       -0.00563   round-mean z removed (judge generosity gone)
    #   side_centred  +0.00016   z centred within the debater's OWN side: the
    #                            purely per-debater part, and it is worth
    #                            nothing (+/- 0.00030, and -0.00001 at c=0.20)
    # A map containing no speaker information beats the real one. The part that
    # is actually about who spoke well is zero at both doses tested. Whatever
    # this term earns, it does not earn by reading speaker points - it earns it
    # by stepping further for winners than for losers, and that is available
    # without the speaker_points table, under its own name, with its own
    # argument. For comparison the same script moves the existing K instead of
    # adding a sixth number: K x1.40 is -0.00162 for +40 points of mean peak.
    # Do NOT add this to evaluate.SEARCH_SPACE - cmd_tune writes its winner
    # straight over data/elo_params.json, so a term under evaluation would be
    # able to ship as a side effect of being evaluated.
    speak_credit: float = 0.0
    partner_split: float = 0.0  # Zero-sum movement between partners driven by
                                # their own speaker scores - see speak_split().
                                # OFF in the shipped fit (0.0), kept because
                                # tools/cs_partner.py, cs_reach.py, cs_sched.py,
                                # cs_tune.py and cs_bandfit.py all sweep it, and
                                # because the reason it is off is a finding
                                # worth keeping runnable rather than a comment.
                                # It should stay off. Parli has a first
                                # and a second speaker; the first speech is
                                # largely scripted and easy to score well in,
                                # the second is on-the-fly response and is not.
                                # Partnerships almost never swap those roles,
                                # and Tabroom records speech position nowhere -
                                # confirmed here: the order speaker points
                                # arrive in is not position (slot consistency
                                # within a partnership is 0.728, where fixed
                                # roles would give ~0.95). So the speaks
                                # difference BETWEEN two partners is mostly a
                                # role artefact, and this term would charge it
                                # to skill. It scored +0.25pp because a stable
                                # role is genuinely predictive - which is the
                                # trap, not a defence. Speaker points remain
                                # sound for comparing a debater against the
                                # field, where roles are mixed; that is what
                                # speak_a does and it stays on.
    speak_in_update: bool = False  # Whether the fused rating also drives the
                                # UPDATE, or only the forecast. Measured: only
                                # the forecast. Feeding it into the update too
                                # double-counts, because the update charges the
                                # surprise against an expectation that has
                                # already been told what the speaks implied, so
                                # the win record itself learns less. In-engine
                                # scored 0.6233 against 0.6208 for the forecast
                                # alone, so this stays off.
    speak_max_games: int = 0    # if >0, fuse ONLY for debaters below this many
                                # rounds - a hard cutoff on top of speak_ke's
                                # smooth decay, fitted like any other parameter.
                                # It doubles as the instrument for isolating
                                # spillover: set to 20, no veteran's own rating
                                # is ever fused, so any gain left in the 40+
                                # band can only have come from their opponents
                                # being estimated better.
    margin_weight: float = 0.0  # Blend the ballot result with the speaker-point
                                # margin. TrueSkill 2 gains much of its edge from
                                # in-game performance stats; speaker points are
                                # the debate analogue, carrying information the
                                # win/loss bit throws away. 0 uses ballots only.
    margin_joint: bool = False  # Use Kovalchik's joint-additive MOV form
                                # instead of the linear blend. OFF by default;
                                # see the comment at its use site and
                                # docs/prior-art.md.
    variance_stabilised: bool = False   # Aldous's alternative update shape.
                                # OFF by default: an open question from the
                                # literature, not a shipped mechanism, and it
                                # must earn its place on out-of-sample log
                                # loss like everything else here. See
                                # `variance_stabilising_gain`, docs/prior-art.md
    peak_window: int = 1        # Rounds averaged before a rating is allowed to
                                # set a career or season PEAK. 1 is the original
                                # behaviour: the peak is the running maximum of
                                # the instantaneous rating.
                                #
                                # That behaviour is biased upward and the bias is
                                # large. A running maximum never comes back down,
                                # so every draw of noise that happens to land high
                                # is kept forever - the peak is a maximum over a
                                # few hundred noisy estimates of a quantity that
                                # mostly rises monotonically. Measured against the
                                # batch model, whose smoothed trajectories give an
                                # overshoot (peak minus final) of 0-1 points at
                                # every experience level, the online peak
                                # overshoots by 72-87 points - and it does so
                                # FLATLY across round counts, which is the
                                # signature of selection on noise rather than of
                                # anyone actually peaking and declining.
                                # Consequence: peak_elo sat about 80 points above
                                # what it claimed to measure, for everybody.
                                #
                                # Averaging the last `peak_window` rounds before
                                # taking the maximum cuts the noise by roughly
                                # sqrt(window) while keeping within-season
                                # resolution, which a season-boundary snapshot
                                # would lose. The shipped value is calibrated by
                                # tools/peak_window.py to match the batch model's
                                # overshoot rather than picked.


@dataclass
class Pred:
    """One out-of-sample prediction: the model had not seen this match yet."""
    expected: float     # P(government wins), model's belief before the round
    actual: float       # observed government ballot share
    match: "Match"
    min_games: int      # rounds of prior experience of the *least* seen debater


@dataclass
class RoundRecord:
    """What one round did to one debater, as the engine actually did it.

    The point of this type is that there is exactly one copy of the rating
    arithmetic. A profile page that re-derives per-round deltas from a second
    implementation drifts from the rating printed beside it the moment the two
    fall out of step, which is precisely what happened here.

    The numbers reconcile, in this order:

        rating_before + carry -> the rating this round started from
        + delta               -> rating_after

    ``carry`` is the between-season regression applied on arrival, and is zero
    for every round except a debater's first in a new season. It is part of the
    record because otherwise a career's deltas do not sum to its final rating
    and the history looks broken to anyone who adds it up.

    ``shown_before`` / ``shown_after`` are the *display* ratings - the fused
    figure the leaderboard publishes - so a page can show a trajectory that
    matches the number at the top of it.
    """
    match_id: int
    person_id: int
    side: str            # "G" or "O"
    carry: float         # season regression applied just before this round
    rating_before: float  # raw rating after that carry, before the result
    delta: float          # what the result itself moved it by
    shown_before: float   # display rating before the round
    shown_after: float    # display rating after it
    opp_mean: float       # mean opponent rating carried INTO the round

    @property
    def rating_after(self) -> float:
        return self.rating_before + self.delta


@dataclass
class Match:
    """A contested debate, flattened for fast repeated passes."""
    match_id: int
    tourn_id: int
    event_id: int
    round_id: int
    season: int
    date: str
    division: str
    is_elim: int
    n_ballots: int
    field_size: int
    margin_z: float | None
    judge_exp: float          # prior rounds judged, all formats
    judge_exp_format: float   # of which were in the format being rated
    gov_score: float
    gov: tuple[int, ...]
    opp: tuple[int, ...]
    sort_key: str
    elim_sections: int = 0    # rooms in this round: 1 = final, 2 = semis,
                              # 4 = quarters. How deep an elim is, without
                              # relying on a label - Tabroom's round names are
                              # just ordinals.


def load_matches(conn: sqlite3.Connection, divisions: tuple[str, ...] | None = None,
                 ms_filter: str | None = None) -> list[Match]:
    """Every contested match, chronological, with both team rosters attached.

    ``ms_filter`` (roadmap 1.27): a match is "middle-school" if its
    tournament's own `level` column is 'ms', or its event's `division` is
    'middle' (the second case is a middle-school event embedded in an
    otherwise high-school 'mixed' tournament - the tournament as a whole is
    not middle-school, that one event's rounds are). ``None`` (the default,
    every existing caller) applies no filter at all, so this is a strictly
    additive change. ``"exclude"`` drops middle-school matches - what the
    main rated pool uses. ``"only"`` keeps NOTHING ELSE - what the separate
    middle-school rating pass uses. Requires `tournaments.level`
    (`publish.classify_tournament_levels`) to already be populated; a
    database that predates it reads NULL there, which this treats as 'hs'.
    """
    roster: dict[int, list[int]] = {}
    for row in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        roster.setdefault(row["entry_id"], []).append(row["person_id"])

    # Field size and rooms-per-round used to be correlated subqueries on the
    # main SELECT. Neither entries.event_id nor matches.round_id is indexed, so
    # each one re-scanned its whole table once per match - about 3.9 billion row
    # visits, and 130 of the 131 seconds this function took. Two grouped scans
    # give the same numbers in one pass each. NULL keys are excluded because
    # `en.event_id = m.event_id` was never true for them either, so a match with
    # no event still has to come out at zero rather than picking up the NULL
    # group's count.
    field_size = {r["event_id"]: r["n"] for r in conn.execute(
        "SELECT event_id, COUNT(*) AS n FROM entries"
        " WHERE event_id IS NOT NULL GROUP BY event_id")}
    sections = {r["round_id"]: r["n"] for r in conn.execute(
        "SELECT round_id, COUNT(*) AS n FROM matches"
        " WHERE round_id IS NOT NULL GROUP BY round_id")}

    # `t.level` is only added to the query when needed: it does not exist on
    # a database that predates publish.classify_tournament_levels (every
    # small synthetic database a test builds by hand, notably), and adding it
    # unconditionally would turn `load_matches(conn)` - the overwhelming
    # majority of call sites, all of them passing no ms_filter - into a hard
    # failure on any of those.
    level_select = ", COALESCE(t.level, 'hs') AS t_level" if ms_filter else ""
    sql = f"""
        SELECT m.match_id, m.tourn_id, m.event_id, m.round_id, m.n_ballots,
               m.gov_score, m.gov_entry, m.opp_entry, m.sort_key,
               t.season, t.start AS date, e.division, r.is_elim,
               m.gov_points, m.opp_points{level_select}
        FROM matches m
        JOIN tournaments t USING (tourn_id)
        JOIN events e USING (event_id)
        JOIN rounds r USING (round_id)
        ORDER BY m.sort_key, m.match_id
    """
    # Speaker-point margins are only comparable within an event, so they are
    # standardised per event before being used as a signal.
    spread: dict[int, list[float]] = {}
    for row in conn.execute(
        "SELECT event_id, gov_points, opp_points FROM matches"
        " WHERE gov_points IS NOT NULL AND opp_points IS NOT NULL"
    ):
        spread.setdefault(row["event_id"], []).append(
            row["gov_points"] - row["opp_points"])
    scale: dict[int, float] = {}
    for eid, diffs in spread.items():
        if len(diffs) < 8:
            continue
        mean = sum(diffs) / len(diffs)
        var = sum((x - mean) ** 2 for x in diffs) / len(diffs)
        if var > 0:
            scale[eid] = var ** 0.5

    # Judge experience *before* each round. Walking the ballots in the same
    # chronological order as the matches keeps this leak-free: a round only ever
    # sees how much its judges had done beforehand.
    panel: dict[int, list[int]] = {}
    for row in conn.execute(
        "SELECT b.match_id, b.judge_id FROM ballots b WHERE b.judge_id IS NOT NULL"
    ):
        panel.setdefault(row["match_id"], []).append(row["judge_id"])

    out: list[Match] = []
    for row in conn.execute(sql):
        if divisions and row["division"] not in divisions:
            continue
        if ms_filter:
            is_ms = row["t_level"] == "ms" or row["division"] == "middle"
            if ms_filter == "exclude" and is_ms:
                continue
            if ms_filter == "only" and not is_ms:
                continue
        gov = tuple(sorted(roster.get(row["gov_entry"], ())))
        opp = tuple(sorted(roster.get(row["opp_entry"], ())))
        # An entry with no identified debaters (bye-only entries) cannot be rated.
        if not gov or not opp:
            continue
        if set(gov) & set(opp):
            continue  # data glitch: same person on both sides
        out.append(
            Match(
                match_id=row["match_id"], tourn_id=row["tourn_id"],
                event_id=row["event_id"], round_id=row["round_id"],
                season=row["season"] or 0,
                date=row["date"] or "", division=row["division"] or "open",
                is_elim=row["is_elim"] or 0, n_ballots=row["n_ballots"],
                field_size=field_size.get(row["event_id"], 0),
                margin_z=_margin_z(row, scale), judge_exp=0.0, judge_exp_format=0.0,
                gov_score=row["gov_score"], gov=gov, opp=opp,
                sort_key=row["sort_key"],
                elim_sections=sections.get(row["round_id"], 0),
            )
        )
    # A judge's experience is their whole Tabroom workload up to that date -
    # every event at every tournament in the cache, not only their rounds in
    # the format being rated - so a judge with three hundred policy rounds is
    # not mistaken for a first-timer in LD. Only strictly earlier tournaments
    # count, so nothing leaks.
    activity: dict[str, list[tuple[int, int]]] = {}
    try:
        for row in conn.execute(
            "SELECT judge_id, date, ballots, in_format FROM judge_activity"
            " ORDER BY date"
        ):
            activity.setdefault(row["date"] or "", []).append(
                (row["judge_id"], row["ballots"], row["in_format"]))
    except sqlite3.OperationalError:
        activity = {}

    cum: dict[int, int] = {}
    cum_in_fmt: dict[int, int] = {}
    dates = sorted(activity)
    # Matches come out in date order and `dates` is sorted, so one advancing
    # index does what a rescan of every date per match did before. The watermark
    # preserves the original behaviour exactly where sort_key puts a match out
    # of strict date order: a date is folded in once, when the first match at or
    # after it is reached, and is never unfolded.
    i = 0
    watermark = ""
    for m in out:
        today = m.date[:10]
        if today > watermark:
            watermark = today
            while i < len(dates) and dates[i] < watermark:
                for jid, n, npar in activity[dates[i]]:
                    cum[jid] = cum.get(jid, 0) + n
                    cum_in_fmt[jid] = cum_in_fmt.get(jid, 0) + (npar or 0)
                i += 1
        judges = set(panel.get(m.match_id, ()))
        if judges:
            k = len(judges)
            m.judge_exp = sum(cum.get(j, 0) for j in judges) / k
            m.judge_exp_format = sum(cum_in_fmt.get(j, 0) for j in judges) / k
    return out


def _margin_z(row, scale: dict[int, float]) -> float | None:
    gp, op = row["gov_points"], row["opp_points"]
    sd = scale.get(row["event_id"])
    if gp is None or op is None or not sd:
        return None
    return (gp - op) / sd


def load_schools(conn: sqlite3.Connection) -> dict[int, str]:
    """person -> school, for the hierarchical prior."""
    return {r["person_id"]: r["school"]
            for r in conn.execute(
                "SELECT person_id, school FROM debaters WHERE school IS NOT NULL")}


# 10**309 overflows a float64, so the exponent has to saturate rather than raise.
# The bound is far outside anything meaningful - a gap of 300 * SCALE is ~52,000
# rating points, where the answer is 0 or 1 to every bit a float can hold - so
# this changes no result that was previously computable.
#
# It matters because it is reached. A hyperparameter search visits configurations
# that diverge, and an OverflowError there kills the whole run instead of scoring
# that configuration badly and moving on: one bad draw out of thousands took down
# a search that had already done the work. The GPU engine has always bounded its
# update for exactly this reason ("a divergent configuration stays merely bad
# instead of turning the whole sweep into NaN"); the CPU engine never did.
_EXP_LIMIT = 300.0


def expected(rating_gov: float, rating_opp: float, side_adv: float) -> float:
    d = (rating_opp - rating_gov - side_adv) / SCALE
    if d >= _EXP_LIMIT:
        return 0.0
    if d <= -_EXP_LIMIT:
        return 1.0
    return 1.0 / (1.0 + 10.0 ** d)


def variance_stabilising_gain(rating_gov: float, rating_opp: float,
                             side_adv: float) -> float:
    """Aldous's alternative update shape, as a multiplier on the usual delta.

    Conventional Elo updates by ``K * (actual - expected)``. Aldous (*Elo Ratings
    and the Sports Model*, S2.1) shows that is only one solution of the balance
    relation between the update function and the win-probability function,

        Upsilon(u) / Upsilon(-u) = W(-u) / W(u)

    and that the extra freedom admits a second condition - that the VARIANCE of
    the rating change be constant rather than the expectation alone - giving

        Upsilon(u) = delta * sqrt( W(-u) / W(u) )

    He flags testing this against real ratings as an open question, noting the
    resulting function fails his regularity condition (4) for the logistic
    though not for the Cauchy. The practical difference is where a rating moves
    most: the conventional rule moves hardest on a surprise, this one keeps the
    variance of the move constant, so lopsided matchups contribute steadier
    evidence instead of occasional huge corrections.

    Returned as a MULTIPLIER on the existing delta so every other mechanism -
    K decay, panel weight, elim weight, partner credit - is untouched and the
    comparison isolates the update shape. Normalised to 1.0 at an even matchup,
    so an evenly-matched round moves exactly as far as it does today.
    """
    p = expected(rating_gov, rating_opp, side_adv)
    p = min(max(p, 1e-9), 1 - 1e-9)
    # sqrt(W(-u)/W(u)) with W the logistic, normalised so p=0.5 gives 1.0.
    return math.sqrt((1.0 - p) / p) if p >= 0.5 else math.sqrt(p / (1.0 - p))


def team_strength(ratings: list[float], alpha: float) -> float:
    """Blend a partnership's ratings into one team strength.

    ``alpha`` is the weight on the *stronger* partner. At 0.5 this is the flat
    mean. Above 0.5 it models carrying: a strong debater lifts a weak partner
    further than the average implies, so the team is expected to beat what the
    mean would predict.

    This governs the *expectation* only. How the resulting surprise is charged
    to each partner is a separate question - see ``credit_weights``.
    """
    n = len(ratings)
    # Pairs are the overwhelmingly common case and this is called twice per
    # round, so it is unpacked directly rather than through max()/min().
    if n == 2:
        a, b = ratings
        if a >= b:
            return alpha * a + (1.0 - alpha) * b
        return alpha * b + (1.0 - alpha) * a
    if n == 1:
        return ratings[0]
    return sum(ratings) / n


def credit_weights(ratings: list[float], damp: float) -> list[float]:
    """How much of a result should be charged to each partner.

    A round played with a much weaker partner is weak evidence about the
    stronger debater: the outcome is largely decided by the weak link, not by
    them. So the stronger partner's update is damped in proportion to the
    rating gap, and a varsity debater who draws a random novice is neither
    hammered for the losses nor rewarded much for the wins. Damping both
    directions matters - protecting them only on losses would inflate ratings.

    The weaker partner is left on a full update, which combined with their
    larger K (few rounds played) is where most of the learning goes.
    """
    if len(ratings) != 2 or damp <= 0:
        return [1.0] * len(ratings)
    return [
        1.0 / (1.0 + damp * max(0.0, r - other) / SCALE)
        for r, other in ((ratings[0], ratings[1]), (ratings[1], ratings[0]))
    ]


def _own_z(speaks, match_id: int, pid: int) -> float:
    """A debater's own speaker score in one round, as a z, or 0 if unrecorded.

    Unlike speak_split this reads ONE debater rather than comparing the pair, so
    it can raise or lower that debater's share of the result without touching
    their partner's.
    """
    if speaks is None:
        return 0.0
    v = speaks.get((match_id, pid))
    if v is None:
        return 0.0
    # (z, weight) only when load_speaks was given judge_mult != 1.0; no shipped
    # caller does, so this is dead defensiveness today. If one ever does, note
    # that the weight is DELIBERATELY dropped here: speak_credit scales a move
    # by how well the debater spoke, not by how much the judge is trusted.
    z = v[0] if isinstance(v, tuple) else v
    # Bounds z, which is NOT the same as bounding the multiplier: 1 + c*z is
    # still negative for |c| > 0.5, so non-inversion is enforced at the call
    # site by flooring the multiplier at zero, not here.
    return 2.0 if z > 2.0 else (-2.0 if z < -2.0 else z)


def speak_split(pids, speaks, match_id: int, beta: float) -> list[float]:
    """Zero-sum rating movement between partners, from their own scores.

    Who deserves the credit inside a partnership is not identified by the team
    result: if the pair keeps winning exactly as expected, the surprise is zero
    and neither rating moves, so whatever split the ratings started with is the
    split they keep. A debater who got ahead early and then partnered with
    someone weaker can stay ahead of them indefinitely on no further evidence.

    Speaker points identify it, because they are awarded per debater. This term
    moves the partner who out-scored the other toward them and the other away,
    by an equal and opposite amount, so the pair's combined rating is untouched
    and only the split changes.

    Distinct from ``margin_weight``, which compares the TEAM's points with the
    opponents' to decide how much the result was worth.
    """
    if not beta or speaks is None or len(pids) != 2:
        return [0.0] * len(pids)
    zs = []
    for p in pids:
        v = speaks.get((match_id, p))
        if v is None:
            return [0.0] * len(pids)
        zs.append(v[0] if isinstance(v, tuple) else v)
    mid = (zs[0] + zs[1]) / 2.0
    return [beta * (z - mid) for z in zs]


def _motion_offset(
    loo_gov_rate: float, n: float, prior_rate: float, shrink: float
) -> float:
    """Rating-point side bias implied by how a specific motion actually broke.

    Every section in a round debates the same motion, so the round's aggregate
    government win rate estimates that motion's lean. It is shrunk toward the
    circuit-wide side rate in proportion to how few sections back it up, so a
    four-room round does not get treated as strong evidence of a broken topic.
    """
    if shrink <= 0 or n <= 0:
        return 0.0
    rate = (n * loo_gov_rate + shrink * prior_rate) / (n + shrink)
    rate = min(max(rate, 0.02), 0.98)
    return SCALE * math.log10(rate / (1.0 - rate))


@dataclass
class EloState:
    params: EloParams
    rating: dict[int, float] = field(default_factory=dict)
    games: dict[int, int] = field(default_factory=dict)
    last_day: dict[int, str] = field(default_factory=dict)
    league_rounds: dict[tuple[int, str], int] = field(default_factory=dict)
    wins: dict[int, float] = field(default_factory=dict)
    peak: dict[int, float] = field(default_factory=dict)
    carried_to: dict[int, int] = field(default_factory=dict)  # season each
                                # debater's rating has been regressed up to
    speak_sum: dict[int, float] = field(default_factory=dict)
    speak_n: dict[int, float] = field(default_factory=dict)  # weighted count
    # Strength of schedule, accumulated causally: each round adds the other
    # side's team mean at the rating it carried INTO the round. Not used by the
    # rating arithmetic - publish.strength_of_schedule reads it, and doing it
    # there from final ratings instead would leak the future.
    sos_sum: dict[int, float] = field(default_factory=dict)  # opponents faced
    sos_n: dict[int, int] = field(default_factory=dict)
    # The same accumulator per season, so a standing can show the difficulty of
    # the schedule that season rather than of a whole career.
    season_sos_sum: dict[tuple, float] = field(default_factory=dict)
    season_sos_n: dict[tuple, int] = field(default_factory=dict)
    last_season: int | None = None
    history: list[tuple] = field(default_factory=list)
    # Per-debater, per-round record, populated only when run_elo is asked for
    # it. One RoundRecord per debater per match, in match order. This exists so
    # that a profile's round history is the engine's own arithmetic rather than
    # a second copy of it - see the note on run_elo's record_rounds argument.
    rounds: list["RoundRecord"] = field(default_factory=list)
    _k_base: dict[int, float] = field(default_factory=dict, repr=False)
    _rust: dict[int, float] = field(default_factory=dict, repr=False)

    # Per-season views. ``end_of_season`` freezes every rating as it stood when
    # a season finished, which is what a season ranking actually means - a
    # debater's 2021 standing is not their rating today. ``start_of_season``
    # holds the same figures on arrival, so a season's progress is the
    # difference. ``season_games`` / ``season_wins`` are that season's record
    # alone.
    end_of_season: dict[int, dict[int, float]] = field(default_factory=dict)
    start_of_season: dict[int, dict[int, float]] = field(default_factory=dict)
    season_games: dict[tuple[int, int], int] = field(default_factory=dict)
    season_wins: dict[tuple[int, int], float] = field(default_factory=dict)
    season_peak: dict[tuple[int, int], float] = field(default_factory=dict)

    def get(self, pid: int) -> float:
        return self.rating.get(pid, BASE_RATING)

    def k_for(self, pid: int, today: str | None = None) -> float:
        p = self.params
        n = self.games.get(pid, 0)
        # The decay depends only on the round count, and params is frozen, so
        # the exp() is worth memoising: it was recomputed for every debater in
        # every round, against a few hundred distinct values of n.
        k = self._k_base.get(n)
        if k is None:
            k = p.k_final + (p.k_init - p.k_final) * math.exp(-n / max(p.k_tau, 1e-9))
            self._k_base[n] = k
        if p.k_rating_tau > 0.0:
            over = self.rating.get(pid, BASE_RATING) - p.k_rating_r0
            if over > 0.0:
                k /= 1.0 + over / p.k_rating_tau
        if p.time_k and today:
            k *= self.rust_mult(pid, today)
        return k

    def home_bonus(self, pid: int, lg: str | None) -> float:
        """How much of this debater's career has been in this league."""
        if not lg or not self.params.home_league_adj:
            return 0.0
        n = self.games.get(pid, 0)
        if n < 5:
            return 0.0
        share = self.league_rounds.get((pid, lg), 0) / n
        return self.params.home_league_adj * (share - 0.5)

    def speak_adj(self, pid: int, r: float) -> float:
        """Pull a rating toward what this debater's own speaker points imply.

        The weight falls off in the number of rounds their win record already
        covers, so this is loud for a newcomer and near-silent for a veteran -
        it supplies evidence where Elo has none rather than overriding evidence
        Elo has earned.
        """
        p = self.params
        if not p.speak_a:
            return r
        # The experience cutoff is tested before the speaks lookup: both paths
        # return r untouched, and with speak_max_games on, every veteran's round
        # then costs one dict lookup instead of two.
        n = self.games.get(pid, 0)
        if p.speak_max_games and n >= p.speak_max_games:
            return r
        n_s = self.speak_n.get(pid, 0.0)
        if n_s <= 0:
            return r
        zbar = self.speak_sum.get(pid, 0.0) / n_s
        lam = (p.speak_a * (p.speak_ke / (n + p.speak_ke))
               * (n_s / (n_s + p.speak_ks)))
        return r + lam * ((BASE_RATING + p.speak_gamma * zbar) - r)

    def _ramp(self, start: float, end: float, tau: float, n: int) -> float:
        """Move from `start` at no experience toward `end` as rounds accumulate."""
        if end < 0:
            return start
        w = n / (n + max(tau, 1e-9))
        return start + (end - start) * w

    def split_for(self, pid: int) -> float:
        p = self.params
        return self._ramp(p.partner_split, p.partner_split_end,
                          p.partner_split_tau, self.games.get(pid, 0))

    def catch_up(self, pid: int, season: int) -> None:
        """Apply any between-season regression this debater has not had yet.

        Done on arrival rather than to the whole table at each boundary. The
        bulk version regressed EVERY rating ever created, including debaters who
        had long since graduated - and with season_carry above 1, which is what
        the fit wants, their ratings then grew 15% above the mean every year
        forever. Eight years of that put debaters who last competed in 2017 at
        the top of the all-time table with ratings hundreds of points above
        their own peak.

        A returning debater compounds over the gap only when the carry
        REGRESSES toward the mean; an amplifying carry is applied once however
        long they were away. See the comment below.
        """
        prev = self.carried_to.get(pid)
        if prev is None:
            self.carried_to[pid] = season
            return
        if season <= prev:
            return
        gap = season - prev
        carry = self.carry_for(pid)
        # Compounding is only defensible in ONE direction.
        #
        # Below 1 the carry regresses toward the mean, and compounding it over a
        # long absence is right: the longer someone has been gone the less their
        # old rating says, so it should decay toward the prior.
        #
        # Above 1 it amplifies the deviation from the mean - the fit asks for
        # this because debaters improve over a summer - and compounding THAT
        # over an absence is not modelling anything. Absence is not evidence of
        # improvement. Left uncapped it produced the LD all-time number one: a
        # debater who ended 2016 on 1706.5, debated nothing for nine seasons,
        # and returned in 2025 rated 3690.3, because 1.3**9 is 10.6. Her win
        # rate over the whole career was 53.7%.
        steps = gap if carry <= 1.0 else 1
        r = self.rating.get(pid, BASE_RATING)
        self.rating[pid] = BASE_RATING + (r - BASE_RATING) * (carry ** steps)
        self.carried_to[pid] = season
        # The season a debater arrives at is only settled once they turn up, so
        # the snapshot is written here rather than in bulk at the boundary. A
        # debater who sits a season out simply does not appear in it.
        self.start_of_season.setdefault(season, {})[pid] = self.display(pid)

    def carry_for(self, pid: int) -> float:
        p = self.params
        return self._ramp(p.season_carry, p.season_carry_end,
                          p.season_carry_tau, self.games.get(pid, 0))

    def display(self, pid: int) -> float:
        """The rating a debater is SHOWN at, as opposed to carried at.

        ``rating`` stays the pure result-driven number, because that is what
        the update arithmetic has to be consistent with. What gets published is
        the fused estimate, which is the better one: split-half reliability for
        a debater with a handful of rounds is 0.16 raw against 0.36 fused, so
        the raw figure is close to noise for exactly the people most likely to
        be looking themselves up.
        """
        return self.speak_adj(pid, self.get(pid))

    def rust_mult(self, pid: int, today: str) -> float:
        """How much less we should trust a rating that has been sitting idle.

        Elapsed days, not rounds: someone back after a summer is genuinely less
        known than someone who debated last weekend, and a rating system with no
        clock cannot say so.
        """
        p = self.params
        prev = self.last_day.get(pid)
        if not prev:
            return 1.0
        try:
            a = _date(prev)
            b = _date(today)
        except Exception:
            return 1.0
        days = max((b - a).days, 0)
        # Depends only on the gap, and params is frozen, so the pow is memoised
        # rather than recomputed for every debater in every round.
        mult = self._rust.get(days)
        if mult is None:
            mult = min((1.0 + days / 30.0) ** p.time_k, p.time_cap)
            self._rust[days] = mult
        return mult

    def _roll_season(self, season: int) -> None:
        if self.last_season is None:
            self.last_season = season
            return
        if season == self.last_season:
            return
        # Freeze the finished season. Snapshots hold DISPLAY values - they exist
        # to be shown, and freezing the raw number would leave season tables
        # saying something different from the all-time table for the same
        # debater. Only debaters who actually competed are frozen, so a season
        # table is not padded out with people who were not there.
        self._close_season(self.last_season)
        self.last_season = season
        # start_of_season is written by catch_up, as each debater arrives.

    def _close_season(self, season: int) -> None:
        """Freeze a finished season.

        Snapshots hold DISPLAY values - they exist to be shown, and freezing the raw
        number would leave season tables saying something different from the all-time
        table for the same debater. Only debaters who actually competed are frozen,
        so a season table is not padded out with people who were not there.

        The season PEAK is left alone. This used to lift it to the season's final
        rating, and finish() did the same to the career peak with the final
        rating of the career, which had two effects the window exists to
        prevent. A debater who stops while hot got the full noise of their last
        round back: 31 of the all-time top 100 had peak equal to current, by up
        to 126 points, and a 7-round career reached rank 89 that the windowed
        peak put at 880. And because the two lifts used different final ratings,
        career peak fell BELOW a season peak for 1,114 debaters, the number one
        included. A peak is the best ``peak_window``-round stretch, and it stays
        that.
        """
        played = {pid for (s, pid) in self.season_games if s == season}
        self.end_of_season[season] = {pid: self.display(pid) for pid in played}

    def finish(self) -> None:
        """Close the final season and settle the peaks.

        A career peak can never sit below one of its own season peaks: both are
        maxima of the same windowed value, so the loop keeps them consistent,
        and this makes the invariant explicit for anything that fills either
        table another way.

        There is deliberately NO lift to the final rating here (see
        _close_season). With ``peak_window`` above 1 a debater still improving
        at the end of their career finishes above their own peak, and "Elo 1953,
        peak 1920" is then a true statement: the current rating is one noisy
        estimate, the peak is the best eight-round stretch. The site explains it
        rather than hiding it.
        """
        if self.last_season is not None:
            self._close_season(self.last_season)
        for (season, pid), sp in self.season_peak.items():
            if sp > self.peak.get(pid, BASE_RATING):
                self.peak[pid] = sp


def _logistic(x: float) -> float:
    if x >= 0:
        return 1.0 / (1.0 + math.exp(-x))
    z = math.exp(x)
    return z / (1.0 + z)


_LEAGUE_PATTERNS = (
    ("NYPDL", r"nypdl"), ("CFL", r"\bcfl\b|coast forensic"), ("GGSA", r"ggsa"),
    ("SDIVSL", r"sdivsl"), ("TCFL", r"tcfl"), ("WBFL", r"wbfl"),
    ("SCDL", r"scdl"), ("OCSL", r"ocsl"), ("YFL", r"\byfl\b"),
)


def judge_prior_ballots(conn) -> dict[tuple[int, int], int]:
    """(judge, tournament) -> ballots that judge had already sat before it.

    Strictly prior, so using it to weight a score cannot smuggle in anything
    about the round being weighted.
    """
    acc: dict[int, int] = {}
    out: dict[tuple[int, int], int] = {}
    for r in conn.execute(
        "SELECT judge_id, tourn_id, ballots FROM judge_activity"
        " WHERE judge_id IS NOT NULL ORDER BY date, tourn_id"
    ):
        out[(r["judge_id"], r["tourn_id"])] = acc.get(r["judge_id"], 0)
        acc[r["judge_id"]] = acc.get(r["judge_id"], 0) + (r["ballots"] or 0)
    return out


def load_speaks(conn, min_cell: int = 8, min_event: int = 20,
                judge_min: int = 0, judge_mult: float = 1.0
                ) -> dict[tuple[int, int], float | tuple[float, float]]:
    """(match, debater) -> that debater's speaker score, standardised.

    Raw points are not comparable across the database: judges use different
    ranges and the league has run on at least three different scales. Every
    score is therefore turned into a z within the (event, judge) cell that
    produced it, falling back to the event as a whole when a judge has too few
    scores to estimate a spread from.

    Standardising inside the judge is also what makes the scale problem go
    away without having to detect which scale was in use - a judge's own mean
    and spread absorb it, whatever it was.

    With ``judge_mult`` above 1, a score from a judge who has already sat at
    least ``judge_min`` ballots counts for more, and the returned value becomes
    ``(z, weight)`` rather than a bare z. The weight is carried through to the
    engine's evidence count, so an experienced panel is worth more than one
    observation and a first-timer's is worth less.
    """
    rows = list(conn.execute("""
        SELECT b.match_id, b.judge_id, sp.person_id, sp.points,
               m.event_id, m.tourn_id
        FROM speaker_points sp
        JOIN ballots b ON b.ballot_id = sp.ballot_id
        JOIN matches m ON m.match_id = b.match_id
        WHERE sp.points IS NOT NULL"""))
    weighted = judge_mult != 1.0 and judge_min >= 0
    prior = judge_prior_ballots(conn) if weighted else {}
    by_cell: dict[tuple, list[float]] = {}
    by_event: dict[int, list[float]] = {}
    for r in rows:
        by_cell.setdefault((r["event_id"], r["judge_id"]), []).append(r["points"])
        by_event.setdefault(r["event_id"], []).append(r["points"])

    def stats(v):
        mu = sum(v) / len(v)
        return mu, math.sqrt(sum((x - mu) ** 2 for x in v) / len(v))

    cell = {k: stats(v) for k, v in by_cell.items() if len(v) >= min_cell}
    event = {k: stats(v) for k, v in by_event.items() if len(v) >= min_event}

    acc: dict[tuple[int, int], list[tuple[float, float]]] = {}
    for r in rows:
        ms = cell.get((r["event_id"], r["judge_id"])) or event.get(r["event_id"])
        if not ms or ms[1] <= 1e-9:
            continue
        w = 1.0
        if weighted:
            n_prior = prior.get((r["judge_id"], r["tourn_id"]), 0)
            w = judge_mult if n_prior >= judge_min else 1.0
        acc.setdefault((r["match_id"], r["person_id"]), []).append(
            ((r["points"] - ms[0]) / ms[1], w))

    out: dict[tuple[int, int], float | tuple[float, float]] = {}
    for k, v in acc.items():
        tw = sum(w for _, w in v)
        z = sum(z_ * w for z_, w in v) / tw
        # The round is worth the MEAN of its ballots' weights: a panel of three
        # experienced judges is a better read than one, not three times the
        # evidence about the debater.
        out[k] = z if not weighted else (z, tw / len(v))
    return out


def load_leagues(conn) -> dict[int, str]:
    """Which regional league each tournament belongs to, by name.

    The leagues run different rules - NYPDL bars internet research and gives a
    shorter prep period - and a rating fitted across all of them is beatable
    inside one. Everything unmatched is the national circuit.
    """
    import re as _re
    out: dict[int, str] = {}
    for row in conn.execute("SELECT tourn_id, name FROM tournaments"):
        name = (row["name"] or "").lower()
        out[row["tourn_id"]] = next(
            (lab for lab, pat in _LEAGUE_PATTERNS if _re.search(pat, name)), "national")
    return out


def run_elo(
    matches: list[Match],
    params: EloParams,
    record_history: bool = False,
    predict_from: str | None = None,
    schools: dict[int, str] | None = None,
    leagues: dict[int, str] | None = None,
    on_predict=None,
    debut=None,
    speaks: dict[tuple[int, int], float] | None = None,
    record_rounds: bool = False,
) -> tuple[EloState, list[Pred]]:
    """Play every match in order, updating ratings.

    Returns the final state and the predictions made *before* each update - i.e.
    genuine out-of-sample forecasts, since the model has never seen the match it
    is predicting.

    With ``record_rounds``, ``state.rounds`` is filled with one RoundRecord per
    debater per match: what they came in at, what the season regression did to
    them, what the result moved them by, and the display rating either side of
    it. This is how a profile page gets a round history that reconciles with
    the rating printed above it, without a second implementation of the
    arithmetic drifting away from this one. It costs an extra display
    computation per debater per round, so it is off by default and the tuning
    path never pays for it.
    """
    state = EloState(params)
    preds: list[Pred] = []
    schools = schools or {}

    # Running school means, maintained incrementally, for the hierarchical
    # prior. A debater with few rounds is predicted largely as their programme;
    # the pull fades as their own record accumulates.
    sch_sum: dict[str, float] = {}
    sch_n: dict[str, int] = {}
    MIN_SCHOOL = 3

    def prior_for(pid: int) -> float:
        s = schools.get(pid)
        if s and sch_n.get(s, 0) >= MIN_SCHOOL:
            return sch_sum[s] / sch_n[s]
        return BASE_RATING

    def effective(pid: int) -> float:
        r = state.rating.get(pid, BASE_RATING)
        if params.prior_kappa > 0:
            n = state.games.get(pid, 0)
            r = (n * r + params.prior_kappa * prior_for(pid)) / (n + params.prior_kappa)
        return r

    # The running school means are read only by prior_for, which is reached only
    # when prior_kappa is positive. With the prior off - which is how it ships -
    # maintaining them is pure overhead, so it is skipped entirely.
    track_schools = params.prior_kappa > 0

    def register(pid: int, m: "Match") -> None:
        if pid in state.rating:
            return
        # A debut is the one moment a rating is pure assumption. `debut` lets a
        # caller supply something better than "everyone starts average" - the
        # programme they came up through, who they are partnered with, the
        # field they entered. It sees only state as it stands, so it cannot
        # know anything about the round it is seeding for.
        start = BASE_RATING if debut is None else float(debut(pid, m, state))
        if debut is not None:
            state.rating[pid] = start
        if track_schools:
            s = schools.get(pid)
            if s:
                sch_sum[s] = sch_sum.get(s, 0.0) + start
                sch_n[s] = sch_n.get(s, 0) + 1

    def bump(pid: int, delta: float) -> None:
        s = schools.get(pid)
        if s and s in sch_sum:
            sch_sum[s] += delta

    # Per-round motion statistics. Every section of a round argues the same
    # motion, so the round's aggregate result measures that motion's side lean.
    round_sum: dict[int, float] = {}
    round_n: dict[int, int] = {}
    if params.motion_shrink > 0:
        for m in matches:
            round_sum[m.round_id] = round_sum.get(m.round_id, 0.0) + m.gov_score
            round_n[m.round_id] = round_n.get(m.round_id, 0) + 1
    prior_rate = expected(0.0, 0.0, params.side_adv)

    # Everything below is read once per match or oftener, so it is bound to a
    # local here rather than re-resolved through params/state on every lookup.
    # Nothing about the arithmetic changes; these are the same values.
    p_alpha = params.partner_alpha
    p_side = params.side_adv
    p_varstab = params.variance_stabilised
    p_speak_a = params.speak_a
    p_speak_in_update = params.speak_in_update
    p_motion = params.motion_shrink
    p_margin_w = params.margin_weight
    p_margin_ramp = params.margin_ramp
    p_margin_joint = params.margin_joint
    p_panel = params.panel_exp
    p_elim_w = params.elim_weight
    p_elim_depth = params.elim_depth_exp
    p_judge_w = params.judge_exp_weight
    p_parli_w = params.judge_parli_weight
    p_field = params.field_exp
    p_peak_w = params.peak_window
    # Trailing display ratings per debater, only allocated when the smoothing is
    # actually on, so the default configuration pays nothing for it.
    peak_buf: dict[int, list[float]] = {}
    p_damp = params.mismatch_damp
    damp_on = p_damp > 0
    p_credit = params.speak_credit
    p_split = params.partner_split
    p_split_end = params.partner_split_end
    p_monotone = params.monotone_result
    st_rating = state.rating
    st_games = state.games
    st_last_day = state.last_day
    st_peak = state.peak
    st_wins = state.wins
    st_speak_sum = state.speak_sum
    st_speak_n = state.speak_n
    st_sos_sum = state.sos_sum
    st_sos_n = state.sos_n
    st_ssos_sum = state.season_sos_sum
    st_ssos_n = state.season_sos_n
    st_league_rounds = state.league_rounds
    st_season_games = state.season_games
    st_season_wins = state.season_wins
    st_season_peak = state.season_peak
    st_k_for = state.k_for
    st_display = state.display
    st_speak_adj = state.speak_adj
    st_home_bonus = state.home_bonus
    st_catch_up = state.catch_up
    st_roll = state._roll_season
    leagues = leagues or {}
    speaks_get = speaks.get if speaks is not None else None
    rounds_out = state.rounds

    def _ps(team):
        """Split strength for a pair, at their mean experience.

        The term is zero-sum between two partners, so it needs one strength.
        """
        if p_split_end < 0 or len(team) != 2:
            return p_split
        return sum(state.split_for(q) for q in team) / 2.0

    def _clamp(d: float, sign: int) -> float:
        """Hold the update to the sign of the result, if asked."""
        if not p_monotone or sign == 0:
            return d
        return max(d, 0.0) if sign > 0 else min(d, 0.0)

    for m in matches:
        st_roll(m.season)

        everyone = m.gov + m.opp
        season = m.season
        today = m.date[:10]
        if record_rounds:
            # The season regression lands inside catch_up, so it has to be
            # measured across it: a debater's first round of a season starts
            # from a rating no result produced, and a history that hides that
            # step cannot be added up.
            carry_of = {}
            for pid in everyone:
                register(pid, m)
                _r0 = st_rating.get(pid, BASE_RATING)
                st_catch_up(pid, season)
                carry_of[pid] = st_rating.get(pid, BASE_RATING) - _r0
        else:
            for pid in everyone:
                register(pid, m)
                st_catch_up(pid, season)
        gov_ratings = [effective(p) for p in m.gov]
        opp_ratings = [effective(p) for p in m.opp]
        if record_rounds:
            raw_before = {p: st_rating.get(p, BASE_RATING) for p in everyone}
            shown_before = {p: st_speak_adj(p, raw_before[p]) for p in everyone}
        lg = leagues.get(m.tourn_id)
        n_gov = len(m.gov) or 1
        n_opp = len(m.opp) or 1
        gov_home = sum(st_home_bonus(p, lg) for p in m.gov) / n_gov
        opp_home = sum(st_home_bonus(p, lg) for p in m.opp) / n_opp
        r_gov = team_strength(gov_ratings, p_alpha) + gov_home
        r_opp = team_strength(opp_ratings, p_alpha) + opp_home
        actual = m.gov_score

        # Speaker points sharpen the FORECAST without being charged to the
        # record. The rating a debater earns stays a function of results only;
        # what their own scores add is a better read on how good they already
        # were, which is information the forecast should have and the update
        # should not - see speak_in_update.
        f_gov, f_opp = r_gov, r_opp
        if p_speak_a:
            f_gov = team_strength([st_speak_adj(p, r)
                                   for p, r in zip(m.gov, gov_ratings)],
                                  p_alpha) + gov_home
            f_opp = team_strength([st_speak_adj(p, r)
                                   for p, r in zip(m.opp, opp_ratings)],
                                  p_alpha) + opp_home
            if p_speak_in_update:
                r_gov, r_opp = f_gov, f_opp

        # Rounds of prior experience of the least-seen debater. Both the
        # prediction record and the margin ramp want it, and no rating has moved
        # between the two, so it is computed once.
        seen_min = min(st_games.get(p, 0) for p in everyone)

        # The forecast a user would actually get: at prediction time nobody
        # knows how the motion will break, so it uses the global side term only.
        exp_gov = expected(f_gov, f_opp, p_side)
        if predict_from is None or m.date >= predict_from:
            preds.append(Pred(exp_gov, actual, m, seen_min))
            # Inspection hook: the caller sees each side's effective ratings as
            # they stood BEFORE the round, which is the only moment at which a
            # counterfactual ("what if we had not known this debater?") is
            # answerable. Read-only by contract - it must not touch state.
            if on_predict is not None:
                on_predict(m, gov_ratings, opp_ratings, state, lg)

        # For crediting the result, subtract the motion's lean so that winning
        # on a broken topic earns less than winning on a balanced one. Computed
        # leave-one-out, so a match never helps explain away its own result.
        exp_update = expected(r_gov, r_opp, p_side)
        if p_motion > 0:
            n = round_n.get(m.round_id, 0) - 1
            if n > 0:
                loo = (round_sum[m.round_id] - m.gov_score) / n
                offset = _motion_offset(loo, n, prior_rate, p_motion)
                exp_update = expected(r_gov, r_opp, offset)

        # Speaker points say *how* a round was won. Blending the margin into
        # the update target keeps that information, while the forecast scored
        # above stays a pure prediction of the ballot.
        target = actual
        margin_add = 0.0
        if p_margin_w and m.margin_z is not None:
            mw = p_margin_w
            if p_margin_ramp > 0:
                mw *= seen_min / (seen_min + p_margin_ramp)
            if p_margin_joint:
                # Kovalchik's JOINT ADDITIVE form. The margin enters as its own
                # residual ADDED to the update, rather than being blended into
                # the target - which is the linear form below, and which pays
                # for the margin by discounting the ballot: at weight w the
                # win/loss only counts (1-w).
                #
                # Of the four MOV extensions she compares (linear, joint
                # additive, multiplicative, logistic) all improved prediction,
                # but only the joint additive one kept ratings unbiased with
                # stable variance. The difference is exactly this: it adds
                # information instead of trading it away.
                margin_add = mw * (_logistic(m.margin_z) - exp_update)
            else:
                target = (1.0 - mw) * actual + mw * _logistic(m.margin_z)

        weight = (m.n_ballots ** p_panel) if p_panel else 1.0
        if m.is_elim:
            weight *= p_elim_w
            if p_elim_depth and m.elim_sections:
                # Normalised at semis, so elim_weight keeps its meaning.
                weight *= (2.0 / m.elim_sections) ** p_elim_depth
        if p_judge_w:
            # Parli rounds can be worth more than rounds in other formats.
            other = max(m.judge_exp - m.judge_exp_format, 0.0)
            eff = other + p_parli_w * m.judge_exp_format
            # +2 keeps a first-time judge from zeroing the round out entirely.
            weight *= ((eff + 2.0) / 12.0) ** p_judge_w
        if p_field and m.field_size:
            # A round in a 90-team open field is stronger evidence than one in a
            # six-team local. 32 entries is roughly the median parli field.
            weight *= (max(m.field_size, 2) / 32.0) ** p_field
        delta = target - exp_update + margin_add
        if p_varstab:
            # Reshapes how far a result moves a rating without touching K,
            # the panel weight or the credit split, so the comparison
            # isolates the update shape and nothing else.
            delta *= variance_stabilising_gain(r_gov, r_opp, p_side)

        # Each debater moves on their own K, so the newcomer (large K) absorbs
        # most of the learning while the established partner (small K) barely
        # shifts. Mismatch damping further shields whoever is carrying.
        gov_split = speak_split(m.gov, speaks, m.match_id, _ps(m.gov))
        opp_split = speak_split(m.opp, speaks, m.match_id, _ps(m.opp))
        # +1 for the side that took the round, -1 for the side that lost it,
        # 0 when the panel actually split evenly and nobody did either.
        won_gov = 0 if actual == 0.5 else (1 if actual > 0.5 else -1)

        # _clamp is inlined here: it is two comparisons, and the call was
        # costing more than the work.
        clamp_gov = p_monotone and won_gov != 0
        # With damping off every weight is 1.0, so the call and its list are
        # skipped rather than recomputed for both sides of every round.
        gov_cw = credit_weights(gov_ratings, p_damp) if damp_on else _ones(n_gov)
        opp_cw = credit_weights(opp_ratings, p_damp) if damp_on else _ones(n_opp)
        deltas = {} if record_rounds else None
        # speak_credit scales ONLY the shared-result term, never sp. sp is
        # speak_split's equal-and-opposite pair adjustment, computed from the
        # same z; giving the two partners different multipliers on it would
        # destroy the zero-sum property that is speak_split's whole purpose and
        # would count the same signal twice. No sweep can settle that - both
        # terms are 0.0 in every shipped params file - so it is settled here by
        # the argument. The floor at 0 is what keeps a freak score from
        # inverting the update; see EloParams.speak_credit. It binds only at
        # |speak_credit| > 0.5 and so cannot move any measured number in the
        # swept range.
        for pid, cw, sp in zip(m.gov, gov_cw, gov_split):
            cwi = cw * max(0.0, 1.0 + p_credit * _own_z(speaks, m.match_id, pid)) \
                if p_credit else cw
            d = st_k_for(pid, today) * weight * (cwi * delta + sp)
            if clamp_gov:
                if won_gov > 0:
                    if d < 0.0:
                        d = 0.0
                elif d > 0.0:
                    d = 0.0
            st_rating[pid] = st_rating.get(pid, BASE_RATING) + d
            if track_schools:
                bump(pid, d)
            if deltas is not None:
                deltas[pid] = d
        # Textually identical to the gov branch apart from -cwi, and sp is
        # correctly NOT negated: "the gov branch got fixed and the opp branch
        # did not" is the failure mode this shape invites.
        for pid, cw, sp in zip(m.opp, opp_cw, opp_split):
            cwi = cw * max(0.0, 1.0 + p_credit * _own_z(speaks, m.match_id, pid)) \
                if p_credit else cw
            d = st_k_for(pid, today) * weight * (-cwi * delta + sp)
            if clamp_gov:
                if won_gov < 0:
                    if d < 0.0:
                        d = 0.0
                elif d > 0.0:
                    d = 0.0
            st_rating[pid] = st_rating.get(pid, BASE_RATING) + d
            if track_schools:
                bump(pid, d)
            if deltas is not None:
                deltas[pid] = d

        # Who each side just faced, at the ratings they carried into the round.
        _gm = sum(gov_ratings) / max(len(gov_ratings), 1)
        _om = sum(opp_ratings) / max(len(opp_ratings), 1)
        for _side, _faced in ((m.gov, _om), (m.opp, _gm)):
            for pid in _side:
                st_sos_sum[pid] = st_sos_sum.get(pid, 0.0) + _faced
                st_sos_n[pid] = st_sos_n.get(pid, 0) + 1
                _sk = (m.season, pid)
                st_ssos_sum[_sk] = st_ssos_sum.get(_sk, 0.0) + _faced
                st_ssos_n[_sk] = st_ssos_n.get(_sk, 0) + 1

        _lg = leagues.get(m.tourn_id) if leagues else None
        for pid in everyone:
            st_games[pid] = st_games.get(pid, 0) + 1
            st_last_day[pid] = today
            if speaks_get is not None:
                v = speaks_get((m.match_id, pid))
                if v is not None:
                    z, w = v if isinstance(v, tuple) else (v, 1.0)
                    st_speak_sum[pid] = st_speak_sum.get(pid, 0.0) + w * z
                    st_speak_n[pid] = st_speak_n.get(pid, 0.0) + w
            if _lg:
                k = (pid, _lg)
                st_league_rounds[k] = st_league_rounds.get(k, 0) + 1
            # The fused figure is what both peak tables record, and it is not
            # cheap - one call, used twice. Both keys are still written on every
            # round, so a debater who never rises above the base rating still
            # has a peak entry.
            disp = st_speak_adj(pid, st_rating.get(pid, BASE_RATING))
            # A peak is a running maximum, so it keeps every high noise draw
            # forever. Averaging the last few rounds first removes most of that
            # without flattening real within-season movement - see peak_window.
            if p_peak_w > 1:
                buf = peak_buf.get(pid)
                if buf is None:
                    buf = peak_buf[pid] = []
                buf.append(disp)
                if len(buf) > p_peak_w:
                    del buf[0]
                for_peak = sum(buf) / len(buf)
            else:
                for_peak = disp
            st_peak[pid] = max(st_peak.get(pid, BASE_RATING), for_peak)
            key = (season, pid)
            st_season_games[key] = st_season_games.get(key, 0) + 1
            st_season_peak[key] = max(st_season_peak.get(key, BASE_RATING), for_peak)
        for pid in m.gov:
            st_wins[pid] = st_wins.get(pid, 0.0) + actual
            key = (season, pid)
            st_season_wins[key] = st_season_wins.get(key, 0.0) + actual
        rest = 1.0 - actual
        for pid in m.opp:
            st_wins[pid] = st_wins.get(pid, 0.0) + rest
            key = (season, pid)
            st_season_wins[key] = st_season_wins.get(key, 0.0) + rest

        if record_rounds:
            # Emitted after the tail loop so shown_after reflects this round's
            # speaker points, exactly as the published rating does.
            mid = m.match_id
            for side, team, faced in (("G", m.gov, _om), ("O", m.opp, _gm)):
                for pid in team:
                    rounds_out.append(RoundRecord(
                        match_id=mid, person_id=pid, side=side,
                        carry=carry_of[pid], rating_before=raw_before[pid],
                        delta=deltas[pid], shown_before=shown_before[pid],
                        shown_after=st_speak_adj(
                            pid, st_rating.get(pid, BASE_RATING)),
                        opp_mean=faced,
                    ))

        if record_history:
            state.history.append(
                (m.date, m.match_id, m.gov, m.opp, exp_gov, actual,
                 [st_display(p) for p in everyone])
            )

    state.finish()
    return state, preds


# --- Glicko-2 ---------------------------------------------------------------
# Elo assumes every rating is equally trustworthy. In debate most competitors
# have very few rounds, so Glicko-2's explicit rating deviation is a natural fit
# and gives a principled confidence interval alongside the number.

GLICKO_SCALE = 173.7178


@dataclass(frozen=True)
class GlickoParams:
    tau: float = 0.5            # volatility constraint
    rd_init: float = 350.0
    vol_init: float = 0.06
    side_adv: float = 0.0
    season_rd_bump: float = 50.0
    # --- carried over from the Elo engine -----------------------------------
    # Textbook Glicko-2 treats every round as one unit of evidence, which threw
    # away most of what this project had already learned: it lost 0.024 (parli)
    # to 0.049 (policy) log loss to the tuned Elo engine, about 40% of the whole
    # edge over a coin flip. These enter where evidence is accumulated, which is
    # the natural place for them - a round on a five-judge panel IS more evidence
    # than a round on one.
    panel_exp: float = 0.0      # weight a round by n_ballots ** panel_exp
    elim_weight: float = 1.0    # elimination rounds carry more
    field_exp: float = 0.0      # weight by field size ** field_exp
    season_carry: float = 1.0   # regress mu toward the mean between seasons
    partner_alpha: float = 1.0  # 1.0 = plain mean of partners, as before


@dataclass
class _G:
    mu: float
    phi: float
    sigma: float


def _g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + 3.0 * phi * phi / (math.pi**2))


def _e(mu: float, mu_j: float, phi_j: float) -> float:
    return 1.0 / (1.0 + math.exp(-_g(phi_j) * (mu - mu_j)))


def run_glicko(
    matches: list[Match],
    params: GlickoParams,
    predict_from: str | None = None,
) -> tuple[dict[int, _G], list[Pred]]:
    """Glicko-2 over rating periods, one period per tournament.

    Grouping by tournament is the natural period: results inside a tournament
    are simultaneous evidence about the same version of a debater.
    """
    players: dict[int, _G] = {}
    # State as of each debater's LAST ACTUAL ROUND, never aged past it.
    #
    # The season bump below raises rd for everyone who has ever competed, every
    # season, so a debater who graduated in 2016 has been bumped at every season
    # boundary since and their rd has saturated at rd_init - mean rd runs 88 for
    # debaters last seen in 2025 against 171 for 2012-2019. That is right for
    # "how sure are we they would still be this good today", which is what a
    # prediction needs, and wrong for "how good were they", which is what a
    # leaderboard asks. Ranking on the aged value buried Steven Herman at 2456th.
    final: dict[int, _G] = {}
    # Same freeze, per season: a debater's state at their last round IN that
    # season, so a season standing is ranked on the evidence that season
    # actually produced rather than on a career-final or time-aged value.
    season_final: dict[tuple[int, int], _G] = {}
    preds: list[Pred] = []
    seen_count: dict[int, int] = {}

    def get(pid: int) -> _G:
        if pid not in players:
            players[pid] = _G(0.0, params.rd_init / GLICKO_SCALE, params.vol_init)
        return players[pid]

    periods: list[tuple[int, int, list[Match]]] = []
    for m in matches:
        if periods and periods[-1][0] == m.tourn_id:
            periods[-1][2].append(m)
        else:
            periods.append((m.tourn_id, m.season, [m]))

    last_season: int | None = None
    for _tid, season, group in periods:
        if last_season is not None and season != last_season:
            bump = params.season_rd_bump / GLICKO_SCALE
            carry = params.season_carry
            for pid, p in players.items():
                players[pid] = _G(p.mu * carry,
                                  min(math.sqrt(p.phi**2 + bump**2),
                                      params.rd_init / GLICKO_SCALE), p.sigma)
        last_season = season

        # Snapshot: everyone in this tournament is rated as they were on arrival.
        snap = {pid: get(pid) for m in group for pid in m.gov + m.opp}
        outcomes: dict[int, list[tuple[_G, float]]] = {}

        side = params.side_adv / GLICKO_SCALE
        for m in group:
            g_mu = _team_mu([snap[p].mu for p in m.gov], params.partner_alpha)
            g_phi = math.sqrt(sum(snap[p].phi ** 2 for p in m.gov)) / len(m.gov)
            o_mu = _team_mu([snap[p].mu for p in m.opp], params.partner_alpha)
            o_phi = math.sqrt(sum(snap[p].phi ** 2 for p in m.opp)) / len(m.opp)

            if predict_from is None or m.date >= predict_from:
                seen = min(seen_count.get(p, 0) for p in m.gov + m.opp)
                preds.append(Pred(_e(g_mu + side, o_mu, o_phi), m.gov_score, m, seen))
            for pid in m.gov + m.opp:
                seen_count[pid] = seen_count.get(pid, 0) + 1

            w = 1.0
            if params.panel_exp:
                w *= max(m.n_ballots or 1, 1) ** params.panel_exp
            if m.is_elim and params.elim_weight != 1.0:
                w *= params.elim_weight
            if params.field_exp and m.field_size:
                w *= max(m.field_size, 1) ** params.field_exp
            for pid in m.gov:
                outcomes.setdefault(pid, []).append(
                    (_G(o_mu - side, o_phi, 0.0), m.gov_score, w))
            for pid in m.opp:
                outcomes.setdefault(pid, []).append(
                    (_G(g_mu + side, g_phi, 0.0), 1.0 - m.gov_score, w))

        for pid, results in outcomes.items():
            players[pid] = _update(snap[pid], results, params.tau)
            final[pid] = players[pid]
            season_final[(season, pid)] = players[pid]

    return players, preds, final, season_final


def _team_mu(mus: list[float], alpha: float) -> float:
    """How a partnership's strength aggregates from its members.

    alpha = 1 is the plain mean. Below 1 the stronger partner counts for more,
    which is what the Elo engine found: a strong debater carries a weak one
    further than an average would imply.
    """
    if len(mus) == 1 or alpha >= 1.0:
        return sum(mus) / len(mus)
    hi, lo = max(mus), min(mus)
    return alpha * hi + (1.0 - alpha) * lo


def _update(p: _G, results, tau: float) -> _G:
    """Glicko-2 update, with each result carrying a weight.

    A weight scales how much evidence a round contributes, which is exactly
    where panel size, elimination status and field size belong: they change how
    much a result tells us, not what it says. Weight 1.0 throughout reproduces
    textbook Glicko-2 exactly.
    """
    if not results:
        phi = math.sqrt(p.phi**2 + p.sigma**2)
        return _G(p.mu, phi, p.sigma)

    v_inv = 0.0
    delta_sum = 0.0
    for opp, score, w in results:
        gj = _g(opp.phi)
        ej = _e(p.mu, opp.mu, opp.phi)
        v_inv += w * gj * gj * ej * (1 - ej)
        delta_sum += w * gj * (score - ej)
    if v_inv <= 0:
        return p
    v = 1.0 / v_inv
    delta = v * delta_sum

    a = math.log(p.sigma**2)

    def f(x: float) -> float:
        ex = math.exp(x)
        num = ex * (delta**2 - p.phi**2 - v - ex)
        den = 2.0 * (p.phi**2 + v + ex) ** 2
        return num / den - (x - a) / (tau**2)

    A = a
    if delta**2 > p.phi**2 + v:
        B = math.log(delta**2 - p.phi**2 - v)
    else:
        k = 1
        while f(a - k * tau) < 0 and k < 100:
            k += 1
        B = a - k * tau
    fa, fb = f(A), f(B)
    for _ in range(100):
        if abs(B - A) <= 1e-6:
            break
        C = A + (A - B) * fa / (fb - fa)
        fc = f(C)
        if fc * fb <= 0:
            A, fa = B, fb
        else:
            fa /= 2.0
        B, fb = C, fc
    sigma = math.exp(A / 2.0)

    phi_star = math.sqrt(p.phi**2 + sigma**2)
    phi = 1.0 / math.sqrt(1.0 / phi_star**2 + 1.0 / v)
    mu = p.mu + phi**2 * delta_sum
    return _G(mu, phi, sigma)


def glicko_rating(p: _G) -> tuple[float, float]:
    """(rating, rating deviation) on the familiar 1500-point scale."""
    return BASE_RATING + GLICKO_SCALE * p.mu, GLICKO_SCALE * p.phi


def with_params(base: EloParams, **kw) -> EloParams:
    return replace(base, **kw)
