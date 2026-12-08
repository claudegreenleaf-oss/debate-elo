"""Format classification, per-format isolation, and the one-person entry path.

The four formats are rated as four independent pools. Two things therefore have
to hold and are tested here: an event lands in exactly one format (or none), and
one format's artefacts never resolve onto another's.
"""
from __future__ import annotations

import sqlite3

import pytest

from npdl_elo import config, db, discover, identity, report
from npdl_elo.config import classify_event, classify_format, formats_named


@pytest.fixture(autouse=True)
def restore_format():
    """No test may leak the active format into the next one."""
    before = config.FORMAT
    yield
    config.set_format(before)


# --- which format is this event? ---------------------------------------------

@pytest.mark.parametrize("name,abbr,expected", [
    # The plain cases, one per format.
    ("Open Parli", "PAR", "parli"),
    ("Varsity Lincoln Douglas", "VLD", "ld"),
    ("Public Forum", "PF", "pf"),
    ("Open Policy", "CX", "policy"),
    # Naming drift across years and tournaments.
    ("Parliamentary Debate", "PARLI", "parli"),
    # NPDA is the college association, NPDL the high-school league. Matching
    # NPDA as parli put 1,790 college rounds in the high-school pool.
    ("NPDA Parli", "NPDA", "npda"),
    ("Open NPDA", "NPDA", "npda"),
    ("Varsity NPDA/NPTE", "NPTE", "npda"),
    ("APDA", "APDA", "apda"),
    ("NPDL Nationals", "NPDL", "parli"),
    ("Novice LD", "NLD", "ld"),
    ("Lincoln-Douglas Debate", "LD", "ld"),
    ("PUFO", "PUFO", "pf"),
    ("Oregon Style CX (Policy) Debate", "CX", "policy"),
    ("Cross-Examination Debate", "CEDA", "policy"),
    # The abbreviation carries it when the name says nothing.
    ("Championship Division", "OPF", "pf"),
    ("Senior Division", "VCX", "policy"),
])
def test_format_is_identified(name, abbr, expected):
    assert classify_format(name, abbr, "debate") == expected


@pytest.mark.parametrize("name,abbr,expected", [
    ("10Parliamentary Debate", "10PARL", "parli"),
    ("11Lincoln Douglas Debate", "11LDV", "ld"),
    ("10Public Forum", "10PF", "pf"),
    ("11Policy", "11CX", "policy"),
])
def test_grade_prefixed_names_are_read(name, abbr, expected):
    """Some tournaments glue the grade onto the event name.

    "10Parliamentary Debate" has no word boundary between the 0 and the P, so
    the format patterns had nothing to anchor on and the event classified as
    nothing at all. This lost real parli events long before the other three
    formats existed.
    """
    assert classify_format(name, abbr, "debate") == expected


@pytest.mark.parametrize("name,abbr", [
    ("Big Questions", "BQ"),
    ("Presiding Officer", "PO"),
    ("SPAR", "SPAR"),
    ("Varsity Extemp Debate", "VEXTD"),
    ("Student Congress", "CONG"),
])
def test_debate_adjacent_events_are_not_a_format(name, abbr):
    assert classify_format(name, abbr, "debate") is None


@pytest.mark.parametrize("name,abbr", [
    # The rejection list is matched against the name as Tabroom spells it, and
    # Tabroom spells these out. "\bextemp\b" does not match "Extemporaneous" -
    # the word boundary falls mid-word - and that single miss put 8,826
    # Extemporaneous Debate matches into the parli database, the whole of NSDA
    # Nationals among them, showing on the site as a tournament with 2,518
    # debates and no debaters.
    ("Extemporaneous Debate", "XDB"),
    ("Congressional Debate", "CD"),
    ("Interpretation", "INT"),
    ("Oratorical Interpretation", "OI"),
    ("Mock Trial", "MT"),
])
def test_the_longer_spelling_is_rejected_too(name, abbr):
    from npdl_elo.config import NON_FORMAT_RE
    assert NON_FORMAT_RE.search(name), f"{name} must be positively rejected"
    assert classify_format(name, abbr, "debate") is None


def test_rejection_does_not_swallow_a_real_parli_event():
    """"spar" carries no \\w* precisely so it cannot eat Sparta."""
    assert classify_format("Sparta Invitational Parli", "PAR", "debate") == "parli"
    assert classify_format("Parliamentary Debate", "Parli", "debate") == "parli"


def test_speech_events_are_never_classified():
    assert classify_format("Original Oratory", "OO", "speech") is None
    # Even a name that would otherwise match, if it is not typed as debate.
    assert classify_format("Public Forum", "PF", "speech") is None


def test_an_unlabelled_event_belongs_to_no_format_on_its_own():
    """"Open" alone is ambiguous - only the tournament can speak for it."""
    assert classify_format("Open", None, "debate") is None
    assert classify_format("Novice", "NOV", "debate") is None


def test_classify_event_filters_to_the_asked_format():
    assert classify_event("Open Parli", "PAR", "debate", "parli") == "open"
    assert classify_event("Open Parli", "PAR", "debate", "ld") is None
    assert classify_event("Novice LD", "NLD", "debate", "ld") == "novice"


def test_division_is_read_independently_of_format():
    assert classify_event("Novice Public Forum", "NPF", "debate", "pf") == "novice"
    assert classify_event("JV Policy", "JVCX", "debate", "policy") == "jv"
    assert classify_event("Middle School Parli", "MSPAR", "debate", "parli") == "middle"
    # Unmarked divisions default to open rather than being dropped.
    assert classify_event("Lincoln Douglas", "LD", "debate", "ld") == "open"


# --- the tournament-context fallback -----------------------------------------

def test_formats_named_reads_a_tournament_title():
    assert formats_named("Berkeley Parli Invitational") == {"parli"}
    assert formats_named("CFL Parli and PF Championship") == {"parli", "pf"}
    assert formats_named("Some Invitational") == set()


