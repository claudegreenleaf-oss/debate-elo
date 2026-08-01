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
