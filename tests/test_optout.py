"""data/optout.txt, honoured end to end: publish, then the bundle.

Built against the same synthetic-database helpers test_publish.py uses, so a
full clean() + publish() + bundle.build() runs exactly as it would in
production, rather than testing optout.py's functions in isolation. The
question these tests answer is the one the brief asks for a test on: is a
listed person actually absent from every bundle key, including history,
search codes and results - not just from debater_ratings.
"""
from __future__ import annotations

import pytest

from npdl_elo import bundle, db, optout, publish, search
from npdl_elo.ratings import EloParams
from tests.test_publish import add_match, add_tournament


@pytest.fixture()
def conn(tmp_path):
    c = db.init(tmp_path / "p.sqlite")
    yield c
    c.close()


def two_person_teams(conn):
    """Person 1 (with partner 2) faces person 3 (with partner 4), eleven
    rounds, so everyone clears every rounds-based gate the tables use."""
    add_tournament(conn, 1, "Cal Parli Invitational")
    for i in range(1, 12):
        add_match(conn, 1, i, [1, 2], [3, 4], gov_score=1.0 if i % 2 else 0.0)
    conn.commit()


def write_optout(path, *lines):
    path.write_text("\n".join(lines) + "\n")


def test_resolve_matches_by_id_and_by_exact_name(conn, tmp_path):
    two_person_teams(conn)
    conn.execute("UPDATE debaters SET display_name='Alice A' WHERE person_id=1")
    conn.commit()
    p = tmp_path / "optout.txt"
    write_optout(p, "1\tby id", "Name3\tby name")
    resolved = optout.resolve(conn, path=p)
    assert resolved == {1: "by id", 3: "by name"}


def test_an_ambiguous_name_raises_rather_than_guessing(conn, tmp_path):
    two_person_teams(conn)
    conn.execute("UPDATE debaters SET display_name='Same Name' WHERE person_id IN (1,3)")
    conn.commit()
    p = tmp_path / "optout.txt"
    write_optout(p, "Same Name\tambiguous")
    with pytest.raises(ValueError, match="matches 2 different person ids"):
        optout.resolve(conn, path=p)


def test_a_name_matching_nobody_is_skipped_not_raised(conn, tmp_path, caplog):
    two_person_teams(conn)
    p = tmp_path / "optout.txt"
    write_optout(p, "Nobody Here\ttypo probably")
    resolved = optout.resolve(conn, path=p)
    assert resolved == {}


def test_resolution_is_cached_after_the_name_field_is_scrubbed(conn, tmp_path):
    """The second run of resolve() must still find person 1, even though the
    first run's scrub_identity() already overwrote their display_name - this
    is the whole reason optout_resolved exists rather than re-matching the
    name on every publish."""
    two_person_teams(conn)
    conn.execute("UPDATE debaters SET display_name='Alice A' WHERE person_id=1")
    conn.commit()
    p = tmp_path / "optout.txt"
    write_optout(p, "Alice A\tfirst pass")
    first = optout.resolve(conn, path=p)
    assert first == {1: "first pass"}
    optout.scrub_identity(conn, first)
    assert conn.execute(
        "SELECT display_name FROM debaters WHERE person_id=1"
    ).fetchone()[0] == "Withdrawn debater"

    second = optout.resolve(conn, path=p)
    assert second == {1: "first pass"}


def test_publish_honours_an_explicit_optout_id_set(conn, monkeypatch, tmp_path):
    """publish.publish() calls optout.resolve(conn) with the DEFAULT path
    (data/optout.txt). Pointed at a temp file via monkeypatch so the test
    does not depend on - or mutate - the repository's real opt-out list."""
    two_person_teams(conn)
    p = tmp_path / "optout.txt"
    write_optout(p, "1\trequested removal")
    monkeypatch.setattr(optout, "OPTOUT_FILE", p)

    publish.clean(conn)
    facts = publish.publish(conn, EloParams())

    assert facts["optout_honoured"] == 1
    assert conn.execute(
        "SELECT COUNT(*) FROM debater_ratings WHERE person_id=1"
    ).fetchone()[0] == 0
    assert conn.execute(
        "SELECT COUNT(*) FROM partnerships WHERE person_a=1 OR person_b=1"
    ).fetchone()[0] == 0
    # Person 2 (their partner) is untouched: the partnership between 3 and 4
    # only vanishes because ITS members are not opted out - person 2 alone,
    # partnered with an opted-out person, is a pair_locked rating and stays.
    assert conn.execute(
        "SELECT display_name FROM debaters WHERE person_id=1"
    ).fetchone()[0] == "Withdrawn debater"
    assert conn.execute(
        "SELECT school FROM debaters WHERE person_id=1"
    ).fetchone()[0] is None
    # Their opponents' matches were NOT removed - person 3 and 4 still show
    # eleven rounds each, which is the whole point of scrubbing identity
    # rather than deleting the round.
    assert conn.execute(
        "SELECT rounds FROM debater_ratings WHERE person_id=3"
    ).fetchone()[0] == 11

    b = bundle.build(conn, EloParams())
    debater_ids = {r[0] for r in b["debaters"]["rows"]}
    assert 1 not in debater_ids, "removed from the bundle's debaters table"
    assert 1 not in b["history"], "removed as a history key"
    # But still present as an OPPONENT inside person 3's own history - the
    # match itself is real and person 3's record of who they played is not
    # rewritten.
    opp_ids = {o for r in b["history"][3] for o in r[5]}
    assert 1 in opp_ids

    codes_pairs = {(r[0], r[1]) for r in b["search"]["codes"]["rows"]}
    assert not any(1 in pair for pair in codes_pairs), (
        "an entry code naming the opted-out person must not survive into search")
    for row in b["search"]["rounds"]["rows"]:
        assert 1 not in row[3] and 1 not in row[4], (
            "an elimination-round reference must not carry the opted-out id")

    results = b["results"]
    seen_withdrawn = False
    for key, rows in results.items():
        if key == "recap":
            # the recap is checked on its own below; it is not a row list
            continue
        for row in rows:
            assert 1 not in row[2], "no id in a results row's person list"
            if "Withdrawn debater" in row[0]:
                seen_withdrawn = True
    assert seen_withdrawn, "the round they played should still show up, relabelled"
    for rec in results["recap"].values():
        assert all(r[0] != 1 for r in rec["gains"] + rec["losses"] + rec["debuts"])
        for r in rec["upsets"]:
            assert 1 not in r[3] and 1 not in r[4]
        for _division, _label, _school, pids in rec["champions"]:
            assert 1 not in pids
