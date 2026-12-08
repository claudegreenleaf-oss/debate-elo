"""A round's own speaker points must never reach its own forecast.

Speaker points are awarded *in* the round they describe. Using them to predict
that round is leakage, and it does not announce itself - it shows up as a
suspiciously good log loss, which is indistinguishable from a real improvement
unless something actively checks.

Now that speaks feed all three models, this is the check. Each test perturbs one
round's speaker points to an absurd value and asserts the forecast for THAT round
is bit-identical, while forecasts for LATER rounds do move. The second half is
what makes the test worth having: a test that only asserted "the prediction did
not change" would pass just as happily if the engine ignored speaker points
altogether, so it would go green on a broken build and on a build with the feature
deleted.
"""
from __future__ import annotations

import dataclasses

import pytest

from npdl_elo.ratings import EloParams, Match, run_elo


def _match(mid, gov, opp, gov_score=1.0, date="2020-01-04", n_ballots=1,
           margin_z=None):
    return Match(
        match_id=mid, tourn_id=1, event_id=1, round_id=mid, season=2019,
        date=f"{date} 09:00:00", division="open", is_elim=0,
        n_ballots=n_ballots, field_size=16, margin_z=margin_z,
        judge_exp=10.0, judge_exp_format=5.0, gov_score=gov_score,
        gov=tuple(gov), opp=tuple(opp), sort_key=f"{mid:04d}",
    )


def _stream():
    """Enough rounds that the perturbed one has successors to influence."""
    out = []
    for i in range(1, 13):
        gov = (1, 2) if i % 2 else (3, 4)
        opp = (3, 4) if i % 2 else (1, 2)
        out.append(_match(i, gov, opp, gov_score=1.0 if i % 3 else 0.0,
                          date=f"2020-01-{i+3:02d}"))
    return out


# Speaks live and loud: the fusion on, the split on, the margin on, the own-z
# credit on. If any of these paths can leak, this configuration is where it
# shows. speak_credit is here because without it these tests are VACUOUS for
# that path: it reads the round's own speaker points and applies them in the
# UPDATE - legitimate, and the same shape as margin_weight - but nothing
# otherwise asserts it stays out of that round's own FORECAST, and
# tools/ablation.py's constraint 3 ("zero speaks leakage, by
# tests/test_leakage.py") would pass without ever touching it.
LOUD = EloParams(
    speak_a=1.0, speak_gamma=260.0, speak_ke=12.0, speak_ks=1.0,
    speak_max_games=0, partner_split=0.25, margin_weight=0.6, margin_ramp=0.0,
    speak_credit=0.25, monotone_result=False,
)


def _speaks(matches, bump_match=None, bump=0.0):
    """(match, debater) -> z, optionally with ONE SIDE of one round shifted.

    The perturbation is deliberately one-sided. An earlier version of this
    fixture bumped both teams equally, and a leak injected into the engine to
    test the guard moved the forecast only in the last two floating-point digits
    - because a symmetric shift to both sides of a difference cancels. The guard
    technically caught it and would have missed a leak that cancelled exactly.
    Perturbing the government only makes any leak show up as a large,
    unmistakable change in P(gov wins).
    """
    out = {}
    for m in matches:
        for pid in m.gov + m.opp:
            z = 0.1 * ((pid + m.match_id) % 5) - 0.2
            if bump_match is not None and m.match_id == bump_match and pid in m.gov:
                z += bump
            out[(m.match_id, pid)] = z
    return out


def _preds(matches, params, speaks):
    _, preds = run_elo(matches, params, speaks=speaks)
    return {p.match.match_id: p.expected for p in preds}


TARGET = 6


def test_own_speaks_cannot_move_own_forecast():
    matches = _stream()
    base = _preds(matches, LOUD, _speaks(matches))
    bumped = _preds(matches, LOUD, _speaks(matches, bump_match=TARGET, bump=25.0))

    assert base[TARGET] == bumped[TARGET], (
        f"round {TARGET}'s own speaker points changed its own forecast: "
        f"{base[TARGET]!r} -> {bumped[TARGET]!r}. That is leakage."
    )


