"""Regressions for specific real tournaments that exposed bugs during
reconciliation against the NPDL's own rank sheets (see the wave-2 report).

These read the actual cached dump for each tourn_id, so they only run when
that dump is present (a fresh checkout without the shared cache skips them
rather than failing) - the fixture IS the real data, not a hand-built stand-in,
per the reconciliation instructions.
"""
from __future__ import annotations

import pytest

from npdl_elo import config, db, fetch
from npdl_elo import npdl_points as pts
from npdl_elo import npdl_points_db as db2


def _has_dump(tourn_id: int) -> bool:
    try:
        return fetch.tournament_dump(tourn_id) is not None
    except Exception:
        return False


@pytest.fixture()
def conn():
    c = db.connect(config.db_path())
    yield c
    c.close()


NYPDL_SEPT_2025 = 36640          # "NYPDL September OL", event 344056
NYPDL_SEPT_2025_EVENT = 344056


pytestmark = pytest.mark.skipif(
    not _has_dump(NYPDL_SEPT_2025),
    reason="real tournament dump not present in this checkout's cache",
)


def test_first_elim_size_unions_a_flighted_first_round():
    """rank_2025_751701561_1.csv gives this tournament's Open Elim Field as
    11. The first elim round was split into two Tabroom Round records
    ("7" and "9", 3 matches / room each) with a narrower round ("10", 1
    match) recorded between them - seq order alone gave 6, not 11."""
    dump = fetch.tournament_dump(NYPDL_SEPT_2025)
    assert dump is not None
    conn = db.connect(config.db_path())
    size = db2.first_elim_size(conn, NYPDL_SEPT_2025_EVENT, dump)
    assert size == 11


def test_phantom_same_school_pairing_is_not_left_unscored():
    """Entries 6633234 and 6633236 (both "Washington JI"/"Washington KP",
    same school) were paired in round 1380083; Tabroom recorded the section
    as `bye=1` with both ballots scored winloss=0 - no judge decision, a
    same-school walkover (XXI.5.A). 6633236 continues to round 1380085 and
    is the winner; 6633234 has no further match and used to be misreported
    as "won with no further round" (it did NOT win - it was walked over)."""
    dump = fetch.tournament_dump(NYPDL_SEPT_2025)
    conn = db.connect(config.db_path())
    results = db2.entry_elim_results(conn, NYPDL_SEPT_2025_EVENT, dump)
    walked_over, continues = 6633234, 6633236
    assert results[walked_over].value is not None
    assert results[walked_over].value == pts.ELIM_VALUE["quarters"]
    assert continues in results  # has its own, independently-earned result


def test_forfeit_vs_bye_distinction_on_a_real_field():
    """rank_2025_751701561_1.csv gives the Harvard Season Opener's Open
    Field as 78 of 80 registered entries. Two entries received a genuine
    BYE (no opponent, `bye=1`) in an early round and must still count;
    two others were flagged `forfeit=1` in 2+ rounds and must not."""
    tourn_id, event_id = 35413, None
    conn = db.connect(config.db_path())
    row = conn.execute(
        "SELECT event_id FROM events WHERE tourn_id=? AND division='open'", (tourn_id,)
    ).fetchone()
    if row is None:
        pytest.skip("Harvard Season Opener not in this checkout's database")
    event_id = row["event_id"]
    dump = fetch.tournament_dump(tourn_id)
    all_entries = {r["entry_id"] for r in conn.execute(
        "SELECT entry_id FROM entries WHERE event_id=?", (event_id,))}
    eligible = db2.eligible_entries(conn, event_id, 5, dump)
    assert len(all_entries) == 80
    assert len(eligible) == 78


def _open_event(conn, tourn_id: int) -> int:
    row = conn.execute(
        "SELECT event_id FROM events WHERE tourn_id=? AND division='open'"
        " ORDER BY event_id", (tourn_id,)).fetchone()
    if row is None:
        pytest.skip(f"tournament {tourn_id} not in this checkout's database")
    return row["event_id"]


