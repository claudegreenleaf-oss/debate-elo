"""Name resolution from partnership labels."""
from __future__ import annotations

import pytest

from npdl_elo import db, identity


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "i.sqlite")
    c.execute("INSERT INTO tournaments VALUES (1,'T','t','2024-10-01',2024,'C','CA','x')")
    c.execute("INSERT INTO events VALUES (10,1,'Open Parli','PAR','cat','open','parli')")
    yield c
    c.close()


def add_entry(conn, entry_id, code, name, people):
    conn.execute(
        "INSERT INTO entries VALUES (?,?,?,?,?,?)",
        (entry_id, 1, 10, code, name, code.rsplit(" ", 1)[0]),
    )
    for pid in people:
        conn.execute("INSERT OR IGNORE INTO debaters (person_id) VALUES (?)", (pid,))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (entry_id, pid))


def names(conn):
    return {r["person_id"]: r["last_name"] for r in conn.execute("SELECT * FROM debaters")}


def test_surname_parsing():
    assert identity._surnames("Adl-Tabatabai & Liu") == ["Adl-Tabatabai", "Liu"]
    assert identity._surnames("Vera Geshev") == ["Geshev"]
    assert identity._surnames("Smith and Jones") == ["Smith", "Jones"]
    assert identity._surnames("Goyal, Tiwari") == ["Goyal", "Tiwari"]
    assert identity._surnames(None) == []


def test_partner_change_identifies_both(conn):
    """Alice partners Bob then Carol; the intersection of labels is 'Alice'."""
    add_entry(conn, 1, "Nueva AB", "Alice & Bob", [100, 200])
    add_entry(conn, 2, "Nueva AC", "Alice & Carol", [100, 300])
    identity.resolve_all(conn)
    n = names(conn)
    assert n[100] == "Alice"
    assert n[200] == "Bob"      # by elimination on entry 1
    assert n[300] == "Carol"    # by elimination on entry 2


def test_elimination_cascades(conn):
    """A pair that never splits is still resolved once one of them is known."""
    add_entry(conn, 1, "X AB", "Alice & Bob", [100, 200])
    add_entry(conn, 2, "X AC", "Alice & Carol", [100, 300])
    add_entry(conn, 3, "X BD", "Bob & Dave", [200, 400])
    identity.resolve_all(conn)
    n = names(conn)
    assert n[400] == "Dave"


def test_unresolvable_pair_is_flagged(conn):
    """Two debaters who only ever partner each other cannot be told apart."""
    add_entry(conn, 1, "X AB", "Alice & Bob", [100, 200])
    identity.resolve_all(conn)
    rows = {r["person_id"]: r["display_name"] for r in conn.execute("SELECT * FROM debaters")}
    assert rows[100].endswith("?") or "?" in rows[100]
    assert rows[200] != rows[100]


def test_school_is_most_common(conn):
    add_entry(conn, 1, "Nueva AB", "Alice & Bob", [100, 200])
    add_entry(conn, 2, "Nueva AC", "Alice & Carol", [100, 300])
    add_entry(conn, 3, "Other AD", "Alice & Dave", [100, 400])
    identity.resolve_all(conn)
    row = conn.execute("SELECT school FROM debaters WHERE person_id=100").fetchone()
    assert row["school"] == "Nueva"


def test_resolve_all_reports_named_count(conn):
    add_entry(conn, 1, "X AB", "Alice & Bob", [100, 200])
    add_entry(conn, 2, "X AC", "Alice & Carol", [100, 300])
    assert identity.resolve_all(conn) == 3


def test_contradictory_labels_do_not_crash(conn):
    """A misspelled entry label must not wipe out an identity."""
    add_entry(conn, 1, "X AB", "Alice & Bob", [100, 200])
    add_entry(conn, 2, "X AC", "Alise & Carol", [100, 300])
    identity.resolve_all(conn)
    assert names(conn)[100] is not None


# --- registration residue in names -------------------------------------------

def test_clean_name_strips_tab_room_residue():
    assert identity.clean_name("*Aditi Rao") == "Aditi Rao"
    assert identity.clean_name("Micah23 Huang") == "Micah Huang"
    assert identity.clean_name("O´Connor") == "O'Connor"
    assert identity.clean_name("O’Connor") == "O'Connor"
    assert identity.clean_name("185122 185122") is None
    assert identity.clean_name("  ") is None
    assert identity.clean_name(None) is None


def test_surnames_ignore_glued_graduation_years():
    assert identity._surnames("Micah23 Huang & *Rao") == ["Huang", "Rao"]


# --- stable ids for split careers --------------------------------------------

def test_synthetic_ids_are_deterministic_and_out_of_tabroom_range():
    a = identity.synthetic_id(1209496, 2026)
    assert a == identity.synthetic_id(1209496, 2026)
    assert a != identity.synthetic_id(1209496, 2025)
    assert a >= identity.SYNTHETIC_ID_BASE
    assert identity.synthetic_id(1_999_999, 2099) < 2 * identity.SYNTHETIC_ID_BASE


