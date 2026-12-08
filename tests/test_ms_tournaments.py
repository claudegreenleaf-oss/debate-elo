"""Middle-school tournaments get their own list (roadmap 1.27).

Unit tests for the pure classification function, then an end-to-end pass
(clean -> publish, which now includes publish_ms) checking that an MS-only
tournament's people never reach the main leaderboard, a mixed tournament
keeps its high-school event in the main pool while its middle-school event
moves to the separate pass, and a career spanning both levels is split
cleanly rather than counted twice or dropped.
"""
from __future__ import annotations

import pytest

from npdl_elo import bundle, db, publish
from npdl_elo.ratings import EloParams
from tests.test_school_program import add_tournament, rounds


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "p.sqlite")
    yield c
    c.close()


# --- tournament_level(), pure function --------------------------------------

@pytest.mark.parametrize("name,divisions,want", [
    ("NYCUDL Middle School State Championship", ["novice", "open"], "ms"),
    ("CHSSA Middle School State Championship", ["open"], "ms"),
    ("Claremont Wolfcub Middle School Tournament", [], "ms"),
    ("NYCUDL MS Debate Tournament 1", ["novice"], "ms"),
    ("Lincoln Junior High Invitational", ["open"], "ms"),
    ("Springfield 6th Grade Classic", ["open"], "ms"),
    # explicit dual mention in the NAME -> mixed regardless of events
    ("CSU Fullerton High School Middle School Invitational", ["open"], "mixed"),
    ("2021 NYCUDL HS AND MS 4", ["novice", "open"], "mixed"),
    # no name signal, but an embedded middle-division event alongside a real
    # high-school one -> mixed (Stanford / NYSDCA shape from the README)
    ("Stanford Invitational", ["novice", "jv", "open", "middle"], "mixed"),
    # no name signal, every event is middle -> ms
    ("Some Untitled Tournament", ["middle"], "ms"),
    # ordinary high-school tournament
    ("Cal Parli Invitational", ["novice", "jv", "open"], "hs"),
    ("Cal Parli Invitational", [], "hs"),
    # a venue mention is a known false-positive risk, not something this
    # function is expected to see through - documented in publish.py and
    # site/README.md rather than silently "fixed" by a guess.
])
def test_tournament_level_classification(name, divisions, want):
    assert publish.tournament_level(name, divisions) == want


def test_a_name_naming_both_levels_is_mixed_even_with_no_middle_event():
    assert publish.tournament_level(
        "OCSL Spring High School and Middle School Tournament", ["open"]
    ) == "mixed"


# --- classify_tournament_levels(), against a small database -----------------

def test_classify_tournament_levels_stores_one_value_per_tournament(conn):
    add_tournament(conn, 1, "NYCUDL Middle School State Championship",
                   2024, "novice", "2024-10-01")
    add_tournament(conn, 2, "Cal Parli Invitational", 2024, "open", "2024-10-01")
    rounds(conn, 1, [1, 2], [3, 4], "Acme MS", "Rival MS")
    rounds(conn, 2, [5, 6], [7, 8], "Acme", "Rival")
    conn.commit()
    levels = publish.classify_tournament_levels(conn)
    assert levels == {1: "ms", 2: "hs"}


# --- end to end: clean() + publish() (which now runs publish_ms too) -------

@pytest.fixture()
def mixed_and_ms_scenario(conn):
    """Tournament 1: pure middle-school, Acme vs Rival.
    Tournament 2: ordinary high school, Acme vs Rival.

    Persons 1 and 3 debate in BOTH tournaments - a career that came up
    through middle school and now also debates high school - which is also
    what keeps the who-played-whom graph connected (otherwise the two
    tournaments would be separate islands and publish._drop_disconnected_
    pockets would remove one of them before this feature ever saw it).
    Persons 2 and 4 exist ONLY in the middle-school tournament; 10 and 11
    only in the high-school one.
    """
    add_tournament(conn, 1, "NYCUDL Middle School State Championship",
                   2024, "novice", "2024-10-01")
    rounds(conn, 1, [1, 2], [3, 4], "Acme", "Rival", n=5)

    add_tournament(conn, 2, "Cal Parli Invitational", 2024, "open", "2024-10-02")
    rounds(conn, 2, [1, 10], [3, 11], "Acme", "Rival", n=5)

    conn.commit()
    clean_stats = publish.clean(conn)
    facts = publish.publish(conn, EloParams())
    return {**clean_stats, **facts}


def test_ms_only_tournament_matches_are_excluded_from_the_main_pool(
        conn, mixed_and_ms_scenario):
    facts = mixed_and_ms_scenario
    assert facts["ms_only_tournaments"] == 1
    assert facts["ms_only_matches"] == 5
    # Persons 2 and 4 exist only in the middle-school tournament - absent
    # from the main leaderboard entirely, present in the separate one.
    assert conn.execute(
        "SELECT COUNT(*) FROM debater_ratings WHERE person_id IN (2,4)"
    ).fetchone()[0] == 0
    for pid in (2, 4):
        assert conn.execute(
            "SELECT rounds FROM ms_debater_ratings WHERE person_id=?", (pid,)
        ).fetchone()[0] == 5


def test_a_career_spanning_both_levels_keeps_only_hs_rounds_on_the_main_list(
        conn, mixed_and_ms_scenario):
    # Persons 1 and 3 played 5 middle-school rounds and 5 high-school rounds
    # each. The main list must show only the 5 high-school ones.
    for pid in (1, 3):
        main_rounds = conn.execute(
            "SELECT rounds FROM debater_ratings WHERE person_id=?", (pid,)
        ).fetchone()[0]
        assert main_rounds == 5, (
            f"expected person {pid}'s main-list rounds to be their 5 "
            f"high-school rounds only, got {main_rounds}")
        ms_rounds = conn.execute(
            "SELECT rounds FROM ms_debater_ratings WHERE person_id=?", (pid,)
        ).fetchone()[0]
        assert ms_rounds == 5, (
            f"expected person {pid}'s middle-school rounds counted "
            f"separately, got {ms_rounds}")


def test_ms_debaters_are_rated_on_their_own_scale_not_mixed_into_the_main_one(
        conn, mixed_and_ms_scenario):
    # Persons 2 and 4 (middle-school only) must not appear on the main
    # leaderboard at all, but must have a real, distinct rating in the
    # separate table.
    assert conn.execute(
        "SELECT COUNT(*) FROM debater_ratings WHERE person_id IN (2,4)"
    ).fetchone()[0] == 0
    ms_ratings = dict(conn.execute(
        "SELECT person_id, elo FROM ms_debater_ratings WHERE person_id IN (1,2,3,4)"))
    assert set(ms_ratings) == {1, 2, 3, 4}
    assert len(set(ms_ratings.values())) > 1, "not everyone should land on an identical rating"


def test_bundle_ships_the_ms_pool_as_its_own_key(conn, mixed_and_ms_scenario):
    b = bundle.build(conn, EloParams())
    assert "ms" in b
    ms_ids = {r[0] for r in b["ms"]["debaters"]["rows"]}
    assert {1, 2, 3, 4} <= ms_ids, "everyone who played the middle-school rounds is rated there"
    main_ids = {r[0] for r in b["debaters"]["rows"]}
    assert 2 not in main_ids and 4 not in main_ids
    assert 1 in main_ids and 3 in main_ids, "their high-school rounds still rate them normally"
    ms_tourn_ids = {r[0] for r in b["ms"]["tournaments"]["rows"]}
    assert 1 in ms_tourn_ids
    assert 2 not in ms_tourn_ids, "the ordinary high-school tournament is not middle-school"
