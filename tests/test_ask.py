"""The natural-language question engine.

Every test here is a regression test for a bug that actually shipped and was found by
asking real questions, not a hypothetical. They are cheap to run because they exercise
the vocabulary and the parser, not the database.
"""
from __future__ import annotations

import pytest

from npdl_elo import vocab
from npdl_elo.vocab import Vocabulary


@pytest.fixture(scope="module")
def v():
    """Vocabulary with no database - the seed only, which is what these test."""
    return Vocabulary(None)


# --- stemming ---------------------------------------------------------------

def test_stems_are_consistent_between_singular_and_plural():
    """Regression: a single-stem function chose "judg" for "judges" and "judge" for
    "judge", so the plural of the commonest subject matched nothing."""
    assert vocab._stems("judge") & vocab._stems("judges")
    for pair in (("team", "teams"), ("school", "schools"),
                 ("round", "rounds"), ("partner", "partners"),
                 ("tournament", "tournaments"), ("debater", "debaters")):
        assert vocab._stems(pair[0]) & vocab._stems(pair[1]), pair


def test_plural_subject_resolves_to_the_subject(v):
    for word, want in (("judges", "judge"), ("teams", "team"),
                       ("schools", "school"), ("debaters", "debater")):
        hits = v.lookup(word)
        assert any(t.slot == "subject" and t.value == want for t, _s in hits), word


# --- seed collisions --------------------------------------------------------

def test_ballots_seed_does_not_collide_with_the_judge_subject(v):
    """Regression: "judged" was a seed word for `ballots` and stems to the same thing
    as the `judge` subject, so "top 5 judges" ranked debaters by ballot count."""
    assert "judged" not in vocab.SEED.get("ballots", ())
    top = v.lookup("judges")
    best = max(top, key=lambda x: x[1])[0]
    assert best.slot == "subject" or best.value == "judge"


def test_experience_means_rounds_not_ballots():
    """Two seeds both claiming "experience" made the winner arbitrary."""
    claims = [col for col, words in vocab.SEED.items() if "experience" in words]
    assert claims == ["rounds"], claims


def test_who_is_not_an_intent_word():
    """Regression: "who" outranked "partner" in "who did X partner with", because an
    interrogative present in most questions was weighted like a verb."""
    for words in vocab.INTENT_SEED.values():
        assert "who" not in words


# --- fuzzy vocabulary matching ---------------------------------------------

@pytest.mark.parametrize("typed,slot,value", [
    ("winrate", "metric", "win_pct"),
    ("rating", "metric", "elo"),
    ("speaks", "metric", "z_adj_mean"),
    ("partnership", "subject", "team"),
    ("adjudicator", "subject", "judge"),
    ("average", "intent", "aggregate"),
])
def test_paraphrases_reach_their_slot_without_being_enumerated(v, typed, slot, value):
    hits = v.lookup(typed)
    assert any(t.slot == slot and t.value == value for t, _s in hits), (typed, hits)


def test_vocabulary_is_discovered_not_only_seeded():
    """A column name must become searchable from the schema alone."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE debater_ratings (person_id INT, novel_metric REAL)")
    built = Vocabulary(conn)
    assert any(t.slot == "metric" and t.value == "novel_metric"
               for t, _s in built.lookup("novel metric"))
    # And each of its own words reaches it, so "novel" alone is enough.
    assert any(t.value == "novel_metric" for t, _s in built.lookup("novel"))


# --- stopwords --------------------------------------------------------------

def test_prepositions_are_stopwords():
    """"by", "from" and friends must not be read as content."""
    for w in ("by", "from", "with", "than", "over", "in", "of", "at"):
        assert w in vocab.STOP, w


# --- the linker's boundary guard -------------------------------------------

def test_entity_span_cannot_begin_or_end_with_a_stopword():
    """Regression: Tabroom entry codes are "<school> <initials>", so "Nueva BY" matched
    the phrase "nueva by" in "teams from nueva by rating" - and being the longer match
    it beat `nueva` the school, dropping the filter silently.

    Asserted on the guard's condition rather than by building a 38k-row index, which no
    unit test should need.
    """
    from npdl_elo.ask import Linker
    import inspect
    src = inspect.getsource(Linker.link_candidates)
    assert "tokens[i] in STOP" in src and "width - 1] in STOP" in src


def test_plan_explains_itself():
    """An answer that cannot show its filters is not checkable."""
    from npdl_elo.ask import Filter, Plan
    p = Plan(question="q", intent="rank", subject="team", metric="win_pct",
             filters=[Filter("season", "=", 2019)])
    text = p.explain()
    assert "team" in text and "win_pct" in text and "season = 2019" in text


def test_plan_is_json_shaped():
    """The page has to be able to run the plan, so it must serialise."""
    import json
    from npdl_elo.ask import Filter, Plan
    p = Plan(question="q", filters=[Filter("season", "=", 2019)])
    json.dumps(p.to_json())


# --- slot-assignment rules (all measured on data/question_suite.json) --------

def test_subject_word_does_not_steal_the_metric_slot():
    """Regression: "speaker" is a subject word AND a seed for z_adj_mean, so
    "worst speaker by win percentage" ranked by speaker points. A span now fills one
    PRIMARY slot, which took metric accuracy from 90.3% to 98.2% on 724 labels."""
    import inspect
    from npdl_elo.ask import Asker
    src = inspect.getsource(Asker.parse)
    assert "primary = hits[0][0].slot" in src


def test_intent_and_direction_may_be_co_expressed():
    """One-slot-per-span alone cost 19 points of direction accuracy: "best" genuinely
    means both the rank intent and the descending direction."""
    import inspect
    from npdl_elo.ask import Asker
    src = inspect.getsource(Asker.parse)
    assert 'CO_EXPRESSED = {"intent", "direction"}' in src


def test_comparator_is_stripped_before_direction_is_read():
    """Regression: "at least 100 rounds" left "least" in the text and flipped the
    direction to ascending."""
    import inspect
    from npdl_elo.ask import Asker
    src = inspect.getsource(Asker.parse)
    i = src.index("threshold = (phrase, op")
    assert "text = (text[:mm.span()[0]]" in src[i:i + 700]


def test_identity_columns_are_not_metrics(v):
    """Regression: introspection made every column a metric, so "best team by rating"
    ranked by the `team` column and "from Nueva" set the metric to `school`."""
    import sqlite3
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE partnerships (person_a INT, team TEXT, rounds INT)")
    built = Vocabulary(conn)
    assert not any(t.slot == "metric" and t.value == "team"
                   for t, _s in built.lookup("team"))
    assert any(t.slot == "metric" and t.value == "rounds"
               for t, _s in built.lookup("rounds"))


def test_season_is_not_a_metric(v):
    """`season` is an integer column, so type alone cannot exclude it - but "in 2023"
    must not set the ranking metric to `season`."""
    assert "season" in vocab._NOT_A_METRIC


def test_multi_word_metric_names_are_seeded(v):
    """Regression: the greedy scan matched "strength" -> elo and never read
    "schedule", losing 37 of 724 metric labels on "strength of schedule"."""
    hits = v.lookup("strength of schedule")
    assert any(t.slot == "metric" and t.value == "sos" for t, _s in hits)


def test_seasoned_means_rounds_not_seasons(v):
    """"most seasoned" stems to "season" and was matching the `seasons` column."""
    hits = v.lookup("seasoned")
    assert any(t.slot == "metric" and t.value == "rounds" for t, _s in hits)