def _career(conn, pid, seasons, school="Sch", name="Grace Kim"):
    conn.execute("INSERT OR IGNORE INTO debaters (person_id, display_name, last_name,"
                 " school) VALUES (?,?,?,?)", (pid, name, name.split()[-1], school))
    for season in seasons:
        tid = pid * 100 + season
        conn.execute("INSERT OR IGNORE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                     (tid, f"T{tid}", f"t{tid}", f"{season}-10-01", season, "C", "CA", "x"))
        conn.execute("INSERT OR IGNORE INTO events VALUES (?,?,?,?,?,?,?)",
                     (tid * 10, tid, "Open Parli", "PAR", "cat", "open", "parli"))
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                     (tid, tid, tid * 10, f"{school} GK", name, school))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (tid, pid))


def test_a_split_career_gets_the_same_id_on_every_build(conn):
    _career(conn, 77, (2013, 2014, 2025))
    conn.commit()
    assert identity.split_discontinuous_careers(conn) == 1
    late = conn.execute(
        "SELECT person_id FROM entry_debaters WHERE entry_id=?", (77 * 100 + 2025,)
    ).fetchone()[0]
    assert late == identity.synthetic_id(77, 2025)
    # Running again on the split result must not split the split.
    assert identity.split_discontinuous_careers(conn) == 0


# --- the transfer rule's gap guard --------------------------------------------

def _two_accounts(conn, gap_years):
    """Same full name, same state, different schools, never met."""
    for pid, school, year in ((77, "Alpha", 2014), (78, "Beta", 2014 + gap_years)):
        tid = pid * 10
        conn.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                     (tid, f"T{tid}", f"t{tid}", f"{year}-10-01", year, "C", "CA", "x"))
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                     (tid * 10, tid, "Open Parli", "PAR", "cat", "open", "parli"))
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                     (tid, tid, tid * 10, f"{school} KL", "Li & Other", school))
        conn.execute("INSERT INTO debaters (person_id, display_name, last_name,"
                     " school, first_seen, last_seen) VALUES (?,?,?,?,?,?)",
                     (pid, "Kevin Li", "Li", school, f"{year}-10-01", f"{year}-11-01"))
        conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (tid, pid))
        conn.execute("INSERT INTO students VALUES (?,?,?,?)", (pid, "Kevin", "Li", pid))
    # Kevin Li is a common name: many Lis, many Kevins, in the roster.
    for i, (first, last) in enumerate((("Amy", "Li"), ("Bo", "Li"), ("Cy", "Li"),
                                       ("Kevin", "Wu"), ("Kevin", "Xu"), ("Kevin", "Yu"))):
        conn.execute("INSERT INTO students VALUES (?,?,?,?)", (900 + i, first, last, 1))
    conn.commit()


def test_a_transfer_after_one_season_off_still_merges(conn):
    _two_accounts(conn, 1)
    assert identity.merge_duplicate_accounts(conn)


def test_a_namesake_years_later_at_another_school_is_not_a_transfer(conn):
    """Kevin Li of Canyon Crest 2014 is not Kevin Li of Evergreen 2017."""
    _two_accounts(conn, 3)
    assert identity.merge_duplicate_accounts(conn) == []


def test_a_rare_name_survives_the_gap(conn):
    """Zach Fleesler of Anderson (middle school) is Zach Fleesler of Trinity."""
    _two_accounts(conn, 3)
    conn.execute("UPDATE students SET first='Zach', last='Fleesler' WHERE person_id IN (77, 78)")
    conn.commit()
    assert identity.merge_duplicate_accounts(conn)


# --- roster initials are season-bound -----------------------------------------

def _lees(conn, monkeypatch, teams):
    from npdl_elo import rankings
    monkeypatch.setattr(rankings, "all_teams", lambda refresh=False: teams)
    for pid, seasons in ((77, (2015, 2016)), (78, (2024, 2025))):
        conn.execute("INSERT INTO debaters (person_id, display_name, last_name, school)"
                     " VALUES (?,?,?,?)", (pid, "Lee (Los Altos)", "Lee", "Los Altos"))
        for season in seasons:
            tid = pid * 100 + season
            conn.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                         (tid, f"T{tid}", f"t{tid}", f"{season}-10-01", season, "C", "CA", "x"))
            conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                         (tid * 10, tid, "Open Parli", "PAR", "cat", "open", "parli"))
            conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                         (tid, tid, tid * 10, "Los Altos LX", "Lee & Xu", "Los Altos"))
            conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (tid, pid))
    conn.commit()


def _team(season, p1):
    return {"season": season, "school": "Los Altos", "partner_1": p1,
            "partner_2": "Xu", "region": "", "points": None, "rank": None}


