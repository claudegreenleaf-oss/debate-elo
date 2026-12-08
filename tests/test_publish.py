"""Cleaning pass and the materialised, queryable layer."""
from __future__ import annotations

import ast
import math
import pathlib
import random

import pytest

from npdl_elo import bundle, db, enrich, publish, report
from npdl_elo.ratings import BASE_RATING, EloParams, Match, load_matches, run_elo


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "p.sqlite")
    yield c
    c.close()


def add_tournament(conn, tourn_id, name, season=2024, start="2024-10-01"):
    conn.execute("INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id, name, "w", start, season, "C", "CA", "src"))
    conn.execute("INSERT OR REPLACE INTO events VALUES (?,?,?,?,?,?,?)",
                 (tourn_id * 10, tourn_id, "Open Parli", "PAR", "cat", "open", "parli"))
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (tourn_id * 100, tourn_id * 10, tourn_id, "1", "prelim", start, 1, 0))


def add_match(conn, tourn_id, match_id, gov_people, opp_people, gov_score=1.0,
              school="Nueva"):
    for entry, people in ((match_id * 2, gov_people), (match_id * 2 + 1, opp_people)):
        conn.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                     (entry, tourn_id, tourn_id * 10, f"{school} XY", "A & B", school))
        for pid in people:
            conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name)"
                         " VALUES (?,?)", (pid, f"Name{pid}"))
            conn.execute("INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (entry, pid))
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (?,?,?,?,1,?,?,?,?,1,?,?)",
        (match_id, tourn_id * 100, tourn_id * 10, tourn_id, match_id * 2,
         match_id * 2 + 1, gov_score, 1 - gov_score, gov_score, f"k{match_id:04d}"),
    )


def add_elim_round(conn, tourn_id, round_id, label, seq):
    conn.execute("INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                 (round_id, tourn_id * 10, tourn_id, label, "elim",
                  "2024-10-02", seq, 1))


def move_match_to_round(conn, match_id, round_id):
    conn.execute("UPDATE matches SET round_id=? WHERE match_id=?",
                 (round_id, match_id))


def populated(conn):
    add_tournament(conn, 1, "Cal Parli Invitational")
    for i in range(1, 12):
        add_match(conn, 1, i, [1, 2], [3, 4], gov_score=1.0 if i % 2 else 0.0)
    conn.commit()


# --- cleaning ----------------------------------------------------------------

def test_practice_tournaments_are_removed(conn):
    populated(conn)
    add_tournament(conn, 2, "Test Tournament DO NOT USE")
    add_match(conn, 2, 500, [7, 8], [9, 10])
    conn.commit()
    stats = publish.clean(conn)
    assert stats["junk_tournaments_removed"] == 1
    names = [r[0] for r in conn.execute("SELECT name FROM tournaments")]
    assert names == ["Cal Parli Invitational"]


def test_real_tournaments_survive_cleaning(conn):
    populated(conn)
    publish.clean(conn)
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 11