def _dump(tourn_name, events):
    return {
        "id": 1, "name": tourn_name, "webname": "t", "start": "2024-10-01",
        "categories": [{"name": "cat", "events": [
            dict(e, rounds=[{"id": 1, "sections": [{"id": 1}]}]) for e in events
        ]}],
    }


def test_single_format_tournament_claims_its_unlabelled_events():
    """A parli-only tournament may name an event just "Round Robin"."""
    dump = _dump("NPDL Nationals and Round Robin", [
        {"id": 10, "name": "Open Parli", "abbr": "PAR", "type": "debate"},
        {"id": 11, "name": "Round Robin", "abbr": "RR", "type": "debate"},
    ])
    ok, events = discover._tournament_events(dump, "parli")
    assert ok
    assert {e["event_id"] for e in events} == {10, 11}


def test_a_two_format_tournament_claims_nothing_unlabelled():
    """"CFL Parli and PF" calls its public forum events "PUFO".

    No format pattern catches that, so an unlabelled event at a tournament
    advertising two formats must not be swept into either of them.
    """
    dump = _dump("CFL Parli and PF Championship", [
        {"id": 10, "name": "Open Parli", "abbr": "PAR", "type": "debate"},
        {"id": 11, "name": "Championship", "abbr": "CHAMP", "type": "debate"},
    ])
    ok, events = discover._tournament_events(dump, "parli")
    assert ok
    assert {e["event_id"] for e in events} == {10}


def test_the_fallback_never_takes_another_formats_event():
    dump = _dump("Berkeley Parli Invitational", [
        {"id": 10, "name": "Open Parli", "abbr": "PAR", "type": "debate"},
        {"id": 11, "name": "Varsity LD", "abbr": "VLD", "type": "debate"},
    ])
    ok, events = discover._tournament_events(dump, "parli")
    assert {e["event_id"] for e in events} == {10}


def test_the_fallback_never_takes_a_non_format():
    dump = _dump("Berkeley Parli Invitational", [
        {"id": 10, "name": "Open Parli", "abbr": "PAR", "type": "debate"},
        {"id": 11, "name": "Big Questions", "abbr": "BQ", "type": "debate"},
    ])
    ok, events = discover._tournament_events(dump, "parli")
    assert {e["event_id"] for e in events} == {10}


def test_one_dump_yields_different_events_per_format():
    dump = _dump("Some Invitational", [
        {"id": 10, "name": "Open Parli", "abbr": "PAR", "type": "debate"},
        {"id": 11, "name": "Varsity LD", "abbr": "VLD", "type": "debate"},
        {"id": 12, "name": "Public Forum", "abbr": "PF", "type": "debate"},
    ])
    got = {}
    for fmt in ("parli", "ld", "pf", "policy"):
        ok, events = discover._tournament_events(dump, fmt)
        got[fmt] = {e["event_id"] for e in events}
    assert got == {"parli": {10}, "ld": {11}, "pf": {12}, "policy": set()}


# --- college circuits are their own pools ------------------------------------

def test_college_parli_never_lands_in_the_high_school_pool():
    """The bug this format split exists to fix.

    A college NPDA tournament classified as high-school parli, putting college
    debaters on the same rating scale as high-schoolers they will never face.
    """
    dump = _dump("Rice University Classic", [
        {"id": 10, "name": "NPDA", "abbr": "NPDA", "type": "debate"},
    ])
    ok, events = discover._tournament_events(dump, "parli")
    assert not ok and events == []
    ok, events = discover._tournament_events(dump, "npda")
    assert ok and {e["event_id"] for e in events} == {10}


def test_an_apda_tournament_claims_its_plainly_named_event():
    """APDA names its event "Parliamentary Debate"; only the category says APDA."""
    dump = {
        "id": 1, "name": "Northeastern University ProAms", "webname": "neu",
        "start": "2024-10-01",
        "categories": [{"name": "APDA", "events": [
            {"id": 10, "name": "Parliamentary Debate", "abbr": "PARLI",
             "type": "debate", "rounds": [{"id": 1, "sections": [{"id": 1}]}]},
        ]}],
    }
    ok, events = discover._tournament_events(dump, "apda")
    assert ok and {e["event_id"] for e in events} == {10}
    # ...and high-school parli must not also claim it.
    assert discover._tournament_events(dump, "parli") == (False, [])


def test_college_formats_accept_college_tournaments():
    """What protects the high-school pool here is classification, not scope.

    `in_scope` only rejects tournaments that *announce* they are college
    ("CEDA Nats"); a bare "Mahaffey NPDA" does not. The event still cannot reach
    parli, because it classifies as npda and the parli fallback needs the
    tournament to name parli unambiguously - which it does not.
    """
    dump = _dump("Mahaffey NPDA", [
        {"id": 10, "name": "NPDA", "abbr": "NPDA", "type": "debate"}])
    assert discover.in_scope(dump, "npda")
    assert discover._tournament_events(dump, "npda")[0]
    assert discover._tournament_events(dump, "parli") == (False, [])


def test_foreign_tournaments_are_out_of_scope_for_every_format():
    dump = _dump("Oxford IV", [
        {"id": 10, "name": "Parliamentary Debate", "abbr": "PARLI", "type": "debate"}])
    dump["country"] = "GB"
    for fmt in sorted(config.FORMATS):
        assert not discover.in_scope(dump, fmt), fmt


def test_the_college_circuits_are_classified_but_not_rated():
    """Dropping them as formats would silently undo the parli fix.

    They are below the volume threshold to rate, but the classifier still has
    to recognise them - otherwise `npda` reverts to matching parli and college
    rounds land back in the high-school pool.
    """
    assert set(config.RATED_FORMATS) == {"parli", "ld", "pf", "policy"}
    for fmt in ("apda", "npda"):
        assert fmt in config.FORMATS
        assert config.FORMATS[fmt]["rated"] is False
    assert classify_format("NPDA", "NPDA", "debate") == "npda"
    assert classify_format("APDA", "APDA", "debate") == "apda"


# --- per-format isolation ----------------------------------------------------

