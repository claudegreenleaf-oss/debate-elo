"""Motion archive (roadmap 2.6): cleaning, matching and classification of the
NPDL's own public resolutions sheet. Tabroom itself carries no motion text at
all - see npdl_elo/motions.py's docstring for how that was verified - so
everything here is built from a captured export of that sheet, never from a
Tabroom dump.
"""
from __future__ import annotations

import pytest

from npdl_elo import motions

# --- text cleaning -----------------------------------------------------------

def test_normalise_text_collapses_whitespace_and_smart_quotes():
    assert motions.normalise_text("  THR   the\nnarrative’s  end.  ") == \
        "THR the narrative's end."


def test_normalise_text_handles_none():
    assert motions.normalise_text(None) == ""


def test_parse_season_reads_the_trailing_year():
    assert motions.parse_season("NYPDL Oct Virtual 2025-26") == 2025


def test_parse_season_none_when_absent():
    assert motions.parse_season("Some Tournament") is None


def test_strip_season_removes_only_the_suffix():
    assert motions.strip_season("NYPDL Oct Virtual 2025-26") == "NYPDL Oct Virtual"


def test_parse_gov_opp_ballot_score():
    assert motions.parse_gov_opp("3-0") == (3.0, 0.0)
    assert motions.parse_gov_opp("1-2") == (1.0, 2.0)


def test_parse_gov_opp_rejects_junk():
    assert motions.parse_gov_opp("") is None
    assert motions.parse_gov_opp("TBD") is None


# --- tournament matching ------------------------------------------------------

def test_match_tournament_expands_the_sheet_abbreviations():
    candidates = [(1, "NYPDL October Virtual Invitational"),
                  (2, "NYPDL October Online Invitational")]
    assert motions.match_tournament("NYPDL Oct Virtual 2025-26", 2025, candidates) == 1
    assert motions.match_tournament("NYPDL Oct OL 2025-26", 2025, candidates) == 2


def test_match_tournament_none_below_threshold():
    candidates = [(1, "Completely Unrelated Camp")]
    assert motions.match_tournament("NYPDL Oct Virtual 2025-26", 2025, candidates) is None


def test_match_tournament_none_on_a_near_tie():
    # Two candidates score identically - refuse to guess rather than pick
    # arbitrarily (an arbitrary pick would not be deterministic to a human
    # reading the code, even if the sort happens to be stable).
    candidates = [(1, "NYPDL Fall Invitational"), (2, "NYPDL Fall Invitational")]
    assert motions.match_tournament("NYPDL Fall 2025-26", 2025, candidates) is None


def test_match_tournament_none_without_a_season():
    assert motions.match_tournament("Some Tournament", None, [(1, "Some Tournament")]) is None


# --- entry matching ------------------------------------------------------------

def test_match_entry_exact_code():
    entries = [(11, "Stuyvesant GM", "Stuyvesant"), (12, "Trinity PH", "Trinity")]
    assert motions.match_entry("Stuyvesant GM", entries) == 11


def test_match_entry_falls_back_to_initials_and_school_word():
    # Not an exact code match ("Bard SC" vs "Bard HS Early College Queens SC"),
    # but the leading word and trailing initials agree, which survives the
    # kind of school-name abbreviation drift the real sheet has.
    entries = [(11, "Bard HS Early College Queens SC", "Bard HS Early College Queens")]
    assert motions.match_entry("Bard SC", entries) == 11


def test_match_entry_first_word_must_still_agree():
    entries = [(11, "Nueva Team SC", "Nueva")]
    assert motions.match_entry("Bard SC", entries) is None


def test_match_entry_none_when_ambiguous():
    entries = [(11, "Bard Queens SC", "Bard"), (12, "Bard Athens SC", "Bard")]
    assert motions.match_entry("Bard Somewhere SC", entries) is None


# --- classification ------------------------------------------------------------

