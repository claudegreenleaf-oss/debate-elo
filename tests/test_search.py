"""Search index: folding, aliases, and the prominence scale.

Two of these guard bugs that were actually shipped and then measured out again, so
they are regression tests rather than hypotheticals:

* the alias field was joined with spaces, which is unrecoverable because the alias
  forms are themselves multi-word;
* the prominence span was 140-360 points against a string score whose whole range is
  ~100, which made prominence the entire ranking and cut recall@1 on exact full-name
  queries from 84.3% to 56.2%.
"""
from __future__ import annotations

import pytest

from npdl_elo import search


# --- folding ----------------------------------------------------------------

@pytest.mark.parametrize("raw,want", [
    ("Zoë Katz", "zoe katz"),
    ("Kayla Acuña", "kayla acuna"),
    ("Mayelí Soto Chaumette", "mayeli soto chaumette"),
    ("Elise Kühlman", "elise kuhlman"),
    # U+00B4 ACUTE ACCENT used as an apostrophe, which is how one debater is stored.
    ("Nathan O´Connor", "nathan o'connor"),
    # The three apostrophes must all land on the same character.
    ("Lucy O'Neill", "lucy o'neill"),
    ("Lucy O’Neill", "lucy o'neill"),
    ("  Multiple   Spaces  ", "multiple spaces"),
])
def test_fold(raw, want):
    assert search.fold(raw) == want


def test_fold_is_idempotent():
    """A folded string must fold to itself, or query folding could differ by depth."""
    for raw in ("Zoë Katz", "Nathan O´Connor", "Kayla Acuña", "A. Thomas"):
        once = search.fold(raw)
        assert search.fold(once) == once


def test_apostrophe_variants_collide():
    forms = ["O'Neill", "O’Neill", "O´Neill", "O‘Neill"]
    assert len({search.fold(f) for f in forms}) == 1


def test_short_strips_the_school_suffix():
    assert search.short("Rhea Jain (Aisha)") == "Rhea Jain"
    assert search.short("Feldman") == "Feldman"
    # A name with no suffix must be untouched, including one containing a bracket
    # earlier in the string.
    assert search.short("A. Thomas") == "A. Thomas"


def test_school_suffix_is_not_part_of_the_name():
    """Regression: fold() once kept the school, so a school matched as a name."""
    assert search.fold(search.short("Rhea Jain (Aisha)")) == "rhea jain"
    assert "aisha" not in search.fold(search.short("Rhea Jain (Aisha)"))


# --- aliases ----------------------------------------------------------------

def test_aliases_cover_nickname_both_ways():
    a = search.aliases("alexander georgatos")
    assert "alex georgatos" in a
    b = search.aliases("alex georgatos")
    assert "alexander georgatos" in b


def test_aliases_cover_surname_and_reversal_and_initial():
    a = search.aliases("katherine doran")
    assert "doran" in a                 # surname alone
    assert "doran katherine" in a       # "surname forename"
    assert "k doran" in a               # initial form


def test_aliases_exclude_the_name_itself():
    assert "katherine doran" not in search.aliases("katherine doran")


def test_alias_separator_is_not_a_space():
    """Regression: alias forms are multi-word, so a space join cannot be split.

    Joined with spaces, "alex georgatos" and "georgatos alexander" become one run of
    tokens and every form is lost. This shipped once and made recall@1 worse on every
    query shape.
    """
    assert search.ALIAS_SEP != " "
    joined = search.ALIAS_SEP.join(search.aliases("alexander georgatos"))
    assert "alex georgatos" in joined.split(search.ALIAS_SEP)


def test_aliases_of_single_token_name():
    """A surname-only name has no forename to swap, and must not invent one."""
    assert search.aliases("feldman") == []


# --- prominence -------------------------------------------------------------