def test_parli_keeps_the_original_paths():
    """tools/ hardcodes data/npdl.sqlite and reports/, and must keep resolving."""
    config.set_format("parli")
    assert config.db_path().name == "npdl.sqlite"
    assert config.db_path().parent == config.DATA
    assert config.reports_dir() == config.REPORTS
    assert config.data_file("elo_params.json").parent == config.DATA


@pytest.mark.parametrize("fmt", ["ld", "pf", "policy", "apda", "npda"])
def test_other_formats_get_their_own_paths(fmt):
    config.set_format(fmt)
    assert config.db_path() != config.DATA / "npdl.sqlite"
    assert fmt in str(config.db_path())
    assert config.reports_dir() != config.REPORTS
    assert config.data_file("elo_params.json") != config.DATA / "elo_params.json"


def test_the_cache_is_shared_across_formats():
    """One dump holds every format, so it is fetched once, not four times."""
    paths = set()
    for fmt in sorted(config.FORMATS):
        config.set_format(fmt)
        paths.add(config.CACHE)
    assert len(paths) == 1


def test_setting_an_unknown_format_is_refused():
    with pytest.raises(ValueError):
        config.set_format("worlds")


# --- the database describes itself -------------------------------------------

@pytest.mark.parametrize("fmt,size,side1", [
    ("parli", "2", "Government"),
    ("ld", "1", "Affirmative"),
    ("pf", "2", "Pro"),
    ("policy", "2", "Affirmative"),
])
def test_database_records_its_own_format(tmp_path, fmt, size, side1):
    conn = db.init(tmp_path / f"{fmt}.sqlite", fmt=fmt)
    assert db.get_meta(conn, "format") == fmt
    assert db.get_meta(conn, "team_size") == size
    assert db.get_meta(conn, "side1") == side1
    conn.close()


def test_reset_restamps_the_format(tmp_path):
    path = tmp_path / "x.sqlite"
    db.init(path, fmt="parli").close()
    conn = db.reset(path, fmt="ld")
    assert db.get_meta(conn, "format") == "ld"
    conn.close()


# --- migrating the pre-multi-format database ---------------------------------

def _legacy_db(path):
    """A database in the shape parli used before formats existed."""
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.executescript("""
        CREATE TABLE events (
            event_id INTEGER PRIMARY KEY, tourn_id INTEGER, name TEXT,
            abbr TEXT, category TEXT, division TEXT);
        CREATE TABLE judge_activity (
            judge_id INTEGER, tourn_id INTEGER, date TEXT, ballots INTEGER,
            parli INTEGER, PRIMARY KEY (judge_id, tourn_id));
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT);
        INSERT INTO events VALUES (10,1,'Open Parli','PAR','cat','open');
        INSERT INTO judge_activity VALUES (900,1,'2024-10-01',12,7);
    """)
    conn.commit()
    return conn


def test_migration_renames_the_parli_column(tmp_path):
    conn = _legacy_db(tmp_path / "old.sqlite")
    applied = db.migrate(conn)
    assert any("in_format" in a for a in applied)
    assert db._columns(conn, "judge_activity") >= {"ballots", "in_format"}
    row = conn.execute("SELECT in_format FROM judge_activity").fetchone()
    assert row["in_format"] == 7
    conn.close()


def test_migration_backfills_the_format_column(tmp_path):
    """Rows written before the column existed can only have been parli."""
    conn = _legacy_db(tmp_path / "old.sqlite")
    db.migrate(conn)
    assert conn.execute("SELECT format FROM events").fetchone()[0] == "parli"
    conn.close()


def test_migration_is_idempotent(tmp_path):
    conn = _legacy_db(tmp_path / "old.sqlite")
    db.migrate(conn)
    assert db.migrate(conn) == []
    conn.close()


# --- one-person entries ------------------------------------------------------

def _solo_conn(tmp_path, label, code):
    conn = db.init(tmp_path / "ld.sqlite", fmt="ld")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','OR','x')")
    conn.execute("INSERT INTO events VALUES (10,1,'Varsity LD','VLD','cat','open','ld')")
    conn.execute("INSERT INTO entries VALUES (5,1,10,?,?,'Oregon City')", (code, label))
    conn.execute("INSERT INTO debaters (person_id) VALUES (77)")
    conn.execute("INSERT INTO entry_debaters VALUES (5,77)")
    conn.commit()
    return conn


def test_a_solo_entry_gives_the_debater_their_full_name(tmp_path):
    """LD labels name one person in full, which beats inferring a surname."""
    conn = _solo_conn(tmp_path, "Cameron Sanders", "OreCit CS")
    identity.resolve_all(conn)
    row = conn.execute("SELECT * FROM debaters WHERE person_id=77").fetchone()
    assert "Cameron Sanders" in row["display_name"]
    assert row["last_name"] == "Sanders"
    conn.close()


def test_a_surname_only_solo_label_still_works(tmp_path):
    conn = _solo_conn(tmp_path, "Sanders", "OreCit S")
    identity.resolve_all(conn)
    row = conn.execute("SELECT * FROM debaters WHERE person_id=77").fetchone()
    assert row["last_name"] == "Sanders"
    conn.close()


# --- same-name merging across regions ----------------------------------------

def _two_same_name_debaters(tmp_path, state_a, state_b):
    """Two ids, same full name, different schools, never at one tournament."""
    conn = db.init(tmp_path / "x.sqlite", fmt="pf")
    for tid, state, start in ((1, state_a, "2022-10-01"), (2, state_b, "2023-10-01")):
        conn.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                     (tid, f"T{tid}", f"t{tid}", start, 2022, "C", state, "x"))
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                     (tid * 10, tid, "Public Forum", "PF", "cat", "open", "pf"))
    for pid, tid, school, seen in ((77, 1, "Alpha", "2022-10-01"),
                                   (78, 2, "Beta", "2023-10-01")):
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                     (pid, tid, tid * 10, f"{school} MC", "Chen & Other", school))
        conn.execute("INSERT INTO debaters (person_id, display_name, last_name,"
                     " school, first_seen, last_seen) VALUES (?,?,?,?,?,?)",
                     (pid, "Michael Chen", "Chen", school, seen, seen))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (pid, pid))
        conn.execute("INSERT INTO students VALUES (?,?,?,?)",
                     (pid, "Michael", "Chen", pid))
    conn.commit()
    return conn


