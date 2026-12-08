"""What the shipped bundle has to hold together internally.

The site draws a school panel from two places at once: the header count comes
from the schools row, and the list underneath it is the debaters rows filtered
on ``d.school === o.school``. Nothing in the page reconciles them, so the
bundle has to - and for a long time it did not, because the schools table was
aggregated on the NPDL directory's canonical name while the debaters rows
shipped the rating table's own school. 171 of 1,156 panels printed a headcount
their own roster contradicted, and 13 printed a non-zero count above an empty
list: all 70 of CCA's debaters carry "Canyon Crest", so not one of them matched
the row keyed "CCA".

These run against synthetic rows rather than a built bundle, because the point
is the rule, not today's data.
"""
from __future__ import annotations

import pytest

from npdl_elo.bundle import _check_school_contract

# (school-of-each-debater, schools-table-rows) in the shipped layouts:
# debaters row is [person_id, school]; schools row is [school, region, debaters].
I_SCHOOL, I_ROW_SCHOOL, I_DEBATERS = 1, 0, 2


def debaters(*schools):
    return {"fields": ["person_id", "school"],
            "rows": [[i, s] for i, s in enumerate(schools)]}


def check(deb, rows):
    _check_school_contract(deb, rows, i_debaters=I_DEBATERS,
                           i_row_school=I_ROW_SCHOOL, i_school=I_SCHOOL)


def test_a_count_that_matches_its_roster_passes():
    check(debaters("Menlo", "Menlo", "Ashland"),
          [["Menlo", "CA2", 2], ["Ashland", "OR", 1]])


def test_the_cca_failure_is_caught():
    # The exact shape that shipped: the row is keyed on the directory's acronym,
    # every debater is filed under the spelling they register with, so the panel
    # claimed 70 people and listed none.
    with pytest.raises(RuntimeError, match="roster does not support"):
        check(debaters(*["Canyon Crest"] * 70), [["CCA", "CA4", 70]])


def test_an_off_by_one_is_caught_too():
    # King's: one debater whose directory school is empty was dropped from the
    # count while staying in the roster. Small, and the panel still contradicts
    # itself in public.
    with pytest.raises(RuntimeError, match="roster does not support"):
        check(debaters("King's", "King's", "King's", "King's"),
              [["King's", "", 3]])


def test_debaters_with_no_school_are_in_neither_side():
    # A blank school is not a school. It must not create a row and must not be
    # counted into one.
    check(debaters("Menlo", "", None, "Menlo"), [["Menlo", "CA2", 2]])


def test_a_school_row_with_nobody_left_is_a_failure():
    # Not merely cosmetic: this is the empty-panel case, and it should never be
    # possible to ship a school whose roster the page cannot find.
    with pytest.raises(RuntimeError, match="roster does not support"):
        check(debaters("Menlo"), [["Menlo", "CA2", 1], ["Gone", "CA2", 4]])