@pytest.mark.parametrize("text,expected", [
    ("This House should ban the use of champerty in litigation financing.", "policy"),
    ("This House believes the veganism movement's aims are morally justified.", "value"),
    ("This House believes state actions in 2008 will lead to a weaker banking system.", "fact"),
    ("This House, as India, would begin a pivot to Asia.", "actor-specific"),
    ("This House believes the United States Congress should act.", "domestic"),
    ("This House believes the United Nations should intervene in Bosnia.", "international"),
    ("This House believes the government should not bail out failing banks.", "economic"),
    ("This House believes immigration policy harms community cohesion.", "social"),
    ("This House believes artificial intelligence should be regulated by an algorithm audit.", "tech"),
    ("This House believes climate change policy should prioritise renewable energy.", "environment"),
    ("This House believes every school should change its curriculum.", "education"),
    ("This House believes police sentencing reform would reduce incarceration.", "criminal justice"),
])
def test_classify_motion_detects_each_category(text, expected):
    assert expected in motions.classify_motion(text)


def test_classify_motion_is_multi_label():
    text = "This House, as the United States Congress, should ban unregulated banks."
    cats = motions.classify_motion(text)
    assert "policy" in cats
    assert "domestic" in cats
    assert "economic" in cats
    assert len(cats) >= 3


def test_classify_motion_uncategorised_when_nothing_matches():
    assert motions.classify_motion("Purple elephants dance quietly at dawn.") == ["uncategorised"]


def test_classify_motion_is_deterministic_and_sorted():
    text = "This House should ban banks and impose federal regulation."
    a = motions.classify_motion(text)
    b = motions.classify_motion(text)
    assert a == b == sorted(a)


# --- dedupe and aggregation ----------------------------------------------------

def _row(text, season, round_raw, gov_ballots, opp_ballots, expected_gov=None,
         tourn_id=1, record_id="r1", categories=None):
    return {
        "record_id": record_id, "text": text, "season": season,
        "round_raw": round_raw, "tourn_id": tourn_id,
        "date": "2025-10-01", "gov_ballots": gov_ballots,
        "opp_ballots": opp_ballots, "expected_gov": expected_gov,
        "categories": categories or motions.classify_motion(text),
    }


def test_dedupe_by_text_pools_ballots_across_repeats():
    rows = [
        _row("Same motion.", 2025, "1", 3, 0, expected_gov=0.5, record_id="a"),
        _row("Same motion.", 2025, "2", 1, 2, expected_gov=0.6, record_id="b"),
    ]
    out = motions.dedupe_by_text(rows)
    assert len(out) == 1
    entry = out[0]
    assert entry["n"] == 6            # 3+0+1+2
    assert entry["gov_wins"] == 4      # 3+1
    assert entry["occurrences"] == 2
    assert entry["expected_gov"] == pytest.approx(0.55)


def test_dedupe_by_text_keeps_distinct_motions_separate():
    rows = [_row("Motion A.", 2025, "1", 3, 0), _row("Motion B.", 2025, "1", 1, 2)]
    out = motions.dedupe_by_text(rows)
    assert {r["text"] for r in out} == {"Motion A.", "Motion B."}


def test_dedupe_by_text_earliest_occurrence_sets_display_fields():
    rows = [
        _row("Same motion.", 2026, "1", 1, 0, tourn_id=9, record_id="later"),
        _row("Same motion.", 2024, "3", 1, 0, tourn_id=1, record_id="earlier"),
    ]
    out = motions.dedupe_by_text(rows)
    assert out[0]["tourn_id"] == 1
    assert out[0]["season"] == 2024