def test_same_name_in_one_state_still_merges(tmp_path):
    conn = _two_same_name_debaters(tmp_path, "CA", "CA")
    merges = identity.merge_duplicate_accounts(conn)
    assert merges, "a within-region transfer should still fuse"
    conn.close()


def test_same_name_in_different_states_is_left_alone(tmp_path):
    """Across all of Tabroom, "same name, never met" stops being evidence.

    Two different students called Michael Chen in California and New York have
    never shared a tournament either. A false merge fuses two real careers and
    corrupts both ratings; a missed merge leaves two individually-correct
    records, so the rule errs toward leaving them split.
    """
    conn = _two_same_name_debaters(tmp_path, "CA", "NY")
    assert identity.merge_duplicate_accounts(conn) == []
    conn.close()


def test_the_state_guard_can_be_switched_off(tmp_path):
    conn = _two_same_name_debaters(tmp_path, "CA", "NY")
    assert identity.merge_duplicate_accounts(conn, require_shared_state=False)
    conn.close()


def test_a_two_person_label_is_not_read_as_one_persons_name(tmp_path):
    """"Grewe & Shepsis" names a partnership; neither debater is called that."""
    conn = db.init(tmp_path / "pf.sqlite", fmt="pf")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','OR','x')")
    conn.execute("INSERT INTO events VALUES (10,1,'Public Forum','PF','cat','open','pf')")
    conn.execute("INSERT INTO entries VALUES (5,1,10,'Lincol GS','Grewe & Shepsis','Lincoln')")
    for pid in (77, 78):
        conn.execute("INSERT INTO debaters (person_id) VALUES (?)", (pid,))
        conn.execute("INSERT INTO entry_debaters VALUES (5,?)", (pid,))
    conn.commit()
    identity.resolve_all(conn)
    names = {r["display_name"] for r in conn.execute("SELECT display_name FROM debaters")}
    assert not any("Grewe & Shepsis" in n for n in names)
    conn.close()


def test_a_reused_tabroom_id_is_split_into_two_careers(tmp_path):
    """One id, two careers, nine seasons apart - so two people.

    Tabroom `speaker` ids are reused. The LD all-time number one was a national
    circuit debater at Marlborough from 2013 to 2017 and then a single 2025
    entry at an elementary/middle school tournament. Nothing merged them; the id
    arrived carrying both, so the fix is to split rather than to refuse to join.
    """
    conn = db.init(tmp_path / "s.sqlite", fmt="ld")
    conn.execute("INSERT INTO debaters (person_id, display_name, last_name, school)"
                 " VALUES (77,'Grace Kim','Kim','Sch')")
    for tid, season, start in ((1, 2013, "2013-10-01"), (2, 2014, "2014-10-01"),
                               (3, 2025, "2025-10-01")):
        conn.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                     (tid, f"T{tid}", f"t{tid}", start, season, "C", "CA", "x"))
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                     (tid * 10, tid, "Varsity LD", "VLD", "cat", "open", "ld"))
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                     (tid, tid, tid * 10, "Sch GK", "Grace Kim", "Sch"))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (tid, 77))
    conn.commit()

    assert identity.split_discontinuous_careers(conn) == 1
    owners = {r[0] for r in conn.execute("SELECT person_id FROM entry_debaters")}
    assert len(owners) == 2, "the nine-season gap should have become two people"
    # The earliest run keeps the original id.
    early = conn.execute(
        "SELECT person_id FROM entry_debaters WHERE entry_id=1").fetchone()[0]
    assert early == 77
    conn.close()


def test_a_normal_career_is_not_split(tmp_path):
    """Four consecutive seasons is an ordinary high-school career."""
    conn = db.init(tmp_path / "n.sqlite", fmt="ld")
    conn.execute("INSERT INTO debaters (person_id, display_name) VALUES (88,'A B')")
    for i, season in enumerate((2021, 2022, 2023, 2024), start=1):
        conn.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                     (i, f"T{i}", f"t{i}", f"{season}-10-01", season, "C", "CA", "x"))
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                     (i * 10, i, "Varsity LD", "VLD", "cat", "open", "ld"))
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                     (i, i, i * 10, "Sch AB", "A B", "Sch"))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (i, 88))
    conn.commit()
    assert identity.split_discontinuous_careers(conn) == 0
    conn.close()


def test_placeholder_competitors_are_unlinked(tmp_path):
    """A tab room's test entry debates real rounds and reaches the leaderboard.

    Two unnamed placeholder entries sat 2nd and 3rd all-time in public forum at
    29-0, because JUNK_NAME_RE screened tournament names and nothing screened
    the competitor's own.
    """
    from npdl_elo import publish
    conn = db.init(tmp_path / "j.sqlite", fmt="pf")
    conn.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','CA','x')")
    conn.execute("INSERT INTO events VALUES (10,1,'Public Forum','PF','cat','open','pf')")
    for pid, nm in ((1, "Real Person"), (2, "Fake Name"), (3, "TBD"),
                    (4, "Test 140"), (5, "Maverick Placeholder")):
        conn.execute("INSERT INTO debaters (person_id, display_name) VALUES (?,?)",
                     (pid, nm))
        conn.execute("INSERT INTO entries VALUES (?,1,10,?,?,'Sch')",
                     (pid, f"Sch {pid}", nm))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (pid, pid))
    # A contested match, so the tournament is not removed as empty - clean()
    # does several things and this test is only about the placeholder screen.
    conn.execute("INSERT INTO rounds VALUES (100,10,1,'1','prelim','2024-10-01',1,0)")
    conn.execute(
        "INSERT INTO matches (match_id, round_id, event_id, tourn_id, section_id,"
        " gov_entry, opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score,"
        " sort_key) VALUES (1,100,10,1,1,1,2,1,0,1,1.0,'k1')")
    conn.commit()
    stats = publish.clean(conn)
    assert stats["placeholder_competitors_removed"] == 4
    left = {r[0] for r in conn.execute("SELECT person_id FROM entry_debaters")}
    assert left == {1}, "only the real competitor should keep their entry link"
    conn.close()


