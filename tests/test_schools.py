"""Matching a Tabroom school string against the NPDL's own directory.

These run against a hand-built directory rather than the live sheet, so they
pin the RULES rather than today's copy of the data. Every case here is one that
was actually wrong in the 25,590-debater bundle.
"""
from __future__ import annotations

import pytest

from npdl_elo import rankings

DIRECTORY = [
    ("Abraham Lincoln", "Lincoln (CA)", "CA1"),
    ("Ashland High School", "Ashland", "OR"),
    ("Bellarmine College Preparatory", "Bellarmine", "CA2"),
    ("Berkeley High School", "Berkeley", "CA2"),
    ("Canyon Crest Academy", "CCA", "CA4"),
    ("Cleveland High School (CA)", "Cleveland (CA)", "CA3"),
    ("Cleveland High School (OR)", "Cleveland (OR)", "OR"),
    ("Columbia Grammar & Preparatory School", "Columbia Prep", "NY"),
    ("Cypress High School", "Cypress", "CA4"),
    ("Evergreen Valley High School", "Evergreen", "CA2"),
    ("Granite Bay High School", "Granite Bay", "CA3"),
    ("Horace Mann School", "Horace Mann", "NY"),
    ("Hunter College High School", "Hunter", "NY"),
    ("Lake Oswego High School", "Lake Oswego", "OR"),
    ("Lincoln High School", "Lincoln (OR)", "OR"),
    ("Notre Dame High School (San Jose)", "Notre Dame", "CA2"),
    ("Oregon Episcopal School", "OES", "OR"),
    ("University High School", "University (Fresno)", "CA4"),
    ("West High School", "West (Torrance)", "CA4"),
    ("Yorba Linda High School", "Yorba Linda", "CA4"),
]


@pytest.fixture()
def index(monkeypatch):
    monkeypatch.setattr(rankings, "school_directory", lambda refresh=False: [
        {"name": n, "short": s, "region": r} for n, s, r in DIRECTORY])
    return rankings.school_lookup()


def canon(index, raw):
    rec = rankings.canonicalise(raw, index)
    return rec["short"] if rec else None


@pytest.mark.parametrize("raw,expected", [
    # Exact, once spelling and decoration are normalised away.
    ("Granite Bay", "Granite Bay"),
    ("Granite Bay HS Independent", "Granite Bay"),
    ("granitebay", "Granite Bay"),
    # The canonical name is longer than what the tab room typed.
    ("Evergreen", "Evergreen"),
    ("Evergreen Valley", "Evergreen"),
    # Tabroom truncates to six characters.
    ("Cypres", "Cypress"),
    # Words that describe a team, not a different school.
    ("Horace Mann Parliamentary Debate", "Horace Mann"),
    ("Ashland HS Speech and Debate", "Ashland"),
    ("Lake Oswego Senior", "Lake Oswego"),
    # A place name the directory itself carries, in its parenthetical.
    ("Notre Dame San Jose", "Notre Dame"),
    ("University HS - Fresno", "University (Fresno)"),
    ("West (Torrance)", "West (Torrance)"),
    # "Preparatory" is folded to "prep" rather than dropped, so these still meet.
    ("Bellarmine College Prep", "Bellarmine"),
    ("Bellarmine College Preparatory", "Bellarmine"),
])
def test_matches(index, raw, expected):
    assert canon(index, raw) == expected


@pytest.mark.parametrize("raw", [
    # Anonymised entry codes. Every one of these used to resolve: AB was a
    # prefix of "abrahamlincoln", AS of "ashland", C of "canyoncrest".
    "AB", "AS", "C", "B", "CC",
    # A different school that merely starts the same way. The canonical key for
    # "West High School" is "west", and it was claiming all of these.
    "Westfield", "Western Washington", "West Sylvan", "Westfield/Watkinson",
    # Same fault, other schools.
    "Berkeley Carroll", "Hunter Middle", "Columbia Secondary",
    "University HS, Irvine", "University HS Charter",
    # "Prep" and "County" name the school; dropping them as noise reduced these
    # to "west" and handed them to West High.
    "West Prep", "West County",
])
def test_no_match(index, raw):
    assert canon(index, raw) is None


@pytest.mark.parametrize("raw,expected", [
    # Two real schools, one comparison key. A string that names its state
    # resolves; a bare one cannot, and None is the honest answer - the bare
    # "Cleveland" entries are split 77/23 between Californian and Oregon
    # tournaments, so neither school is the right one to assign.
    ("Cleveland (CA)", "Cleveland (CA)"),
    ("Cleveland HS (OR)", "Cleveland (OR)"),
    ("Cleveland", None),
    ("Clevel", None),
    ("Lincoln", None),
    ("Lincoln (CA)", "Lincoln (CA)"),
])
def test_ambiguous_keys(index, raw, expected):
    assert canon(index, raw) == expected


def test_entry_label_still_yields_its_school(index):
    # publish._recover_school_labels walks shortening prefixes when the whole
    # label does not resolve, which is what keeps this working now that a
    # trailing proper noun no longer counts as harmless decoration.
    raw = "Yorba Linda Jonathan Chi & Brian"
    rec = rankings.canonicalise(raw, index)
    if rec is None:
        toks = raw.split()
        for k in range(len(toks) - 1, 0, -1):
            rec = rankings.canonicalise(" ".join(toks[:k]), index)
            if rec is not None:
                break
    assert rec is not None and rec["short"] == "Yorba Linda"


def test_short_name_acronyms_are_not_forced_onto_the_page(index):
    # The directory's short name wins as a label, except when it is initials -
    # "CCA" is a worse thing to print than the "Canyon Crest" people register as.
    from npdl_elo import publish
    counts = {"Canyon Crest": 70, "Canyon Crest Academy": 4}
    assert publish._group_label(list(counts), counts, index) == "Canyon Crest"
    counts = {"University": 43, "University HS - Fresno": 9}
    assert publish._group_label(list(counts), counts, index) == "University (Fresno)"