def test_prominence_span_cannot_outrank_a_better_string_match():
    """The span must stay small against a ~100-point string score.

    The page adds this bonus directly to a substring score that spans about 100
    points and steps 4 points per character of match position. A span wide enough to
    cross that turns prominence into the whole ranking - measured, spans of 140-360
    cut exact-name recall@1 from 84.3% to 56.2%.
    """
    for kind, span in search.SPAN.items():
        assert span <= 20, f"{kind} span {span} is large enough to beat string quality"


def test_prominence_preserves_the_kind_ordering():
    """Debaters first, judges last - the ordering the page already chose.

    The maximum of a lower kind must stay below the minimum of a higher one, or a
    prominent judge would outrank an unknown debater and the "debaters first"
    behaviour would quietly break.
    """
    order = ["debater", "team", "school", "tournament", "judge"]
    for higher, lower in zip(order, order[1:]):
        top_of_lower = search.BASE[lower] + search.SPAN[lower]
        assert top_of_lower <= search.BASE[higher], (
            f"a maximally prominent {lower} ({top_of_lower}) reaches "
            f"{higher}'s floor ({search.BASE[higher]})")


def test_prominence_rises_with_activity_quality_and_recency():
    lo = search._prom("debater", 0.0, 0.0, 0.0)
    for args in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        assert search._prom("debater", *args) > lo
    assert search._prom("debater", 1.0, 1.0, 1.0) == (
        search.BASE["debater"] + search.SPAN["debater"])


def test_prominence_is_clamped():
    """Out-of-range inputs must not escape the band the kind ordering relies on."""
    hi = search._prom("debater", 9.0, 9.0, 9.0)
    assert hi == search.BASE["debater"] + search.SPAN["debater"]
    lo = search._prom("debater", -9.0, -9.0, -9.0)
    assert lo == search.BASE["debater"]


def test_log_scale_bounds():
    assert search._log_scale(0, 100) == 0.0
    assert search._log_scale(-5, 100) == 0.0
    assert search._log_scale(100, 100) == pytest.approx(1.0)
    # Logarithmic: the first few rounds must matter more than the last few.
    assert (search._log_scale(20, 300) - search._log_scale(2, 300)
            > search._log_scale(300, 300) - search._log_scale(280, 300))


# --- typo tolerance, rounds, entry codes ------------------------------------

def test_deletions_cover_all_four_edit_types_via_symspell():
    """The SymSpell trick: query edits become dictionary deletes.

    A substitution, a transposition and an insertion in the query all share a
    deletion with the correct term, so a delete-only index catches every one.
    """
    term = "chatwin"
    dels = search.deletions(term, 1)
    for typo in ("chatwih", "chatwni", "chatwinn"):
        assert search.deletions(typo, 1) & dels, f"{typo} shares no deletion"


def test_deletions_count_and_membership():
    d = search.deletions("abcd", 1)
    assert "abcd" in d                       # distance 0 is included
    assert d == {"abcd", "bcd", "acd", "abd", "abc"}
    assert search.deletions("ab", 0) == {"ab"}


def test_deletions_distance_two_is_bigger():
    assert len(search.deletions("chatwin", 2)) > len(search.deletions("chatwin", 1))


@pytest.mark.parametrize("rooms,want", [
    (1, "finals"), (2, "semifinals"), (4, "quarterfinals"), (8, "octofinals"),
    (16, "double octofinals"), (32, "triple octofinals"),
    # Partial breaks round UP to the next full bracket, as the page does.
    (3, "quarterfinals"), (7, "octofinals"), (5, "octofinals"),
])
def test_elim_names_from_bracket_width(rooms, want):
    assert search._elim_name(rooms) == want


def test_every_elim_name_is_in_the_shipped_bracket_order():
    """The bundle ships bracket names by INDEX, so the two lists must agree."""
    for rooms in (1, 2, 3, 4, 7, 8, 16, 32, 64):
        assert search._elim_name(rooms) in search.BRACKET_ORDER


def test_round_prominence_sits_below_tournaments_and_above_judges():
    assert (search.BASE["round"] + search.SPAN["round"]
            <= search.BASE["tournament"])
    assert search.BASE["round"] > search.BASE["judge"] + search.SPAN["judge"]