@pytest.mark.parametrize("name", [
    "Na Kim",           # Na is a common Korean and Vietnamese name
    "Nathan Test", "Tester Wang", "Testa Rossi", "Nadia Ali",
    "Nancy Null", "Tba Nguyen", "Null Sethi", "None Wang",
])
def test_real_names_are_never_treated_as_placeholders(name):
    """The screen must key on the WHOLE name, not a leading token.

    An earlier version matched a leading token and caught "Na Kim", which would
    have deleted real debaters. A name that merely begins with a placeholder
    syllable is still a name.
    """
    from npdl_elo.publish import JUNK_DEBATER_RE
    assert not JUNK_DEBATER_RE.search(name), f"{name} is a real name"


@pytest.mark.parametrize("name", [
    "Fake Name", "TBD", "tbd", "N/A", "Test 140", "Hi Test", "Testing",
    "Placeholder", "Maverick Placeholder", "Debater 12",
])
def test_placeholders_are_caught(name):
    from npdl_elo.publish import JUNK_DEBATER_RE
    assert JUNK_DEBATER_RE.search(name), f"{name} is a placeholder"


# --- Placeholder schools and synthetic brackets -----------------------------
#
# A rule that deletes whole TOURNAMENTS is the most destructive thing in the
# cleaning pass, so its boundary is pinned here. The first version measured the
# placeholder share over the ENTRY CODE and condemned the California Middle
# School State Championship, a real tournament with 175 real matches whose entry
# codes happen to be anonymised. Measuring over the roster-resolved school
# clears it and still catches the NSDA's shipped tab-training data.

@pytest.mark.parametrize("school", [
    "School 4", "School 28", "school 6", "Team B", "TEAM A", "Club 12",
    "Chapter 3", " School A ",
])
def test_placeholder_school_matches(school):
    from npdl_elo.publish import PLACEHOLDER_SCHOOL_RE
    assert PLACEHOLDER_SCHOOL_RE.search(school), f"{school!r} is a placeholder"


@pytest.mark.parametrize("school", [
    # Real schools that a loose pattern would swallow.
    "Young Genius", "BASIS Independent", "Brooks", "Team Excellence Academy",
    "School of the Arts", "Schoolcraft", "Chapter Hill", "Club de Debate",
    "The Latin School", "Teamwork Charter", "School for Advanced Studies",
])
def test_real_school_not_placeholder(school):
    from npdl_elo.publish import PLACEHOLDER_SCHOOL_RE
    assert not PLACEHOLDER_SCHOOL_RE.search(school), f"{school!r} is a real school"


def _synthetic_ids(rows, min_named=4, share=0.6):
    """Mirror of the selection in publish, over (tourn_id, resolved_school)."""
    agg = {}
    for tid, school in rows:
        if school is None:
            continue
        rec = agg.setdefault(tid, [0, 0])
        rec[1] += 1
        from npdl_elo.publish import PLACEHOLDER_SCHOOL_RE
        if PLACEHOLDER_SCHOOL_RE.search(school):
            rec[0] += 1
    return {t for t, (ph, n) in agg.items() if n >= min_named and ph / n > share}


def test_real_tournament_with_anonymised_entry_codes_survives():
    """California Middle School: real roster schools, so it must be kept."""
    rows = [(1, s) for s in
            ["Young Genius", "BASIS Independent", "Brooks", "Young Genius",
             "BASIS Independent Silicon Valley", "Brooks"]]
    assert _synthetic_ids(rows) == set()


def test_nsda_training_bracket_is_removed():
    """The shipped demo roster resolves to School 1..School 7 and must go."""
    rows = [(2, f"School {i}") for i in range(1, 8)] + [(2, "Golden State")]
    assert _synthetic_ids(rows) == {2}


def test_small_tournament_not_condemned_by_one_label():
    """Three named entries is too little evidence to delete a whole bracket."""
    assert _synthetic_ids([(3, "School 1"), (3, "School 2"), (3, "Regis")]) == set()


def test_mixed_bracket_below_threshold_survives():
    """A real tournament carrying a minority of placeholder labels is kept."""
    rows = [(4, "School 1"), (4, "School 2"), (4, "Stuyvesant"),
            (4, "Brearley"), (4, "Dalton"), (4, "Regis")]
    assert _synthetic_ids(rows) == set()


@pytest.mark.parametrize("name", [
    "Staff 1", "Staff 2", "staff 10", "Coach 3", "Judge 7", "Demo 2", "Sample 1",
])
def test_tab_room_staff_is_junk(name):
    """"Staff 1" went 29-0 and held rank 1 of the PF all-time list."""
    from npdl_elo.publish import JUNK_DEBATER_RE
    assert JUNK_DEBATER_RE.search(name), f"{name} is a tab room placeholder"


@pytest.mark.parametrize("name", [
    "John Staff", "Staff Sergeant Wilson", "Amy Coach", "Judge Judy",
    "Staffan Olsson", "Demonte Wilson", "Samples Lee", "Staff", "Coach",
])
def test_real_names_containing_staff_survive(name):
    from npdl_elo.publish import JUNK_DEBATER_RE
    assert not JUNK_DEBATER_RE.search(name), f"{name} is a real name"


# --- Opaque numeric schools (LIFA) ------------------------------------------
#
# LIFA tabs entries as "9 BD" - school code then initials - so 281 real LD
# tournaments (Jericho, Schreiber, Syosset, Half Hollow Hills) arrive with
# schools "1".."21". The label is meaningless and gets nulled, but the pattern
# must never reach the synthetic-bracket test, which would delete them all.