def test_field_size_follows_the_published_results_list(conn):
    """Jack Howe 2025 (tourn 33098). 36 entries debate prelims 1 to 5 and 34
    debate prelim 6; Tabroom publishes 34 final places and the NPDL's
    tournament tab gives the Open Field as 34. No forfeit rule sees this -
    the two teams that left have no forfeit-flagged ballot anywhere - so the
    published list is what the field size follows."""
    tourn_id, event_id = 33098, 308186
    dump = fetch.tournament_dump(tourn_id)
    assert len(db2.entries_with_a_real_ballot(dump, event_id)) == 36
    assert len(db2.published_entries(dump, event_id)) == 34
    assert db2.field_size(conn, event_id, 6, dump) == 34


def test_field_size_uses_the_published_count_even_where_ingest_is_short(conn):
    """Ridge Debates 2025 (tourn 36511). Tabroom publishes 56 final places,
    which is the sheet's Open Field, but only 4 of its entries survived
    ingest. The count is the league's, so it must not be clipped to what we
    hold; `eligible_entries` still returns only the 4 we can score."""
    tourn_id = 36511
    event_id = _open_event(conn, tourn_id)
    dump = fetch.tournament_dump(tourn_id)
    assert db2.field_size(conn, event_id, 0, dump) == 56
    assert len(db2.eligible_entries(conn, event_id, 0, dump)) == 4


def test_a_partial_results_table_is_rejected_for_the_field(conn):
    """Yale 2024 (tourn 30675) publishes final places for 18 of the 56
    entries that debated a prelim - it published the break, not the field.
    The NPDL's Open Field is 57. Taking that table at face value would give
    18, so `published_entries` drops it and the real-ballot fallback runs."""
    tourn_id = 30675
    event_id = _open_event(conn, tourn_id)
    dump = fetch.tournament_dump(tourn_id)
    assert len(db2._published_results(dump, event_id)) == 18
    assert db2.published_entries(dump, event_id) is None
    assert db2.field_size(conn, event_id, 0, dump) == 56


def test_real_ballot_fallback_drops_only_the_team_that_never_debated(conn):
    """Stephen Stewart 2025 (tourn 33088) novice division, which publishes no
    results table. 24 entries are registered: one forfeited round 1 and then
    vanished from the pairings, one forfeited three of five rounds but debated
    the other two, one forfeited the last round only. The NPDL's N/JV Field is
    23, so only the team that never debated comes out."""
    tourn_id = 33088
    row = conn.execute(
        "SELECT event_id FROM events WHERE tourn_id=? AND division='novice'",
        (tourn_id,)).fetchone()
    if row is None:
        pytest.skip("Stephen Stewart novice division not in this database")
    event_id = row["event_id"]
    dump = fetch.tournament_dump(tourn_id)
    assert db2._published_results(dump, event_id) is None
    assert len(db2.entries_with_a_real_ballot(dump, event_id)) == 23
    assert db2.field_size(conn, event_id, 5, dump) == 23


def test_absence_from_a_round_is_not_a_forfeit(conn):
    """SDIVSL Opener 2025 (tourn 36796) open division, no results table. 15 of
    its 38 entries do not appear in round 4 at all and two miss two rounds
    each. The NPDL's Open Field is all 38, so missing a round must not be read
    as the forfeit XXI.2.A means."""
    tourn_id = 36796
    event_id = _open_event(conn, tourn_id)
    dump = fetch.tournament_dump(tourn_id)
    forfeits = db2._prelim_forfeit_counts(dump, event_id)
    assert sum(1 for n in forfeits.values() if n >= 2) == 2
    assert db2.field_size(conn, event_id, 4, dump) == 38


# =============================================================================
# Level 2 regressions: one real tournament per cause found by classifying
# every mismatched row of the NPDL's per-team-per-tournament tab.
# =============================================================================

NYPDL_SEPT_2025_OL = 36640        # "NYPDL September OL", event 344056