def test_an_initial_is_borrowed_only_from_the_debaters_own_seasons(conn, monkeypatch):
    _lees(conn, monkeypatch, [_team(2015, "R. C. Lee"), _team(2024, "J. Lee")])
    assert identity.apply_roster_initials(conn) == 2
    got = dict(conn.execute("SELECT person_id, display_name FROM debaters"))
    assert got[77] == "R. C. Lee (Los Altos)"
    assert got[78] == "J. Lee (Los Altos)"


def test_one_initial_for_two_concurrent_namesakes_goes_to_neither(conn, monkeypatch):
    conn.execute("INSERT INTO debaters (person_id, display_name, last_name, school)"
                 " VALUES (79,'Lee (Los Altos)','Lee','Los Altos')")
    conn.execute("INSERT INTO tournaments VALUES (7915,'T','t','2015-10-01',2015,'C','CA','x')")
    conn.execute("INSERT INTO events VALUES (79150,7915,'Open Parli','PAR','cat','open','parli')")
    conn.execute("INSERT INTO entries VALUES (7915,7915,79150,'Los Altos LY','Lee & Yi','Los Altos')")
    conn.execute("INSERT INTO entry_debaters VALUES (7915,79)")
    _lees(conn, monkeypatch, [_team(2015, "R. C. Lee")])
    identity.apply_roster_initials(conn)
    got = dict(conn.execute("SELECT person_id, display_name FROM debaters"))
    assert got[77] == "Lee (Los Altos)" and got[79] == "Lee (Los Altos)"


def test_a_full_name_is_never_replaced_by_an_initial(conn, monkeypatch):
    _lees(conn, monkeypatch, [_team(2015, "R. C. Lee")])
    conn.execute("UPDATE debaters SET display_name='Rachel Lee (Los Altos)' WHERE person_id=77")
    conn.commit()
    identity.apply_roster_initials(conn)
    assert conn.execute("SELECT display_name FROM debaters WHERE person_id=77"
                        ).fetchone()[0] == "Rachel Lee (Los Altos)"


# --- a whole team registered afresh out of region ------------------------------

def _travelling_team(conn):
    """Small and Shulman of HN (CT) get one-day twins at a PA tournament."""
    def tourn(tid, state, start, season):
        conn.execute("INSERT INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
                     (tid, f"T{tid}", f"t{tid}", start, season, "C", state, "x"))
        conn.execute("INSERT INTO events VALUES (?,?,?,?,?,?,?)",
                     (tid * 10, tid, "Open Parli", "PAR", "cat", "open", "parli"))
    def entry(eid, tid, school, people, label):
        conn.execute("INSERT INTO entries VALUES (?,?,?,?,?,?)",
                     (eid, tid, tid * 10, f"{school} SS", label, school))
        for pid in people:
            conn.execute("INSERT INTO entry_debaters VALUES (?,?)", (eid, pid))
    def person(pid, first, last, school, seen_from, seen_to):
        conn.execute("INSERT INTO debaters (person_id, display_name, last_name, school,"
                     " first_seen, last_seen) VALUES (?,?,?,?,?,?)",
                     (pid, f"{first} {last}", last, school, seen_from, seen_to))
        conn.execute("INSERT INTO students VALUES (?,?,?,?)", (pid, first, last, pid))
    person(77, "Benjamin", "Small", "HN", "2015-09-18", "2017-09-15")
    person(78, "Maxwell", "Shulman", "HN", "2015-09-18", "2017-09-15")
    person(87, "Benjamin", "Small", "Westfield Academy", "2016-02-13", "2016-02-13")
    person(88, "Maxwell", "Shulman", "Westfield Academy", "2016-02-13", "2016-02-13")
    for tid, start in ((11, "2015-09-18"), (12, "2016-09-16"), (13, "2017-09-15")):
        tourn(tid, "CT", start, int(start[:4]))
        entry(tid, tid, "HN", [77, 78], "Small & Shulman")
    tourn(20, "PA", "2016-02-13", 2015)
    entry(20, 20, "Westfield Academy", [87, 88], "Small & Shulman")
    conn.commit()


def test_a_team_registered_afresh_out_of_region_is_the_same_team(conn):
    _travelling_team(conn)
    merged = set(identity.merge_duplicate_accounts(conn))
    assert merged == {(77, 87), (78, 88)}


def test_a_lone_out_of_region_namesake_is_still_left_alone(conn):
    _travelling_team(conn)
    # Take the partner's twin away: Small's namesake now travelled with a stranger.
    conn.execute("INSERT INTO debaters (person_id, display_name, last_name, school,"
                 " first_seen, last_seen) VALUES (99,'Someone Else','Else',"
                 "'Westfield Academy','2016-02-13','2016-02-13')")
    conn.execute("UPDATE entry_debaters SET person_id=99 WHERE person_id=88")
    conn.commit()
    assert identity.merge_duplicate_accounts(conn) == []
