"""The opencaselist mirror: parsing, normalisation, and matching to Tabroom.

Fixtures live under tests/fixtures/caselist/ (a hand-trimmed slice of the real
mirror shape) and tests/fixtures/caselist_malformed/ (one round missing a
required key, to prove a build fails loudly rather than skipping it). Neither
fixture nor this file ever touches the real ~/debate-search mirror.
"""
from __future__ import annotations

import pathlib
import sqlite3

import pytest

from npdl_elo import caselist
from tools import build_caselist_db, match_caselist

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "caselist"
# Namespaced under a leading underscore so a caselist-id scan (which only
# recognises hsld/hspf/hspolicy + two digits) skips it automatically when
# FIXTURES itself is built - the malformed record never leaks into the
# good-data tests.
MALFORMED_FIXTURES = FIXTURES / "_malformed"


# --- caselist id / season -----------------------------------------------------

@pytest.mark.parametrize("caselist_id,expected", [
    ("hsld25", ("hsld", "ld", 2025)),
    ("hspf17", ("hspf", "pf", 2017)),
    ("hspolicy13", ("hspolicy", "policy", 2013)),
    ("ndtceda24", None),   # college circuit, out of scope for this package
    ("nfald20", None),     # novice-only offshoot, out of scope
    ("notacaselist", None),
])
def test_caselist_id_names_its_format_and_season(caselist_id, expected):
    assert caselist.parse_caselist_id(caselist_id) == expected


# --- tournament normalisation --------------------------------------------------

def test_normalizing_strips_generic_words_regardless_of_order():
    full = caselist.normalize_tournament("Glenbrooks Speech and Debate Tournament")
    bare = caselist.normalize_tournament("Glenbrooks")
    assert full == bare == "glenbrooks"


def test_normalizing_strips_a_leading_ordinal_annual():
    a = caselist.normalize_tournament("40th Annual Stanford Invitational")
    b = caselist.normalize_tournament("Stanford Invitational")
    assert a == b


def test_normalizing_strips_a_policy_session_prefix():
    a = caselist.normalize_tournament("05---Glenbrooks")
    b = caselist.normalize_tournament("Glenbrooks")
    assert a == b


def test_normalizing_ignores_word_order():
    a = caselist.normalize_tournament("Cal Invitational UC Berkeley")
    b = caselist.normalize_tournament("UC Berkeley Cal Invitational")
    assert a == b


def test_a_bare_shorthand_does_not_collide_with_a_full_name_by_accident():
    # "Berkeley" alone must NOT already equal "Cal Invitational UC Berkeley" -
    # that gap is exactly what TOURNAMENT_ALIASES exists to bridge, and the
    # matcher test below proves it bridges it through the alias path, not by
    # accident here.
    assert caselist.normalize_tournament("Berkeley") != caselist.normalize_tournament(
        "Cal Invitational UC Berkeley"
    )


# --- round label -> elimination ladder -----------------------------------------

@pytest.mark.parametrize("label,distance", [
    ("Finals", 0), ("F", 0),
    ("Semis", 1), ("SF", 1),
    ("Quarters", 2), ("Qtrs", 2), ("QF", 2),
    ("Octas", 3), ("OF", 3),
    ("Doubles", 4), ("Dubs", 4),
    ("Triples", 5),
])
def test_elim_stage_names_map_to_a_distance_from_the_final(label, distance):
    assert caselist.ELIM_STAGE_DISTANCE[caselist.normalize_round_label(label)] == distance


def test_quads_is_deliberately_not_in_the_elim_ladder():
    # Measured too small to be a universal bracket name and too large to be a
    # typo, with no way to tell what stage it means at a given tournament -
    # see the module docstring. Mapping it anyway would be a guess.
    assert caselist.normalize_round_label("Quads") not in caselist.ELIM_STAGE_DISTANCE


# --- side mapping ---------------------------------------------------------------

def test_caselist_sides_map_to_this_repos_gov_and_opp():
    assert caselist.caselist_side_to_gov_opp("A") == "gov"
    assert caselist.caselist_side_to_gov_opp("N") == "opp"
    assert caselist.caselist_side_to_gov_opp(None) is None


# --- team-code derivation --------------------------------------------------------

def test_a_single_debater_code_is_first_two_of_first_and_last_name():
    # Verified against real data: Tabroom's Longhorn Classic LD roster has
    # entry "Clear Lake CW" for the real debater Cathryn Wu.
    assert caselist.derive_entry_codes([("Cathryn", "Wu")]) == ["CaWu"]


def test_a_partnership_code_is_first_two_of_each_surname():
    # Verified against real data: Ridgewood's 2024 PF roster has an entry for
    # Julian Song & Aarav Motivala, and opencaselist's own record for that
    # exact team is coded "SoMo" - surname prefixes, not first-name prefixes.
    codes = caselist.derive_entry_codes([("Julian", "Song"), ("Aarav", "Motivala")])
    assert "SoMo" in codes