def test_own_speaks_do_move_later_forecasts():
    """The other half of the guard: the signal must actually be connected.

    Without this, deleting the speaks fusion entirely would leave the leakage
    test above passing, and a green suite would mean nothing.
    """
    matches = _stream()
    base = _preds(matches, LOUD, _speaks(matches))
    bumped = _preds(matches, LOUD, _speaks(matches, bump_match=TARGET, bump=25.0))

    later = [mid for mid in base if mid > TARGET]
    assert later, "fixture must contain rounds after the perturbed one"
    assert any(base[mid] != bumped[mid] for mid in later), (
        "perturbing a round's speaker points changed nothing downstream, so the "
        "speaks signal is not wired into the engine at all and the leakage test "
        "above is vacuous"
    )


def test_no_round_is_influenced_by_any_later_speaks():
    """Sweep it: perturbing round k must leave every forecast up to k untouched."""
    matches = _stream()
    base = _preds(matches, LOUD, _speaks(matches))
    for k in [m.match_id for m in matches]:
        got = _preds(matches, LOUD, _speaks(matches, bump_match=k, bump=-18.0))
        for mid, value in base.items():
            if mid <= k:
                assert value == got[mid], (
                    f"perturbing round {k} moved the forecast for round {mid}, "
                    f"which is at or before it"
                )


def test_margin_weight_uses_speaks_only_to_credit_not_to_forecast():
    """``margin_z`` is this round's own speaker margin.

    It legitimately enters the UPDATE - how much the result was worth - and must
    stay out of the forecast the evaluator scores. Changing it must therefore
    leave this round's prediction alone and change the next one's.
    """
    matches = _stream()
    with_margin = [dataclasses.replace(m, margin_z=1.5) for m in matches]
    flipped = [dataclasses.replace(m, margin_z=-1.5 if m.match_id == TARGET else 1.5)
               for m in matches]

    a = _preds(with_margin, LOUD, _speaks(matches))
    b = _preds(flipped, LOUD, _speaks(matches))

    assert a[TARGET] == b[TARGET], (
        "this round's speaker-point margin moved its own forecast"
    )
    later = [mid for mid in a if mid > TARGET]
    assert any(a[mid] != b[mid] for mid in later), (
        "the speaker-point margin is not reaching the update at all"
    )


def test_leak_is_detectable_by_this_test():
    """Prove the guard has teeth by leaking on purpose.

    ``speak_in_update`` is not the leak - it is measured and off for other
    reasons. A real leak is the forecast reading the CURRENT round's scores, so
    that is constructed here directly: predict from a rating that has already
    absorbed this round's speaks. If the assertions above cannot catch this, they
    cannot catch anything.
    """
    matches = _stream()
    speaks_a = _speaks(matches)
    speaks_b = _speaks(matches, bump_match=TARGET, bump=25.0)

    def leaky(speaks):
        """A forecast that has seen the round it is forecasting."""
        out = {}
        for m in matches:
            # The leak: fold this round's own z straight into the expectation.
            own = sum(speaks[(m.match_id, p)] for p in m.gov) / len(m.gov)
            opp = sum(speaks[(m.match_id, p)] for p in m.opp) / len(m.opp)
            out[m.match_id] = 1.0 / (1.0 + 10.0 ** (-(own - opp)))
        return out

    a, b = leaky(speaks_a), leaky(speaks_b)
    assert a[TARGET] != b[TARGET], (
        "the deliberately leaky forecast did not respond to the perturbation, so "
        "this test is not exercising what it claims to"
    )
    # And the response must be LARGE, not a rounding artefact - otherwise a guard
    # built on exact equality is relying on floating-point residue to notice.
    assert abs(a[TARGET] - b[TARGET]) > 0.05, (
        f"a blatant leak moved the forecast by only {abs(a[TARGET]-b[TARGET]):.2e}; "
        f"the fixture is cancelling the perturbation instead of exposing it"
    )


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-v"]))