@pytest.mark.parametrize("school", ["1", "9", "21", " 5 ", "100"])
def test_bare_number_is_opaque_not_placeholder(school):
    from npdl_elo.publish import OPAQUE_SCHOOL_RE, PLACEHOLDER_SCHOOL_RE
    assert OPAQUE_SCHOOL_RE.search(school)
    # Critical: must NOT condemn the tournament.
    assert not PLACEHOLDER_SCHOOL_RE.search(school), (
        f"{school!r} must not reach the synthetic-bracket test")


@pytest.mark.parametrize("school", [
    "Q300", "MS 50", "IS 278", "PS 161", "I.S.75", "M.S255",
    "1st Baptist", "A1", "Jericho", "Half Hollow Hills East",
])
def test_numeric_nyc_schools_survive(school):
    """New York City schools really are named by number; letters keep them safe."""
    from npdl_elo.publish import OPAQUE_SCHOOL_RE
    assert not OPAQUE_SCHOOL_RE.search(school), f"{school!r} is a real school"


# --- Recovering a school from an entry label --------------------------------
#
# Phase 2b recovers "<school> <name> & <name>" against the NPDL directory and
# nulls whatever it cannot match. That loses schools the directory never knew:
# a New York City UDL entry, "Q300 Farraj & Liang &", carries its school in
# plain sight. The linked debaters' own name tokens supply the boundary.

@pytest.mark.parametrize("raw,names,want", [
    ("Q300 Farraj & Liang &", {"farraj", "liang", "jasmine", "dalia"}, "Q300"),
    ("Lowell Chen & Wang", {"chen", "wang"}, "Lowell"),
    # Every token, not just the surname, or the forename survives as a school.
    ("Yorba Linda Jonathan Chi & Brian", {"jonathan", "chi", "brian"},
     "Yorba Linda"),
    # A label that is only names has no school in it, and NULL is the honest answer.
    ("Mayukha Talinki & Tanvi", {"mayukha", "talinki", "tanvi"}, None),
    # A recovered placeholder or opaque code is no better than nothing.
    ("School 4 Smith & Jones", {"smith", "jones"}, None),
    ("9 Smith & Jones", {"smith", "jones"}, None),
    ("Nothing Matches Here", {"zzz"}, None),
])
def test_school_recovered_at_name_boundary(raw, names, want):
    from npdl_elo.publish import _school_before_surname
    assert _school_before_surname(raw, names) == want


# --- The junk rule must see the bare name -----------------------------------
#
# display_name carries the school in parentheses. The junk rule is whole-name
# anchored - it has to be, because an unanchored version matched inside real
# names and removed ~510 real people - so the suffix defeated the anchor and
# "Staff 1 (PFBC Staff)" survived at rank 1 of the PF all-time list.

@pytest.mark.parametrize("decorated,bare", [
    ("Staff 1 (PFBC Staff)", "Staff 1"),
    ("Jasmine Liang (Q300)", "Jasmine Liang"),
    ("Na Kim (Lowell)", "Na Kim"),
    ("Test 3 (School 4)", "Test 3"),
    # An identity marker is not a parenthetical and must survive intact.
    ("Georgatos/Wang? #1146219", "Georgatos/Wang? #1146219"),
    ("Browne/Leung? #985322", "Browne/Leung? #985322"),
])
def test_undecorated_strips_only_the_parenthetical(decorated, bare):
    from npdl_elo.publish import _undecorated
    assert _undecorated(decorated) == bare


@pytest.mark.parametrize("decorated", ["Staff 1 (PFBC Staff)", "Test 3 (School 4)"])
def test_decorated_junk_is_caught(decorated):
    from npdl_elo.publish import JUNK_DEBATER_RE, _undecorated
    assert JUNK_DEBATER_RE.search(_undecorated(decorated))


@pytest.mark.parametrize("decorated", [
    "Jasmine Liang (Q300)", "Na Kim (Lowell)", "Georgatos/Wang? #1146219",
    "Dalia Farraj (Q300)", "Staffan Olsson (Lowell)",
])
def test_decorated_real_people_survive(decorated):
    from npdl_elo.publish import JUNK_DEBATER_RE, _undecorated
    assert not JUNK_DEBATER_RE.search(_undecorated(decorated))


# --- One school, several spellings ------------------------------------------

@pytest.mark.parametrize("a,b", [
    ("Menlo-Atherton", "MenloAtherton"),
    ("Menlo-Atherton", "Menlo Atherton"),
    ("H.H. Dow", "HHDow"),
    ("H.H. Dow", "HH Dow"),
    ("Harvard-Westlake", "HArVaRd WeStLaKe"),
    ("St Mary's", "St. Mary's"),
    ("Bishop O'Dowd", "Bishop ODowd"),
    ("De Soto", "DeSoto"),
])
def test_school_spellings_share_a_key(a, b):
    from npdl_elo.publish import _school_key
    assert _school_key(a) == _school_key(b)


@pytest.mark.parametrize("a,b", [
    # Distinct schools that must stay distinct.
    ("Menlo", "Menlo-Atherton"),
    ("Head-Royce", "Head Start"),
    ("St Francis", "St Frances"),
    ("Westfield", "Westfield/Watkinson"),
    ("Lynbrook", "Lynbrook South"),
])
def test_different_schools_keep_different_keys(a, b):
    from npdl_elo.publish import _school_key
    assert _school_key(a) != _school_key(b)


def test_variant_collapse_picks_the_commonest_spelling(tmp_path):
    """The page should show a name somebody actually typed."""
    import sqlite3
    from npdl_elo.publish import _collapse_school_variants
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE entries (school TEXT)")
    conn.execute("CREATE TABLE debaters (school TEXT)")
    for s in ["Menlo-Atherton"] * 5 + ["MenloAtherton"] * 2 + ["Menlo Atherton"]:
        conn.execute("INSERT INTO entries VALUES (?)", (s,))
    changed = _collapse_school_variants(conn)
    left = {r[0] for r in conn.execute("SELECT DISTINCT school FROM entries")}
    assert left == {"Menlo-Atherton"}
    assert changed == 2