def test_junk_tournament_matches_are_removed_too(conn):
    populated(conn)
    add_tournament(conn, 2, "Practice Scrimmage")
    add_match(conn, 2, 500, [7, 8], [9, 10])
    conn.commit()
    publish.clean(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM matches WHERE tourn_id=2").fetchone()[0] == 0


def test_a_league_joined_by_one_shared_debater_is_dropped(conn):
    """A forged identity link must not carry a self-contained league in."""
    populated(conn)
    add_tournament(conn, 2, "Stanford Invitational")
    add_match(conn, 2, 300, [1, 2], [5, 6])             # shares two with tournament 1
    add_tournament(conn, 3, "Eastview Invitational")
    add_tournament(conn, 4, "2nd Eastview Invitational")
    for tid, mid in ((3, 400), (4, 401)):
        add_match(conn, tid, mid, [1, 20], [21, 22])    # only debater 1 is shared
    conn.commit()
    stats = publish.clean(conn)
    assert stats["weakly_attached_tournaments_removed"] == 2
    names = {r[0] for r in conn.execute("SELECT name FROM tournaments")}
    assert names == {"Cal Parli Invitational", "Stanford Invitational"}
    people = {r[0] for r in conn.execute("SELECT person_id FROM debaters")}
    assert 1 in people and not people & {20, 21, 22}


def test_tournaments_with_no_identified_debaters_are_not_weakly_attached(conn):
    populated(conn)
    add_tournament(conn, 2, "CFL Super Debate 1")
    add_match(conn, 2, 300, [], [])
    conn.commit()
    assert publish.clean(conn)["weakly_attached_tournaments_removed"] == 0


def test_empty_tournaments_are_dropped(conn):
    populated(conn)
    add_tournament(conn, 3, "Cancelled Invitational")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["empty_tournaments_removed"] == 1


def test_school_whitespace_is_normalised(conn):
    # The mangled spelling must not survive as a school of its own. It used to
    # be enough to assert the tidied "Nueva School"; the variant collapse now
    # also folds that onto the directory's own label for the school, so the
    # contract is that every entry ends up under ONE name with no stray spacing.
    populated(conn)
    conn.execute("UPDATE entries SET school='  Nueva   School  ' WHERE entry_id=2")
    conn.commit()
    publish.clean(conn)
    schools = {r[0] for r in conn.execute(
        "SELECT DISTINCT school FROM entries WHERE school IS NOT NULL")}
    assert len(schools) == 1, schools
    only = schools.pop()
    assert only == only.strip() and "  " not in only


def test_entry_codes_are_not_schools(conn):
    # Tournaments that anonymise their field put the entry code in the school
    # field, so the page showed schools called "AN", "AG", "AB" - 135 of them
    # across 2,210 debaters, and canonicalise then matched each to whichever
    # real school started with those letters.
    populated(conn)
    conn.execute("UPDATE entries SET school='AB' WHERE entry_id=2")
    conn.execute("UPDATE debaters SET school='AB' WHERE person_id=1")
    conn.execute("UPDATE debaters SET school='B' WHERE person_id=2")
    conn.commit()
    conn.execute("UPDATE debaters SET display_name='Neel Chatterjee (AF)'"
                 " WHERE person_id=3")
    conn.execute("UPDATE debaters SET display_name='Anusha Chatterjee (Aragon)'"
                 " WHERE person_id=4")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["school_entry_codes_quarantined"] >= 2
    for table in ("entries", "debaters"):
        assert conn.execute(
            f"SELECT COUNT(*) FROM {table} WHERE school IN ('AB','B')"
        ).fetchone()[0] == 0
    # The code is also in the NAME, which is what the page prints. Clearing the
    # school column alone left "Neel Chatterjee (AF)" on 2,442 profiles.
    # The code goes; the school of the surviving entries takes its place.
    assert conn.execute(
        "SELECT display_name FROM debaters WHERE person_id=3").fetchone()[0] \
        == "Neel Chatterjee (Nueva)"
    # A real school decoration is not a code and must survive.
    assert conn.execute(
        "SELECT display_name FROM debaters WHERE person_id=4").fetchone()[0] \
        == "Anusha Chatterjee (Aragon)"


def test_a_pocket_that_never_met_the_circuit_is_dropped(conn):
    """A league that plays only itself is not on this league's scale.

    23,511 of 25,419 debaters hang off one component; the other 1,908 sit in 49
    islands - college parli at Northeastern and Vassar, the KC Parliamentary
    Debate League, a NYC urban league, a summer institute. Some of them really
    are parliamentary debate; none of them are THIS pool.
    """
    populated(conn)                       # tournament 1: people 1-4, all connected
    # The island shares the tournament, so the tournament-level cut cannot
    # see it; only the person graph can.
    for mid in (600, 601, 602):
        add_match(conn, 1, mid, [90, 91], [92, 93])
    conn.commit()
    stats = publish.clean(conn)
    assert stats["disconnected_people_removed"] == 4, stats
    assert stats["disconnected_pockets"] == 1
    left = {r[0] for r in conn.execute("SELECT person_id FROM debaters")}
    assert left == {1, 2, 3, 4}, left
    # Their matches go with them, or the tournament renders "0 debaters, N debates".
    assert conn.execute(
        "SELECT COUNT(*) FROM matches WHERE match_id >= 600").fetchone()[0] == 0
    # And the main pool is untouched.
    assert conn.execute(
        "SELECT COUNT(*) FROM matches WHERE tourn_id=1").fetchone()[0] == 11


def test_a_whole_island_tournament_is_dropped(conn):
    """A league that plays only itself, as its own tournament."""
    populated(conn)
    add_tournament(conn, 2, "Island League", season=2024, start="2024-11-01")
    for mid in (600, 601, 602):
        add_match(conn, 2, mid, [90, 91], [92, 93], school="Island")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["weakly_attached_tournaments_removed"] == 1, stats
    left = {r[0] for r in conn.execute("SELECT person_id FROM debaters")}
    assert left == {1, 2, 3, 4}, left
    assert conn.execute(
        "SELECT COUNT(*) FROM matches WHERE tourn_id=2").fetchone()[0] == 0


def test_a_connected_pool_is_left_alone(conn):
    """One person crossing over is enough to make it one pool."""
    populated(conn)
    add_tournament(conn, 2, "Crossover", season=2024, start="2024-11-01")
    add_match(conn, 2, 700, [1, 90], [91, 92], school="Island")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["disconnected_people_removed"] == 0, stats


def test_a_partnership_is_never_split_by_the_cut(conn):
    """Partnering with someone is a link to the pool, the same as facing them.

    Without an edge on the shared entry the boundary can run through a
    partnership: the island partner is removed, their entry's matches go with
    them, and the debater who stayed silently loses rounds they really debated.
    Three entries in the live archive were in exactly that position.
    """
    populated(conn)                        # people 1-4 are the main pool
    add_match(conn, 1, 12, [1, 2], [3, 4], school="Menlo")
    add_tournament(conn, 2, "Island League", season=2024, start="2024-11-01")
    # Person 1 (main pool) partners person 90, who otherwise only plays here.
    # The league's schools are the pool's own, so the tournament-level cut
    # keeps it; what is under test is the person-level cut that follows.
    add_match(conn, 2, 800, [1, 90], [91, 92], school="Nueva")
    add_match(conn, 2, 801, [90, 93], [91, 92], school="Menlo")
    conn.commit()
    before = conn.execute(
        "SELECT COUNT(*) FROM entry_debaters WHERE person_id=1").fetchone()[0]
    publish.clean(conn)
    kept = {r[0] for r in conn.execute("SELECT person_id FROM debaters")}
    assert 1 in kept, "the main-pool debater must survive"
    assert 90 in kept, "their partner is attached to the pool through them"
    assert conn.execute(
        "SELECT COUNT(*) FROM entry_debaters WHERE person_id=1"
    ).fetchone()[0] == before, "the retained debater kept every entry"


def test_an_entry_code_is_not_a_debater(conn):
    """"Harvard DH" is an entry, not a person called DH.

    150 of these were rated and 92 reached the site - "DH" at Harvard on 1767,
    "FWM" whose letters are the surnames Farraj, Wang and one more. They cost
    more than their own row: partner credit is split with them, so the debater
    who actually competed is paid half.
    """
    populated(conn)
    conn.execute("UPDATE debaters SET display_name='DH' WHERE person_id=1")
    conn.execute("UPDATE debaters SET display_name='FWM (Q300)' WHERE person_id=2")
    # A real name that merely starts with capitals, and initials WITH a surname,
    # both stay. The rule is the whole name being capitals, not looking initial-ish.
    conn.execute("UPDATE debaters SET display_name='AJ Patel' WHERE person_id=3")
    conn.execute("UPDATE debaters SET display_name='Bo Li' WHERE person_id=4")
    conn.commit()
    publish.clean(conn)
    left = {r[0] for r in conn.execute(
        "SELECT display_name FROM debaters WHERE display_name IS NOT NULL")}
    assert "DH" not in left and "FWM (Q300)" not in left, left
    assert {n.split(" (")[0] for n in left} >= {"AJ Patel", "Bo Li"}, left
    # Unlinked from their entries too, or they would still be rated.
    assert conn.execute(
        "SELECT COUNT(*) FROM entry_debaters WHERE person_id IN (1,2)"
    ).fetchone()[0] == 0


def test_a_truncated_entry_code_is_not_a_school(conn):
    """Ingest stores the entry code with its last surname chopped off.

    Code "AK Hoang & Chen" arrives as school "AK Hoang &". The existing
    catch-all only matched a spaced ampersand with something after it, so these
    went straight through onto the page: 83 of them became programmes in the
    schools table with 98 open-division careers filed under "Oaks Christian
    Baird &", "SD Liu &", "Kefer &" and the like.
    """
    populated(conn)
    conn.execute("UPDATE entries SET school='AK Hoang &' WHERE entry_id=1")
    conn.execute("UPDATE debaters SET school='Oaks Christian Baird &'"
                 " WHERE person_id=1")
    conn.execute("UPDATE debaters SET school='Kefer &' WHERE person_id=2")
    # The trailing ampersand is the tell, and it is the only thing this rule
    # adds. An ampersand inside a real name survives - note it has to be an
    # unspaced one, because a SPACED ampersand is an entry label under the rule
    # this sits next to, which predates it.
    conn.execute("UPDATE debaters SET school='A&M Consolidated'"
                 " WHERE person_id=3")
    conn.execute("UPDATE entries SET school='A&M Consolidated'"
                 " WHERE entry_id % 2 = 1")
    conn.commit()
    publish.clean(conn)
    for table in ("entries", "debaters"):
        left = [r[0] for r in conn.execute(
            f"SELECT DISTINCT school FROM {table} WHERE school IS NOT NULL")
            if r[0].rstrip().endswith("&")]
        assert left == [], f"{table} still files people under {left}"
    assert conn.execute(
        "SELECT school FROM debaters WHERE person_id=3").fetchone()[0] \
        == "A&M Consolidated"


def test_school_variants_collapse_onto_one_name(conn):
    # "Evergreen" and "Evergreen Valley" are one school, and no amount of
    # punctuation folding gets there - it takes the NPDL directory.
    populated(conn)
    conn.execute("UPDATE entries SET school='Evergreen' WHERE entry_id=2")
    conn.execute("UPDATE entries SET school='Evergreen Valley' WHERE entry_id=3")
    conn.commit()
    publish.clean(conn)
    schools = {r[0] for r in conn.execute(
        "SELECT DISTINCT school FROM entries WHERE school LIKE 'Evergreen%'")}
    assert len(schools) == 1, schools


def test_blank_schools_become_null(conn):
    populated(conn)
    conn.execute("UPDATE entries SET school='   ' WHERE entry_id=2")
    conn.commit()
    publish.clean(conn)
    assert conn.execute(
        "SELECT COUNT(*) FROM entries WHERE school=''").fetchone()[0] == 0


def test_impossible_speaker_points_removed(conn):
    populated(conn)
    conn.execute("INSERT INTO ballots VALUES (1,1,2,900,'J',1,1)")
    conn.execute("INSERT INTO speaker_points VALUES (1,1,-4.0)")
    conn.execute("INSERT INTO speaker_points VALUES (1,2,850.0)")
    conn.execute("INSERT INTO speaker_points VALUES (1,3,28.0)")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["impossible_speaks_removed"] == 2
    assert conn.execute("SELECT COUNT(*) FROM speaker_points").fetchone()[0] == 1


def test_cleaning_is_idempotent(conn):
    populated(conn)
    publish.clean(conn)
    before = conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0]
    second = publish.clean(conn)
    assert conn.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == before
    assert second["junk_tournaments_removed"] == 0