def test_category_season_aggregates_pools_by_season_and_category():
    deduped = motions.dedupe_by_text([
        _row("This House should ban banks.", 2025, "1", 3, 0, expected_gov=0.5),
        _row("This House should legalize markets.", 2025, "2", 1, 3, expected_gov=0.4),
    ])
    agg = motions.category_season_aggregates(deduped)
    econ = next(a for a in agg if a["category"] == "economic" and a["season"] == 2025)
    assert econ["motions"] == 2
    assert econ["n"] == 7
    assert econ["gov_win_rate"] == pytest.approx(4 / 7, abs=1e-4)


def test_dedupe_and_aggregate_are_deterministic():
    rows = [_row(f"Motion {i}.", 2025, str(i), i, 1) for i in range(5)]
    a = motions.category_season_aggregates(motions.dedupe_by_text(rows))
    b = motions.category_season_aggregates(motions.dedupe_by_text(rows))
    assert a == b


# --- end to end: CSV in, matched rows out --------------------------------------

from npdl_elo import db, publish  # noqa: E402
from npdl_elo.ratings import EloParams  # noqa: E402


def _write_sheet(path, rows):
    import csv
    with open(path, "w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["record_id", "tournament_season", "round", "gov", "opp",
                    "resolution", "gov_opp", "region", "notes"])
        w.writerows(rows)


def test_load_and_match_end_to_end(tmp_path):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    _write_sheet(cache_dir / "npdl_resolutions.2026-01-01.csv", [
        ["r1", "NYPDL Oct Virtual 2025-26", "1", "Alpha AB", "Beta CD",
         "This House should ban champerty.", "3-0", "NY", ""],
        ["r2", "Some Unrelated Camp 2025-26", "1", "X", "Y",
         "This House believes in fact.", "2-1", "", ""],
    ])

    conn = db.init(tmp_path / "m.sqlite")
    conn.executescript(publish.CLEAN_SCHEMA)
    conn.execute("INSERT INTO tournaments VALUES (1,'NYPDL October Virtual "
                 "Invitational','x','2025-10-18',2025,'C','NY','tabroom')")
    conn.execute("INSERT INTO events VALUES (10,1,'Open Parli','PAR','cat','open','parli')")
    conn.execute("INSERT INTO entries VALUES (11,1,10,'Alpha AB','Team','Alpha')")
    conn.execute("INSERT INTO entries VALUES (12,1,10,'Beta CD','Team','Beta')")
    conn.execute("INSERT INTO debaters (person_id) VALUES (101)")
    conn.execute("INSERT INTO debaters (person_id) VALUES (102)")
    conn.execute("INSERT INTO entry_debaters VALUES (11, 101)")
    conn.execute("INSERT INTO entry_debaters VALUES (12, 102)")
    conn.execute("INSERT INTO debater_ratings (person_id, elo) VALUES (101, 1600)")
    conn.execute("INSERT INTO debater_ratings (person_id, elo) VALUES (102, 1400)")

    result = motions.load_and_match(conn, EloParams(), str(cache_dir))
    stats = result["stats"]
    assert stats["sheet_rows"] == 2
    assert stats["tournaments_matched"] == 1
    assert stats["tournaments_unmatched"] == 1
    assert stats["entries_matched"] == 1

    matched = next(r for r in result["rows"] if r["tourn_id"] == 1)
    assert matched["gov_ballots"] == 3.0 and matched["opp_ballots"] == 0.0
    assert matched["expected_gov"] is not None and matched["expected_gov"] > 0.5
    assert "policy" in matched["categories"]

    unmatched = next(r for r in result["rows"] if r["tourn_id"] is None)
    assert unmatched["expected_gov"] is None


def test_find_latest_csv_picks_the_newest_date_in_the_filename(tmp_path):
    (tmp_path / "npdl_resolutions.2025-01-01.csv").write_text("x")
    (tmp_path / "npdl_resolutions.2026-06-01.csv").write_text("x")
    assert motions.find_latest_csv(str(tmp_path)).endswith("2026-06-01.csv")


def test_find_latest_csv_none_when_absent(tmp_path):
    assert motions.find_latest_csv(str(tmp_path)) is None