# --- Camp and institute tournaments -----------------------------------------
#
# Real debates, but practice under instruction. The detector is split in two
# because a single pattern gets it wrong: "workshop" reads like a camp and is
# not, while "camp" as a whole word is reliable and catches winter camps that a
# summer-months rule would miss.

@pytest.mark.parametrize("name,start", [
    ("NSD Camp Tournament", "2020-07-01"),
    ("Public Forum Boot Camp Debates", "2025-07-01"),
    ("Michigan Summer Institute", "2012-08-01"),
    ("NDF Boston Intensive", "2019-07-01"),
    ("VBI Los Angeles", "2015-07-01"),
    ("National Symposium for Debate", "2014-08-01"),
    # Winter camps: caught by the word, not the month.
    ("Camp Smilodon", "2026-02-01"),
    ("Outreach x Win Winter Camp", "2026-01-01"),
    ("Excel Debate Winter Camp", "2020-12-01"),
    # No leading word boundary, or these are missed.
    ("Nueva Summercamp Xtravaganza", "2019-07-01"),
    ("Michigan Summer Institutes", "2015-08-01"),
])
def test_camp_tournaments_detected(name, start):
    from npdl_elo.publish import is_camp_tournament
    assert is_camp_tournament(name, start), f"{name} is a camp"


@pytest.mark.parametrize("name,start", [
    # "Workshop" is ordinary competition.
    ("TCFL Fall Open Speech Debate Workshop", "2025-10-01"),
    ("EastJackson Novice Workshop", "2020-10-01"),
    ("Tyler Legacy HS UIL Debate Meet Congress Workshop", "2025-10-01"),
    ("SADL 1st Middle School Debate Tournament Workshop", "2017-09-01"),
    # An organisation that runs a camp also runs real tournaments.
    ("The NDF Round Robin at Strake Jesuit", "2016-12-01"),
    # A camp acronym out of season is not a camp.
    ("NDF Invitational", "2019-11-01"),
    # Substrings must not fire.
    ("Campolindo Invitational", "2019-11-01"),
    ("Berkeley Invitational", "2019-02-01"),
    ("Harvard Invitational", "2020-02-01"),
    # The trailing boundary is what keeps the leading one unnecessary: each of
    # these continues with a word character after "camp".
    ("Pittsburgh NSDA Campus Tournament", "2019-07-01"),
    ("Big Cat Swing Online on NSDA Campus", "2019-07-01"),
    ("2023 Campbell Aloha Classic", "2023-07-01"),
    ("Robert D Nordyke Campus Invitational", "2019-07-01"),
    ("DEE Torneo Campeon", "2019-07-01"),
    ("Campolindo Parli Party", "2019-07-01"),
])
def test_real_tournaments_are_not_camps(name, start):
    from npdl_elo.publish import is_camp_tournament
    assert not is_camp_tournament(name, start), f"{name} is real competition"


# --- Season ranks are assigned in two batches -------------------------------
#
# A season rating is dominated by whatever the debater CARRIED IN until they
# have played enough of the season to move it. Public forum's 2025-26 season was
# topped by a two-round entry whose season peak was identical to his career peak
# - earned entirely in previous years. The settled batch is ranked first and is
# what every surface shows; thin records are ranked after it and flagged, rather
# than dropped, so a profile page still has a number.

def _rank_two_batches(rows, min_rounds=10):
    """Mirror of the ranking in report.season_leaderboard."""
    rows = sorted(rows, key=lambda r: -r["peak"])
    settled = [r for r in rows if r["rounds"] >= min_rounds]
    thin = [r for r in rows if r["rounds"] < min_rounds]
    for i, r in enumerate(settled, 1):
        r["rank"], r["provisional"] = i, 0
    for i, r in enumerate(thin, len(settled) + 1):
        r["rank"], r["provisional"] = i, 1
    return settled + thin


def test_thin_season_ranks_below_every_settled_one():
    """The 2-round carry-in must not outrank a full season."""
    out = _rank_two_batches([
        {"name": "carry-in", "peak": 2231.3, "rounds": 2},
        {"name": "full",     "peak": 2203.8, "rounds": 15},
        {"name": "fuller",   "peak": 2202.2, "rounds": 78},
    ])
    assert [r["name"] for r in out] == ["full", "fuller", "carry-in"]
    assert [r["rank"] for r in out] == [1, 2, 3]
    assert [r["provisional"] for r in out] == [0, 0, 1]


def test_settled_batch_is_ordered_by_peak():
    out = _rank_two_batches([
        {"name": "a", "peak": 2100.0, "rounds": 40},
        {"name": "b", "peak": 2200.0, "rounds": 12},
        {"name": "c", "peak": 2150.0, "rounds": 99},
    ])
    assert [r["name"] for r in out] == ["b", "c", "a"]
    assert all(r["provisional"] == 0 for r in out)


def test_thin_records_keep_a_rank_rather_than_being_dropped():
    out = _rank_two_batches([{"name": "x", "peak": 1900.0, "rounds": 3}])
    assert len(out) == 1 and out[0]["rank"] == 1 and out[0]["provisional"] == 1


def test_exactly_at_the_minimum_counts_as_settled():
    out = _rank_two_batches([{"name": "x", "peak": 1900.0, "rounds": 10}])
    assert out[0]["provisional"] == 0


def test_the_floor_stays_low_because_the_statistic_does_the_work():
    """Hiding a thin record does not make it correct; the estimator places it."""
    from npdl_elo.report import SEASON_RANK_MIN
    assert SEASON_RANK_MIN == 10


def test_world_schools_is_not_parli_and_wsdc_typed_parli_is():
    from npdl_elo import config
    assert config.classify_format("World Schools Debate", "WSD", "debate") is None
    assert config.classify_format("Varsity World Schools", "WSD", "wsdc") is None
    assert config.classify_format("Parliamentary", "PAR", "wsdc") == "parli"
    assert config.classify_format("Novice Parliamentary", "NPAR", "wsdc") == "parli"