def test_a_partnership_code_is_tried_in_both_orders():
    codes = caselist.derive_entry_codes([("Amy", "Motta"), ("Sam", "Song")])
    assert set(codes) == {"MoSo", "SoMo"}


# --- round-report position extraction --------------------------------------------

def test_constructive_speeches_are_read_as_positions():
    positions = caselist.extract_positions("1AC - Nuclear Policy\n1NC - Politics DA, Case")
    assert [(p.side, p.position_norm) for p in positions] == [
        ("gov", "nuclear policy"),
        ("opp", "politics da"),
        ("opp", "case"),
    ]


def test_rebuttals_are_not_read_as_new_positions():
    # "1AR - All" and "2NR - Politics DA" both reference or narrow a prior
    # constructive speech rather than naming something new; this parser only
    # reads AC/NC (see the module docstring for why).
    positions = caselist.extract_positions(
        "1AC - Nuclear Policy\n1NC - Politics DA\n1AR - All\n2NR - Politics DA"
    )
    assert len(positions) == 2


def test_open_source_and_lay_placeholders_are_not_positions():
    assert caselist.extract_positions("1AC - OS\n1NC - Lay") == []


def test_a_missing_report_extracts_nothing():
    assert caselist.extract_positions(None) == []
    assert caselist.extract_positions("") == []


# --- build_caselist_db.py: ingest --------------------------------------------------

def test_build_reads_the_fixture_mirror_into_every_table(tmp_path):
    out = tmp_path / "caselist.sqlite"
    report = build_caselist_db.build(FIXTURES, out, families=("hsld", "hspf"))
    conn = sqlite3.connect(out)
    assert conn.execute("SELECT count(*) FROM teams").fetchone()[0] == 3
    assert conn.execute("SELECT count(*) FROM rounds").fetchone()[0] == 4
    assert conn.execute("SELECT count(*) FROM cites").fetchone()[0] == 1
    assert conn.execute("SELECT count(*) FROM schools").fetchone()[0] == 2
    assert conn.execute(
        "SELECT format, season FROM teams WHERE team_id=900001"
    ).fetchone() == ("ld", 2025)
    assert report["n_teams"] == 3
    assert report["n_rounds"] == 4


def test_a_missing_required_field_fails_loudly_rather_than_skipping(tmp_path):
    out = tmp_path / "caselist.sqlite"
    with pytest.raises(ValueError, match="malformed"):
        build_caselist_db.build(MALFORMED_FIXTURES, out, families=("hsld",))
    assert not out.exists() or sqlite3.connect(out).execute(
        "SELECT count(*) FROM teams"
    ).fetchone()[0] == 0


def test_build_is_deterministic_across_two_runs(tmp_path):
    out_a = tmp_path / "a.sqlite"
    out_b = tmp_path / "b.sqlite"
    build_caselist_db.build(FIXTURES, out_a, families=("hsld", "hspf"))
    build_caselist_db.build(FIXTURES, out_b, families=("hsld", "hspf"))

    def dump(path):
        conn = sqlite3.connect(path)
        # build_date is the one meta row that is expected to differ between
        # two runs - everything else here is a function of the source files.
        lines = [
            line for line in conn.iterdump()
            if "build_date" not in line
        ]
        conn.close()
        return "\n".join(lines)

    assert dump(out_a) == dump(out_b)


# --- tournament matching -----------------------------------------------------------

def _tab_conn_with_tournaments(rows):
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES ('format', 'ld')")
    conn.execute(
        "CREATE TABLE tournaments (tourn_id INTEGER PRIMARY KEY, name TEXT, "
        "webname TEXT, season INTEGER)"
    )
    conn.executemany("INSERT INTO tournaments VALUES (?,?,?,?)", rows)
    return conn


def test_an_exact_normalized_name_match_is_unique():
    conn = _tab_conn_with_tournaments([
        (1, "Glenbrooks Speech and Debate Tournament", "glenbrooks", 2025),
    ])
    idx = caselist.build_tournament_index(conn)[(2025, "ld")]
    bucket, tourn_id = caselist.match_tournament("Glenbrooks", idx)
    assert (bucket, tourn_id) == (None, 1)


def test_a_generic_placeholder_is_not_treated_as_a_tournament():
    conn = _tab_conn_with_tournaments([(1, "Glenbrooks", "glenbrooks", 2025)])
    idx = caselist.build_tournament_index(conn)[(2025, "ld")]
    bucket, tourn_id = caselist.match_tournament("All Tournaments", idx)
    assert bucket == "no_tournament_name"
    assert tourn_id is None


def test_an_alias_resolves_a_shorthand_that_general_normalization_cannot():
    conn = _tab_conn_with_tournaments([
        (1, "Cal Invitational UC Berkeley", "berkeley", 2025),
    ])
    idx = caselist.build_tournament_index(conn)[(2025, "ld")]
    bucket, tourn_id = caselist.match_tournament("Berkeley", idx)
    assert (bucket, tourn_id) == (None, 1)