def test_a_novice_bracket_inside_an_open_event_is_not_an_open_elim(conn):
    """NYPDL runs both divisions in one Tabroom event: rounds VO/VQ/VS/VF are
    the varsity bracket and NF the novice one. Dalton's Alexander & Tucker
    lost the NOVICE final, which used to score them as open finalists (20
    base points); the sheet gives them their 3-2 prelim record."""
    event_id = NYPDL_SEPT_2025_EVENT
    dump = fetch.tournament_dump(NYPDL_SEPT_2025_OL)
    novice = db2.novice_bracket_rounds(dump, event_id)
    assert len(novice) == 1                       # round 10, label "NF"
    assert novice.isdisjoint(db2._raw_elim_rounds(dump, event_id))
    # The open elim field is the varsity bracket's first round, not the
    # novice final, and it is what the sheet's Open Elim Field gives.
    assert db2.first_elim_size(conn, event_id, dump) == 11


def test_a_prelim_bye_is_a_win_and_a_forfeit_is_a_loss(conn):
    """Neither leaves a row in `matches`. Harvard's Cyrkler & Sanchez (tourn
    35413) have two bye ballots and the sheet's 3-2 against the 1-2 the
    match rows alone give; IW's Avasarala & Chen have one forfeit and the
    sheet's 3-2 against 3-1."""
    dump = fetch.tournament_dump(35413)
    event_id = _open_event(conn, 35413)
    with_dump = db2.prelim_records(conn, event_id, dump)
    without = db2.prelim_records(conn, event_id)
    entry = 6623103                               # Cyrkler & Sanchez
    assert without.get(entry) == (1, 2)
    assert with_dump.get(entry) == (3, 2)


def test_the_team_that_steps_aside_is_the_one_bonused(conn):
    """XXI.5.C: "being walked over: 2-point bonus, walking over another team:
    2-point penalty". At Stephen Stewart (tourn 33088) round 1236295 two
    Washington teams share a section flagged `bye`; entry 6670033 is credited
    the win and advances, 6670031 does not. The sheet gives Nair & Pulle
    (6670031) +2 and Kaul & Patil (6670033) -2."""
    tourn_id = 33088
    event_id = _open_event(conn, tourn_id)
    dump = fetch.tournament_dump(tourn_id)
    school_of = db2._entry_school(conn, event_id)
    out = db2.detect_walkovers_and_closeouts(dump, event_id, school_of)
    assert out[6670031].got_walked_over == 1
    assert out[6670031].as_adjustment() == 2
    assert out[6670033].walked_over_others_times == 1
    assert out[6670033].as_adjustment() == -2


def test_a_same_school_panel_decision_is_not_a_closeout(conn):
    """Harvard Season Opener (tourn 35413) round 1347523: two Menlo-Atherton
    teams debate a 2-1 decision, so both hold a ballot. Treating "holds a
    ballot" as "won" made it a closeout and charged both -3, which the sheet
    does not."""
    tourn_id = 35413
    event_id = _open_event(conn, tourn_id)
    dump = fetch.tournament_dump(tourn_id)
    out = db2.detect_walkovers_and_closeouts(
        dump, event_id, db2._entry_school(conn, event_id))
    for entry in (6623707, 6627334):
        assert out.get(entry, pts.Walkovers()).closeouts == 0


def test_the_toc_charges_its_break_penalty_to_every_team(conn):
    """XXI.4.A defers to XXI.2.D, which charges the whole tournament. The
    2025 NPDL TOC (tourn 38760) broke 16 of 66, a 24.2 percent break worth
    a 1-point penalty, and the sheet's adjustment column is -1 on all 66
    rows including the non-breaking ones."""
    tourn_id = 38760
    event_id = _open_event(conn, tourn_id)
    fact = db2.build_event_facts(conn, tourn_id, event_id, "NPDL TOC", 2025, None)
    assert fact.open_field_size == 66
    assert fact.first_elim_size == 16
    assert pts.toc_points(
        prelim_ballots_won=4, broke=False, elim_wins=0, champion=False,
        open_field_size=fact.open_field_size, first_elim_size=fact.first_elim_size,
    ) == 7