# --- materialisation ---------------------------------------------------------

def test_publish_materialises_ratings(conn):
    populated(conn)
    facts = publish.publish(conn, EloParams())
    assert facts["debaters"] == 4
    rows = conn.execute("SELECT * FROM debater_ratings ORDER BY elo DESC").fetchall()
    assert len(rows) == 4
    assert all(r["rounds"] == 11 for r in rows)


def test_ratings_are_queryable_by_sql(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute(
        "SELECT name, elo FROM v_debaters ORDER BY elo DESC LIMIT 1").fetchone()
    assert row["name"] is not None and row["elo"] is not None


def test_match_view_names_the_winner(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    winners = {r["winner"] for r in conn.execute("SELECT winner FROM v_matches")}
    assert winners <= {"GOV", "OPP", "SPLIT"}
    assert "GOV" in winners and "OPP" in winners


def test_debater_rounds_view_covers_both_sides(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    n = conn.execute(
        "SELECT COUNT(*) FROM v_debater_rounds WHERE person_id=1").fetchone()[0]
    assert n == 11
    sides = {r[0] for r in conn.execute("SELECT DISTINCT side FROM v_debater_rounds")}
    assert sides == {"GOV", "OPP"}


def test_partnerships_are_materialised(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM partnerships").fetchone()
    assert row["rounds"] == 11
    assert row["person_a"] < row["person_b"]


def test_school_view_aggregates(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM v_schools").fetchone()
    assert row["debaters"] == 4
    assert row["rounds"] == 44


def test_tournament_view_counts_matches(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM v_tournaments").fetchone()
    assert row["matches"] == 11
    assert row["debaters"] == 4


def test_data_quality_table_written(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    facts = dict(conn.execute("SELECT check_name, value FROM data_quality").fetchall())
    assert facts["matches"] == "11"
    assert "gov_win_rate" in facts


def test_publish_is_repeatable(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    publish.publish(conn, EloParams())
    assert conn.execute("SELECT COUNT(*) FROM debater_ratings").fetchone()[0] == 4


def test_uncertain_names_are_flagged(conn):
    populated(conn)
    conn.execute("UPDATE debaters SET display_name='Liu/Chen? #1' WHERE person_id=1")
    conn.commit()
    publish.publish(conn, EloParams())
    row = conn.execute(
        "SELECT name_certain FROM debater_ratings WHERE person_id=1").fetchone()
    assert row["name_certain"] == 0


# --- the numbers have to agree with each other -------------------------------
#
# Every bug this file guards against shipped: a rating above its own peak, a
# strength of schedule built from opponents' final ratings, a speaker-point
# count that was not the denominator of the average beside it. None of them is
# a crash - each is two published numbers contradicting each other.

def test_rating_never_exceeds_its_own_peak(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    assert conn.execute("SELECT COUNT(*) FROM debater_ratings"
                        " WHERE elo > peak_elo + 0.051").fetchone()[0] == 0


def test_win_pct_reproduces_from_wins_and_rounds(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    for r in conn.execute("SELECT wins, rounds, win_pct FROM debater_ratings"):
        # The only slack allowed is the rounding of the stored wins.
        assert abs(r["win_pct"] - 100 * r["wins"] / r["rounds"]) <= 0.5 / r["rounds"] + 0.051


def test_season_rounds_and_wins_sum_to_the_career(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    rows = conn.execute("""
        SELECT d.rounds, d.wins, s.r, s.w FROM debater_ratings d
        JOIN (SELECT person_id, SUM(rounds) r, SUM(wins) w
              FROM season_ratings GROUP BY person_id) s USING (person_id)""")
    seen = 0
    for r in rows:
        seen += 1
        assert r["rounds"] == r["r"]
        assert abs(r["wins"] - r["w"]) < 0.05
    assert seen == 4


def test_last_season_closes_on_the_published_rating(conn):
    """The regression that lifted graduated debaters above their own peak was
    only visible as this disagreeing."""
    populated(conn)
    publish.publish(conn, EloParams())
    rows = conn.execute("""
        SELECT s.elo AS season_elo, d.elo FROM season_ratings s
        JOIN debater_ratings d ON d.person_id = s.person_id
                              AND d.last_season = s.season""").fetchall()
    assert rows
    assert all(abs(r["season_elo"] - r["elo"]) < 0.051 for r in rows)


def test_season_ranks_are_dense(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    for season, n, hi in conn.execute(
        "SELECT season, COUNT(*), MAX(rank) FROM season_ratings GROUP BY season"
    ):
        assert n == hi


def test_every_run_elo_call_passes_the_full_parameter_set():
    """A parameter that sits in elo_params.json but never reaches the engine is
    inert, and that has shipped twice - once for the league term, once for the
    speaker fusion. A missing keyword is the whole failure mode."""
    seen = 0
    for module in (publish, report, bundle):
        tree = ast.parse(pathlib.Path(module.__file__).read_text())
        calls = [n for n in ast.walk(tree)
                 if isinstance(n, ast.Call)
                 and getattr(n.func, "id", None) == "run_elo"]
        seen += len(calls)
        for call in calls:
            passed = {k.arg for k in call.keywords}
            missing = {"speaks", "schools", "leagues"} - passed
            assert not missing, (
                f"{module.__name__}:{call.lineno} run_elo missing {sorted(missing)}")
    assert seen, "no run_elo call sites found at all - has the engine moved?"


# --- prelim / elim split -----------------------------------------------------

def test_bundle_depends_on_the_engine_emitting_its_own_round_records(conn):
    """bundle.py reads enrich.replay's rows positionally, and that is only safe
    because the engine emits a RoundRecord per debater per round: index 14 is
    the match id, and 9/10 are DISPLAY ratings rather than the raw ones.

    Reverting run_elo(record_rounds=True) would otherwise surface as an
    IndexError three modules away, or - worse - silently, with the shipped
    histories quietly going back to raw ratings and no longer matching the
    rating printed above them. This is the tripwire.
    """
    populated(conn)
    publish.publish(conn, EloParams())
    replay = enrich.replay(conn, EloParams())

    rows = next(iter(replay["history"].values()))
    assert len(rows[0]) > bundle.REPLAY_MATCH_ID, (
        f"replay row has {len(rows[0])} fields; bundle.py needs a match id at"
        f" index {bundle.REPLAY_MATCH_ID}, from ratings.RoundRecord.match_id")

    real = {m.match_id for m in load_matches(conn)}
    seen = {r[bundle.REPLAY_MATCH_ID] for rs in replay["history"].values()
            for r in rs}
    assert seen <= real, "row[14] is not a match id"

    # Rows 9/10 must be the display rating, not the raw one: a debater's last
    # round has to land exactly on what the leaderboard publishes. The fixture
    # is one season, so no between-season carry complicates the sum.
    published = dict(conn.execute("SELECT person_id, elo FROM debater_ratings"))
    for pid, rs in replay["history"].items():
        last = rs[-1]
        assert (last[bundle.REPLAY_BEFORE] + last[bundle.REPLAY_DELTA]
                == pytest.approx(published[pid], abs=0.11)), (
            "replay rows 9/10 are not display ratings - the history would not"
            " reconcile with the published rating")

    # And the guard fires with an explanation rather than an IndexError.
    with pytest.raises(RuntimeError, match="record_rounds"):
        bundle._check_replay_contract({"history": {1: [[0] * 14]}})


def test_break_label_rounds_partial_breaks_up():
    assert publish.break_label(1) == "final"
    assert publish.break_label(2) == "semis"
    assert publish.break_label(4) == "quarters"
    assert publish.break_label(8) == "octos"
    assert publish.break_label(16) == "double octos"
    assert publish.break_label(32) == "triple octos"
    # Partial breaks are the norm, not an anomaly: three rooms is a quarterfinal
    # with one bye in it, seven is an octofinal.
    assert publish.break_label(3) == "quarters"
    assert publish.break_label(7) == "octos"
    assert publish.break_label(0) is None
    assert publish.break_label(None) is None


def test_prelim_and_elim_records_sum_to_the_whole(conn):
    populated(conn)
    add_elim_round(conn, 1, 1001, "Semifinals", 12)
    add_match(conn, 1, 20, [1, 2], [3, 4], gov_score=1.0)
    add_match(conn, 1, 21, [1, 2], [3, 4], gov_score=1.0)
    move_match_to_round(conn, 20, 1001)
    move_match_to_round(conn, 21, 1001)
    conn.commit()
    publish.publish(conn, EloParams())
    for r in conn.execute("SELECT * FROM debater_ratings"):
        assert abs(r["prelim_w"] + r["elim_w"] - r["wins"]) < 0.021
        assert abs(r["prelim_w"] + r["prelim_l"] + r["elim_w"] + r["elim_l"]
                   - r["rounds"]) < 0.041
        assert r["elim_w"] + r["elim_l"] == pytest.approx(2.0, abs=0.01)


def test_best_break_is_the_deepest_round_reached(conn):
    populated(conn)
    add_elim_round(conn, 1, 1001, "Semifinals", 12)   # two rooms -> semis
    add_elim_round(conn, 1, 1002, "Finals", 13)       # one room  -> final
    add_match(conn, 1, 20, [1, 2], [3, 4], gov_score=1.0)
    add_match(conn, 1, 21, [5, 6], [7, 8], gov_score=1.0)
    add_match(conn, 1, 22, [1, 2], [5, 6], gov_score=1.0)
    move_match_to_round(conn, 20, 1001)
    move_match_to_round(conn, 21, 1001)
    move_match_to_round(conn, 22, 1002)
    conn.commit()
    publish.publish(conn, EloParams())
    breaks = dict(conn.execute(
        "SELECT person_id, best_break FROM debater_ratings"))
    assert breaks[1] == "final"      # played the one-room round
    assert breaks[3] == "semis"      # lost in the two-room round
    assert breaks[7] == "semis"


def test_debaters_with_no_elim_have_no_break(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    rows = conn.execute("SELECT best_break, elim_w, elim_l FROM debater_ratings")
    for r in rows:
        assert r["best_break"] is None
        assert r["elim_w"] == 0 and r["elim_l"] == 0


# --- strength of schedule ----------------------------------------------------

def test_sos_is_measured_before_the_round_not_after(conn):
    """The published sos used to average each opponent's FINAL rating, which
    reads the future: a schedule looked hard because the people on it got good
    later. A debater whose only round is everybody's first round has faced
    nothing but the base rating, whatever those opponents did afterwards."""
    populated(conn)
    # match_id 0 sorts first, so this is the opening round of the database.
    add_match(conn, 1, 0, [5, 6], [1, 2], gov_score=0.0)
    conn.commit()
    publish.publish(conn, EloParams())
    rows = dict(conn.execute("SELECT person_id, sos FROM debater_ratings"))
    elos = dict(conn.execute("SELECT person_id, elo FROM debater_ratings"))
    assert rows[5] == pytest.approx(BASE_RATING, abs=0.05)
    # ...and the hindsight number would have been visibly different.
    assert abs((elos[1] + elos[2]) / 2 - BASE_RATING) > 5


def test_sos_matches_the_engines_own_accumulator(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    matches = load_matches(conn)
    state, _ = run_elo(matches, EloParams(), schools={}, leagues={}, speaks=None)
    engine = publish.strength_of_schedule(state)
    for r in conn.execute("SELECT person_id, sos FROM debater_ratings"):
        assert r["sos"] == pytest.approx(engine[r["person_id"]], abs=0.05)


# --- the error bar -----------------------------------------------------------

def _synthetic_matches(n_debaters=80, n_matches=1200, seed=7):
    """A league with real skill differences and a long tail of thin records."""
    rng = random.Random(seed)
    skill = {p: rng.gauss(0, 200) for p in range(1, n_debaters + 1)}
    # Half the field debates constantly, half turns up a handful of times.
    weights = [1.0 if p <= n_debaters // 2 else 0.12
               for p in range(1, n_debaters + 1)]
    people = list(range(1, n_debaters + 1))
    out = []
    for i in range(n_matches):
        a, b, c, d = rng.choices(people, weights=weights, k=4)
        if len({a, b, c, d}) < 4:
            continue
        edge = (skill[a] + skill[b]) / 2 - (skill[c] + skill[d]) / 2
        p = 1 / (1 + 10 ** (-edge / 400))
        out.append(Match(
            match_id=i, tourn_id=i // 60, event_id=i // 60, round_id=i // 6,
            season=2017 + i // 200, date=f"{2017 + i // 200}-11-0{i % 9 + 1}",
            division="open", is_elim=0, n_ballots=1, field_size=32,
            margin_z=None, judge_exp=0.0, judge_exp_format=0.0,
            gov_score=1.0 if rng.random() < p else 0.0,
            gov=(a, b), opp=(c, d), sort_key=f"k{i:05d}"))
    return out


def test_elo_se_is_measured_by_split_half():
    fit = publish.fit_elo_se(_synthetic_matches(), EloParams(),
                             schools={}, leagues={}, speaks=None,
                             seeds=2, min_bucket=5)
    assert fit is not None
    assert len(fit["points"]) >= 3
    assert all(p["se"] > 0 for p in fit["points"])
    # The fit has to track whatever was measured. Judged on the weighted
    # residual rather than point by point: a bucket of fifteen debaters carries
    # its own noise, and a smooth curve is not obliged to chase it.
    # The published curve is the population-scale error (see fit_elo_se).
    resid = sum(p["debaters"] * (publish.elo_se_for(fit, 2 * p["rounds"])
                                 - p["se_pop_scale"]) ** 2 for p in fit["points"])
    weight = sum(p["debaters"] for p in fit["points"])
    mean_se = sum(p["debaters"] * p["se_pop_scale"] for p in fit["points"]) / weight
    assert (resid / weight) ** 0.5 < 0.25 * mean_se
    # No systematic gap between the two halves: that would be a bug in the
    # split rather than an uncertainty in the rating.
    assert all(abs(p["bias"]) < p["se"] for p in fit["points"])


def test_se_and_reliability_are_one_measurement_in_two_units():
    """The absolute half-to-half spread is not a different quantity from the
    reliability, and mistaking the two is how an error bar ends up inverted.

    ``se_abs`` uses each bucket's OWN spread, so it grows with experience
    simply because experienced debaters occupy a wider range of ratings.
    ``se`` uses the population's, which is the classical standard error of
    measurement and the one that belongs on a rating. The identity below is
    what makes them the same measurement.
    """
    fit = publish.fit_elo_se(_synthetic_matches(), EloParams(),
                             schools={}, leagues={}, speaks=None,
                             seeds=2, min_bucket=5)
    for p in fit["points"]:
        # Loose here only because these buckets hold a handful of debaters and
        # the identity is exact only when both halves have the same spread. On
        # the real database tools/verify_numbers.py holds it to three decimals.
        assert p["se"] == pytest.approx(
            p["sd_bucket"] * (1 - p["rho"]) ** 0.5, rel=0.2)
        assert p["se_pop_scale"] == pytest.approx(
            fit["sd_pop"] * (1 - p["rho"]) ** 0.5, abs=0.06)


def test_elo_se_falls_with_experience():
    """The published error bar is the standard error of measurement, which
    falls as reliability rises. The bucket's own split-half spread (kept in
    the points as "se") grows with experience instead, because experienced
    debaters occupy a wider band; shipping that one put a smaller bar beside
    a two-round debater than a forty-round one, which read as the opposite
    of what it meant."""
    fit = publish.fit_elo_se(_synthetic_matches(), EloParams(),
                             schools={}, leagues={}, speaks=None,
                             seeds=2, min_bucket=5)
    thin, thick = fit["points"][0], fit["points"][-1]
    assert thin["rounds"] < thick["rounds"]
    assert thick["rho"] > thin["rho"], "reliability must improve with evidence"
    assert publish.elo_rel_for(fit, 200) > publish.elo_rel_for(fit, 4)
    assert publish.elo_se_for(fit, 200) < publish.elo_se_for(fit, 4)


def test_elo_se_is_bounded_by_the_spread_of_the_ratings_themselves():
    """Never zero - no rating is measured perfectly - and never larger than the
    population it lives in, since that would mean the rating carries no signal
    at all."""
    fit = publish.fit_elo_se(_synthetic_matches(), EloParams(),
                             schools={}, leagues={}, speaks=None,
                             seeds=2, min_bucket=5)
    for rounds in (1, 3, 8, 40, 200, 1000):
        se = publish.elo_se_for(fit, rounds)
        assert 0 < se <= fit["sd_pop"]


def test_reliability_is_published_alongside_the_error_bar(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    cols = {r[1] for r in conn.execute("PRAGMA table_info(debater_ratings)")}
    assert "elo_rel" in cols
    for r in conn.execute("SELECT elo_se, elo_rel FROM debater_ratings"
                          " WHERE elo_rel IS NOT NULL"):
        assert 0 <= r["elo_rel"] <= 1


def test_elo_lcb_discounts_a_thin_record_by_a_calibrated_amount():
    fit = publish.fit_elo_se(_synthetic_matches(), EloParams(),
                             schools={}, leagues={}, speaks=None,
                             seeds=2, min_bucket=5)
    assert fit["lcb_c"] > 0
    # C is fitted to the measured curve, not picked. `lcb_r2` says how much of
    # that curve a single C actually explains, and it is published with the
    # number so nobody reads the discount as more precise than it is.
    assert fit["lcb_r2"] is not None
    thin = publish.elo_lcb_for(fit, 1800.0, 4)
    thick = publish.elo_lcb_for(fit, 1800.0, 200)
    assert thin < thick <= 1800.0
    assert publish.elo_lcb_for(fit, 1800.0, 0) is None
    assert publish.elo_lcb_for(None, 1800.0, 10) is None


def test_elo_lcb_never_ranks_a_shorter_record_higher(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    rows = conn.execute("SELECT elo, rounds, elo_lcb FROM debater_ratings"
                        " WHERE elo_lcb IS NOT NULL").fetchall()
    for r in rows:
        assert r["elo_lcb"] <= r["elo"]


def test_elo_se_is_never_extrapolated_past_what_was_measured():
    """A polynomial running off the end of its data is worse than no error bar."""
    fit = publish.fit_elo_se(_synthetic_matches(), EloParams(),
                             schools={}, leagues={}, speaks=None,
                             seeds=2, min_bucket=5)
    lo, hi = fit["se_lo"], fit["se_hi"]
    for rounds in (1, 2, 5, 20, 100, 5000):
        assert lo <= publish.elo_se_for(fit, rounds) <= hi
    assert publish.elo_se_for(fit, 0) is None
    assert publish.elo_se_for(None, 10) is None


def test_publish_writes_an_error_bar_or_says_it_cannot(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    fit = conn.execute("SELECT value FROM data_quality"
                       " WHERE check_name='elo_se_fit'").fetchone()
    assert fit is not None
    ses = [r[0] for r in conn.execute("SELECT elo_se FROM debater_ratings")]
    # Eleven rounds between four debaters cannot support a split-half estimate,
    # and the honest answer to that is NULL rather than an invented number.
    assert all(s is None for s in ses) or all(s > 0 for s in ses)


# --- speaker points ----------------------------------------------------------

def test_speaks_carries_the_denominator_of_its_average(conn):
    populated(conn)
    conn.execute("INSERT INTO ballots VALUES (1,1,2,900,'J',1,1)")
    for i in range(1, 5):
        conn.execute("INSERT INTO speaker_points VALUES (1,?,?)", (i, 27.0 + i * 0.1))
    conn.commit()
    publish.publish(conn, EloParams())
    cols = {r[1] for r in conn.execute("PRAGMA table_info(debater_speaks)")}
    assert {"avg_n", "z_n"} <= cols
    for r in conn.execute("SELECT * FROM debater_speaks"):
        if r["avg"] is not None:
            assert r["avg_n"] and r["avg_n"] >= 1
        assert (r["avg_n"] or 0) <= r["ballots"]
        assert (r["z_n"] or 0) <= r["ballots"]


# --- the new columns exist and are queryable ---------------------------------

def test_new_columns_are_added_to_an_existing_database(conn):
    """CREATE TABLE IF NOT EXISTS leaves an old table alone, so the migration
    has to be explicit or the new fields only appear on a fresh build."""
    populated(conn)
    conn.execute("DROP TABLE IF EXISTS debater_ratings")
    conn.execute("CREATE TABLE debater_ratings (person_id INTEGER PRIMARY KEY,"
                 " name TEXT, last_name TEXT, school TEXT, elo REAL,"
                 " peak_elo REAL, glicko2 REAL, glicko2_rd REAL, rounds INTEGER,"
                 " wins REAL, win_pct REAL, first_season INTEGER,"
                 " last_season INTEGER, seasons INTEGER, divisions TEXT,"
                 " name_certain INTEGER)")
    conn.commit()
    publish.publish(conn, EloParams())
    cols = {r[1] for r in conn.execute("PRAGMA table_info(debater_ratings)")}
    assert {"sos", "prelim_w", "prelim_l", "elim_w", "elim_l", "best_break",
            "elo_se", "elo_rel", "elo_lcb"} <= cols


def test_v_debaters_exposes_the_new_metrics(conn):
    populated(conn)
    publish.publish(conn, EloParams())
    row = conn.execute("SELECT * FROM v_debaters LIMIT 1").fetchone()
    for col in ("sos", "elo_se", "elo_rel", "elo_lcb", "prelim_w", "elim_w",
                "best_break"):
        assert col in row.keys()


def test_counts_separate_rated_matches_from_all_matches(conn):
    populated(conn)
    # A match with nobody identified on one side is a bye: it is in the match
    # table but in no rating, no record and no round count.
    conn.execute("INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                 (900, 1, 10, "Ghost XY", "A & B", "Ghost"))
    conn.execute(
        "INSERT OR REPLACE INTO matches (match_id, round_id, event_id, tourn_id,"
        " section_id, gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots,"
        " gov_score, sort_key) VALUES (99,100,10,1,1,2,900,1,0,1,1.0,'k9999')")
    conn.commit()
    facts = publish.publish(conn, EloParams())
    assert facts["matches"] == 12
    assert facts["matches_rated"] == 11


# --- school labels and the debater's home --------------------------------------

def test_a_forename_used_as_the_school_is_cleared(conn):
    populated(conn)
    conn.execute("UPDATE entries SET school='Aisha', name='Aisha Khan' WHERE entry_id=2")
    conn.execute("INSERT OR REPLACE INTO students VALUES (1,'Aisha','Khan',1)")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["forename_schools_nulled"] == 1
    assert conn.execute("SELECT school FROM entries WHERE entry_id=2").fetchone()[0] is None


def test_a_joke_school_is_replaced_by_the_debaters_real_one(conn):
    populated(conn)
    conn.execute("UPDATE entries SET school=\"Rodda's Disciples\" WHERE entry_id=2")
    conn.execute("UPDATE debaters SET school=\"Rodda's Disciples\","
                 " display_name=\"Ivan Kowalski (Rodda's Disciples)\" WHERE person_id=1")
    conn.commit()
    publish.clean(conn)
    row = conn.execute("SELECT school, display_name FROM debaters WHERE person_id=1").fetchone()
    assert row["school"] == "Nueva"
    assert row["display_name"] == "Ivan Kowalski (Nueva)"


def test_a_bare_label_moves_to_its_state_suffixed_sibling(conn):
    populated(conn)
    add_tournament(conn, 2, "Oregon Open")
    conn.execute("UPDATE tournaments SET state='OR' WHERE tourn_id=2")
    add_match(conn, 2, 300, [1, 2], [3, 4], school="Cleveland")
    add_match(conn, 1, 12, [5, 6], [7, 8], school="Cleveland (OR)")
    conn.execute("UPDATE entries SET school='Cleveland' WHERE entry_id=2")   # CA stays bare
    conn.commit()
    stats = publish.clean(conn)
    assert stats["schools_split_by_state"] == 2
    assert conn.execute("SELECT school FROM entries WHERE entry_id=600").fetchone()[0] == "Cleveland (OR)"
    assert conn.execute("SELECT school FROM entries WHERE entry_id=2").fetchone()[0] == "Cleveland"


def test_a_truncated_code_expands_when_one_school_fits(conn):
    populated(conn)
    add_match(conn, 1, 12, [5, 6], [7, 8], school="Salem Hills")
    conn.execute("UPDATE entries SET school='SalHil' WHERE entry_id=2")
    conn.execute("UPDATE debaters SET school='SalHil', display_name='A B (SalHil)' WHERE person_id=1")
    conn.commit()
    publish.clean(conn)
    assert conn.execute("SELECT school FROM entries WHERE entry_id=2").fetchone()[0] == "Salem Hills"
    assert conn.execute("SELECT display_name FROM debaters WHERE person_id=1").fetchone()[0] == "A B (Salem Hills)"


def test_a_debater_is_rehomed_when_their_school_left_with_a_removed_tournament(conn):
    """Joshua Vargas kept the fictional "Humbolton" after that league was cut."""
    populated(conn)
    add_tournament(conn, 2, "Practice Scrimmage")
    add_match(conn, 2, 500, [1, 20], [21, 22], school="Humbolton")
    conn.execute("UPDATE debaters SET school='Humbolton',"
                 " display_name='Joshua Vargas (Humbolton)' WHERE person_id=1")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["debaters_rehomed"] >= 1
    row = conn.execute("SELECT school, display_name FROM debaters WHERE person_id=1").fetchone()
    assert row["school"] == "Nueva" and row["display_name"] == "Joshua Vargas (Nueva)"


def test_the_literal_string_null_never_ships_as_a_school(conn):
    populated(conn)
    conn.execute("UPDATE debaters SET school='null', display_name='A B (null)' WHERE person_id=1")
    conn.commit()
    publish.clean(conn)
    row = conn.execute("SELECT school, display_name FROM debaters WHERE person_id=1").fetchone()
    assert row["school"] == "Nueva" and row["display_name"] == "A B (Nueva)"


def test_name_certain_sees_through_the_school_decoration():
    assert publish._name_certain("Lee (Los Altos)") == 0
    assert publish._name_certain("R. C. Lee (Los Altos)") == 0
    assert publish._name_certain("Liu/Chen? #12 (Nueva)") == 0
    assert publish._name_certain("Rachel Lee (Los Altos)") == 1


def test_an_independent_label_is_not_completed_to_a_longer_school_name():
    index = {"manhattanvillage": {"name": "Manhattan Village Academy",
                                  "short": "Manhattan Village", "region": "NY"},
             "granitebay": {"name": "Granite Bay", "short": "Granite Bay", "region": "CA"}}
    assert publish._canonical_name("Manhattan Independent", index) is None
    assert publish._canonical_name("Granite Bay HS Independent", index) == "Granite Bay"


def test_a_hybrid_label_keeps_its_real_half():
    assert publish._without_joke("Brooklyn Tech/Rodda's Disciples") == "Brooklyn Tech"
    assert publish._without_joke("Rodda's Discipl") is None
    assert publish._without_joke("null") is None
    assert publish._without_joke("Stuyvesant") == "Stuyvesant"


def test_a_tournament_entered_twice_is_rated_once(conn):
    """Brown 2025 was on Tabroom as 33388 and again as 35170 "NOOOOOOOO"."""
    populated(conn)
    add_tournament(conn, 2, "Brown University Parliamentary", start="2025-02-08")
    add_tournament(conn, 3, "NOOOOOOOO", start="2025-02-08")
    people = [(10, 11), (12, 13), (14, 15), (16, 17), (18, 19)]
    for k, (gov, opp) in enumerate(zip(people, people[1:] + people[:1])):
        add_match(conn, 2, 900 + k, list(gov), list(opp))
        add_match(conn, 2, 950 + k, list(opp), list(gov))
        add_match(conn, 3, 970 + k, list(gov), list(opp))
    add_match(conn, 2, 999, [1, 2], [10, 11])          # attach both to the pool
    add_match(conn, 3, 998, [3, 4], [10, 11])
    conn.commit()
    stats = publish.clean(conn)
    assert stats["duplicate_tournaments_removed"] == 1, stats
    names = {r[0] for r in conn.execute("SELECT name FROM tournaments")}
    assert "NOOOOOOOO" not in names and "Brown University Parliamentary" in names


def test_college_field_share_ignores_high_schools_named_after_colleges():
    hs = ["Hunter College HS", "Bard HS Early College", "University HS Charter",
          "College Prep", "Berkeley", "Nueva"]
    assert publish.college_field_share(hs) == 0.0
    college = ["CSU Chico", "Chabot", "City College of San Francisco",
               "Santa Rosa Junior College", "Nueva", "Menlo"]
    assert publish.college_field_share(college) == pytest.approx(4 / 6)


def test_a_college_field_seeds_the_college_circuit(conn):
    populated(conn)
    add_tournament(conn, 2, "Golden Gate Season Opener", start="2024-09-20")
    for k, school in enumerate(["CSU Chico", "Chabot", "San Jose State University",
                                "City College of San Francisco", "Nueva"]):
        add_match(conn, 2, 700 + k, [1, 2], [3, 4], school=school)
    conn.commit()
    stats = publish.clean(conn)
    assert stats["college_tournaments_removed"] == 1, stats
    assert conn.execute("SELECT COUNT(*) FROM matches WHERE tourn_id=2").fetchone()[0] == 0


def test_junk_names_catch_glued_test_but_not_contest():
    assert publish.JUNK_NAME_RE.search("zstest")
    assert publish.JUNK_NAME_RE.search("Test Tournament")
    assert not publish.JUNK_NAME_RE.search("Speech Contest")
    assert not publish.JUNK_NAME_RE.search("The Latest Invitational")


def test_summer_workshops_are_camps_and_fall_ones_are_not():
    assert publish.is_camp_tournament("Santa Clara Debate Online Summer Workshop", "2020-07-29")
    assert publish.is_camp_tournament("SNFI Parli 5th Week", "2015-08-14")
    assert not publish.is_camp_tournament("TCFL Fall Open Speech Debate Workshop", "2025-10-11")