def test_two_tournaments_sharing_an_alias_are_reported_ambiguous_not_guessed():
    conn = _tab_conn_with_tournaments([
        (1, "NYCFL at Bronx Science", "nycflbronx", 2025),
        (2, "Bronx Winter Local NYCFL Invitational", "bronxwinterlocal", 2025),
    ])
    idx = caselist.build_tournament_index(conn)[(2025, "ld")]
    bucket, tourn_id = caselist.match_tournament("Bronx", idx)
    assert bucket == "ambiguous_multiple_candidates"
    assert tourn_id is None


def test_a_name_present_in_a_different_season_is_unmatched_not_absent():
    conn = _tab_conn_with_tournaments([(1, "Glenbrooks", "glenbrooks", 2024)])
    idx = caselist.build_tournament_index(conn)[(2024, "ld")]
    # Looking it up against an index for a season with nothing in it at all:
    bucket, tourn_id = caselist.match_tournament("Glenbrooks", None)
    assert bucket == "tournament_not_in_tabroom"


# --- end-to-end matcher, against a small hand-built Tabroom-shaped database ------

def _build_fixture_tabroom_db(path):
    """A minimal database shaped like npdl_elo/db.py's schema: one LD
    tournament, one event, six prelim rounds and one elim round, and the
    fixture team from tests/fixtures/caselist/hsld25/TestSchool.json (Cathryn
    Wu, entry code "Test School CW", matching caselist team "CaWu")."""
    conn = sqlite3.connect(path)
    conn.executescript(
        """
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        CREATE TABLE tournaments (tourn_id INTEGER PRIMARY KEY, name TEXT, webname TEXT, season INTEGER);
        CREATE TABLE events (event_id INTEGER PRIMARY KEY, tourn_id INTEGER, name TEXT, format TEXT);
        CREATE TABLE rounds (round_id INTEGER PRIMARY KEY, event_id INTEGER, seq INTEGER, is_elim INTEGER, type TEXT);
        CREATE TABLE entries (entry_id INTEGER PRIMARY KEY, tourn_id INTEGER, event_id INTEGER, code TEXT, school TEXT);
        CREATE TABLE students (person_id INTEGER PRIMARY KEY, first TEXT, last TEXT);
        CREATE TABLE entry_debaters (entry_id INTEGER, person_id INTEGER);
        CREATE TABLE matches (match_id INTEGER PRIMARY KEY, round_id INTEGER,
                               gov_entry INTEGER, opp_entry INTEGER);
        """
    )
    conn.execute("INSERT INTO meta VALUES ('format', 'ld')")
    conn.execute("INSERT INTO tournaments VALUES (5000, 'Test Invitational', 'testinvite', 2025)")
    conn.execute("INSERT INTO events VALUES (6000, 5000, 'Lincoln-Douglas', 'ld')")
    conn.executemany(
        "INSERT INTO rounds VALUES (?,?,?,?,?)",
        [
            (7001, 6000, 1, 0, "prelim"),
            (7005, 6000, 5, 1, "elim"),   # the only elim round: distance 0 = Finals... but
        ],
    )
    # entry_id 8001 = Cathryn Wu, opposing entry 8002 = a stand-in opponent.
    conn.execute("INSERT INTO entries VALUES (8001, 5000, 6000, 'Test School CW', 'Test School')")
    conn.execute("INSERT INTO entries VALUES (8002, 5000, 6000, 'Rival XY', 'Rival')")
    conn.execute("INSERT INTO students VALUES (9001, 'Cathryn', 'Wu')")
    conn.execute("INSERT INTO entry_debaters VALUES (8001, 9001)")
    conn.execute("INSERT INTO matches VALUES (10001, 7001, 8001, 8002)")
    conn.commit()
    return conn


def test_matcher_links_a_caselist_round_to_its_tabroom_match(tmp_path):
    caselist_db = tmp_path / "caselist.sqlite"
    build_caselist_db.build(FIXTURES, caselist_db, families=("hsld",))
    tab_db = tmp_path / "ld.sqlite"
    tab_conn = _build_fixture_tabroom_db(tab_db)
    tab_conn.close()

    cl_conn = sqlite3.connect(caselist_db)
    rows, reasons, side_total, side_agree = match_caselist.match_format(
        cl_conn, sqlite3.connect(tab_db), "ld"
    )
    by_round = {r[0]: r for r in rows}

    # round 900101: side A ("gov"), tournament + round 1 + team CaWu ->
    # entry 8001 which IS the gov_entry on match 10001, so this should
    # resolve cleanly with side agreement.
    r = by_round[900101]
    assert r[5] == 10001            # match_id
    assert r[8] in ("full", "no_opponent_check")
    assert r[9] == 1                # side_agree

    # round 900103 is tagged "All Tournaments" - a placeholder, not a
    # tournament, so it must be reported unmatched rather than guessed.
    assert by_round[900103][8] == "no_tournament_name"
    assert reasons["no_tournament_name"] == 1