def test_an_event_of_mostly_one_person_entries_is_not_parli():
    from npdl_elo import discover
    dump = {
        "name": "Harvard Westlake Parli Debates",
        "categories": [{"name": "Debate", "events": [
            {"id": 5, "name": "HW Round Robin", "abbr": "RR", "type": "debate",
             "rounds": [{"id": 1}]}]}],
        "schools": [{"entries": [
            {"event": 5, "students": [{"id": i}]} for i in range(8)
        ] + [{"event": 5, "students": [{"id": 90}, {"id": 91}]}]}],
    }
    ok, events = discover._tournament_events(dump, "parli")
    assert not ok and events == []
    dump["schools"][0]["entries"] = [
        {"event": 5, "students": [{"id": i}, {"id": i + 100}]} for i in range(8)]
    ok, events = discover._tournament_events(dump, "parli")
    assert ok and [e["event_id"] for e in events] == [5]


# --- `site` is format-aware: which dist directory, which bundle ------------

def test_site_dist_keeps_parlis_original_path():
    from npdl_elo import cli
    assert cli._site_dist("parli") == config.ROOT / "site" / "dist"


def test_site_dist_is_a_sibling_directory_for_every_other_format():
    from npdl_elo import cli
    for fmt in ("ld", "pf", "policy", "apda", "npda"):
        d = cli._site_dist(fmt)
        assert d == config.ROOT / "site" / f"dist-{fmt}"
        assert d != cli._site_dist("parli")


def test_an_unknown_format_is_refused_before_any_command_runs():
    from npdl_elo import cli
    with pytest.raises(SystemExit):
        cli.main(["--format", "worlds", "site"])


def _load_site_build():
    """Import site/build.py as a module, without running its pipeline.

    site/ ships no __init__.py - it is a script, not a package - and it is
    always invoked as a subprocess, never imported, so this is only for the
    test: it lets the argparser be checked without touching the network
    (vendor_react) or requiring a real bundle.json (shell/data), neither of
    which runs just from exec'ing the module body.
    """
    import importlib.util
    path = config.ROOT / "site" / "build.py"
    spec = importlib.util.spec_from_file_location("site_build_under_test", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_site_build_defaults_to_the_parli_bundle_and_dist():
    site_build = _load_site_build()
    args = site_build.build_argparser().parse_args([])
    assert args.dist == site_build.DIST
    assert args.bundle == site_build.BUNDLE
    assert args.dist.name == "dist"


def test_site_build_accepts_a_bundle_and_dist_override():
    from pathlib import Path
    site_build = _load_site_build()
    args = site_build.build_argparser().parse_args(
        ["--bundle", "data/ld/bundle.json", "--dist", "site/dist-ld"])
    assert args.dist == Path("site/dist-ld")
    assert args.bundle == Path("data/ld/bundle.json")


# --- report.format_summary: the report block's shape ------------------------

def test_format_summary_reads_published_tables_and_reuses_leaderboard_for_top(
    tmp_path, monkeypatch,
):
    """format_summary must not reimplement `rank`'s ordering.

    The headline counts come straight from the tables `publish` just wrote, so
    they are checked against hand-inserted rows; the top list is checked by
    substituting a fake `leaderboard` and asserting format_summary calls it
    with the arguments `rank` itself would use (open division, the same
    min_games), rather than replaying the Elo engine a second, possibly
    different, way.
    """
    from npdl_elo import publish as publish_mod
    from npdl_elo.ratings import EloParams

    config.set_format("ld")
    conn = db.init(tmp_path / "ld.sqlite", fmt="ld")
    conn.executescript(publish_mod.CLEAN_SCHEMA)
    conn.execute("INSERT INTO tournaments VALUES (1,'A','a','2019-03-01',2019,'C','OR','x')")
    conn.execute("INSERT INTO tournaments VALUES (2,'B','b','2024-11-01',2024,'C','OR','x')")
    conn.execute("INSERT INTO events VALUES (1,1,'Varsity LD','VLD','cat','open','ld')")
    conn.execute("INSERT INTO rounds VALUES (1,1,1,'Round 1','prelim','2019-03-01',1,0)")
    conn.execute(
        "INSERT INTO matches (round_id,event_id,tourn_id,section_id,gov_entry,"
        "opp_entry,gov_ballots,opp_ballots,n_ballots,gov_score,gov_points,"
        "opp_points,sort_key) VALUES (1,1,1,1,1,2,1,0,1,1.0,NULL,NULL,'k')"
    )
    conn.execute("INSERT INTO debater_ratings (person_id, name, name_certain)"
                 " VALUES (1,'Real Person',1)")
    conn.execute("INSERT INTO debater_ratings (person_id, name, name_certain)"
                 " VALUES (2,'Debater 2',0)")
    conn.commit()

    calls = []

    def fake_leaderboard(conn_, matches_, params_, min_games=10, limit=100,
                         division=None, **kw):
        calls.append({"min_games": min_games, "limit": limit, "division": division})
        return ["sentinel-top"]

    monkeypatch.setattr(report, "leaderboard", fake_leaderboard)

    summary = report.format_summary(conn, [], EloParams(), top=5)

    assert summary["format"] == "ld"
    assert summary["label"] == "Lincoln-Douglas"
    assert summary["tournaments"] == 2
    assert summary["matches"] == 1
    assert summary["debaters"] == 2
    assert summary["name_uncertain"] == 1
    assert summary["season_min"] == 2019
    assert summary["season_max"] == 2024
    assert summary["team_size"] == 1
    assert summary["sides"] == ["Affirmative", "Negative"]
    assert summary["top"] == ["sentinel-top"]
    assert calls == [{"min_games": 10, "limit": 5, "division": "open"}]


def test_format_summary_raises_rather_than_guess_when_publish_never_ran(tmp_path):
    """No debater_ratings table means no one has published this database yet.

    A count of 0 there would look like an honest answer instead of a database
    nobody has run `publish` against, so this fails loudly instead.
    """
    from npdl_elo.ratings import EloParams

    config.set_format("pf")
    conn = db.init(tmp_path / "pf.sqlite", fmt="pf")
    with pytest.raises(sqlite3.OperationalError):
        report.format_summary(conn, [], EloParams())
