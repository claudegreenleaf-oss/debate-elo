"""site/build_riv.js and site/build_circ.js, run against a synthetic bundle.

Both are plain Node modules with no test runner of their own, so this drives
them the way site/build_data.js does: `require()` the module, hand it a
bundle-shaped object, and check the result. The bundle here is invented rather
than built from the database, because the point is whether the two builders
are deterministic and internally consistent, not today's numbers.

Skipped outright if `node` is not on PATH - these are JavaScript modules and
cannot run any other way, and a missing interpreter is an environment fact,
not a test failure.
"""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest

from npdl_elo.config import DATA

REPO = DATA.parent
SITE = REPO / "site"

pytestmark = pytest.mark.skipif(
    shutil.which("node") is None, reason="node is not on PATH")


def _bundle() -> dict:
    """A tiny but real-shaped bundle: two schools, a chain of meetings, one
    elimination round, one debater with no declared region so the region
    stats have something to exclude.

    History row layout matches npdl_elo/bundle.py exactly (comments there
    document each position): [tourn_idx, label, is_elim, side, score,
    opp_ids, before, delta, _unused, judge_ids, theirs].
    """
    debaters = {
        "fields": ["person_id", "name", "school", "elo", "rounds",
                   "first_season", "last_season", "region", "title", "school_c"],
        "rows": [
            [1, "Alice Chen", "Lowell", 1600, 40, 2022, 2023, "CA1", None, "Lowell"],
            [2, "Bob Diaz", "Lowell", 1550, 35, 2022, 2023, "CA1", None, "Lowell"],
            [3, "Cara Finn", "Berkeley", 1500, 30, 2022, 2023, "CA1", None, "Berkeley"],
            [4, "Dan Ghosh", "Berkeley", 1450, 28, 2022, 2023, "CA1", None, "Berkeley"],
            [5, "Eve Hart", "Nueva", 1700, 50, 2021, 2023, "", "GM", "Nueva"],
            [6, "Fay Ito", "Nueva", 1300, 12, 2023, 2023, "", None, "Nueva"],
        ],
    }
    schools = {
        "fields": ["school", "region", "debaters", "rounds", "top5_elo"],
        "rows": [
            ["Lowell", "CA1", 2, 75, 1600],
            ["Berkeley", "CA1", 2, 58, 1500],
            ["Nueva", "", 2, 62, 1700],
        ],
    }
    tournaments = {
        "fields": ["tourn_id", "name", "season", "date", "state", "events",
                   "matches", "debaters", "field_elo", "field_top", "no_roster",
                   "partial"],
        "rows": [
            [101, "Season Opener", 2022, "2022-09-10", "CA", 1, 4, 4, 1500, 1600, 0, 0],
            [102, "Fall Invitational", 2022, "2022-10-15", "CA", 1, 3, 4, 1500, 1700, 0, 0],
        ],
    }

    def row(tourn, label, elim, score, opp, before, delta, theirs):
        return [tourn, label, elim, 0, score, opp, before, delta, 0, [], theirs]

    # A connected chain across two schools, plus Eve (Nueva, high rated) giant
    # -killing over Fay (Nueva, low rated, so this stays inside one school) and
    # meeting Alice at an elimination round - one edge crosses schools with a
    # real upset in it, which exercises both is_camp-adjacent branches at once.
    history = {
        "1": [row(0, "1", 0, 1.0, [2], 1500, 20, 1480),
              row(1, "2", 1, 1.0, [5], 1600, 15, 1750)],   # elim, upset (below)
        "2": [row(0, "1", 0, 0.0, [1], 1480, -20, 1500)],
        "3": [row(0, "2", 0, 1.0, [4], 1490, 10, 1470)],
        "4": [row(0, "2", 0, 0.0, [3], 1470, -10, 1490),
              row(1, "1", 0, 1.0, [2], 1500, 5, 1500)],    # cross-school Berkeley/Lowell
        "5": [row(1, "2", 1, 1.0, [6], 1700, 5, 1300),
              row(1, "1", 1, 0.0, [1], 1750, -30, 1600)],  # Eve loses the elim to Alice
        "6": [row(1, "2", 1, 0.0, [5], 1300, -5, 1700)],
    }

    return {
        "debaters": debaters, "schools": schools, "tournaments": tournaments,
        "history": history,
        "counts": {"debaters": 6, "tournaments": 2, "matches": 6, "seasons": 2},
    }


def _run_build(module: str, bundle: dict):
    """Require `module` and call its exported build(J), returning the result."""
    script = f"""
    const mod = require({json.dumps(str(SITE / module))});
    const J = {json.dumps(bundle)};
    const out = mod.build(J);
    process.stdout.write(JSON.stringify(out));
    """
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                            cwd=SITE, timeout=60)
    if result.returncode != 0:
        raise AssertionError(f"node failed: {result.stderr}")
    return json.loads(result.stdout)


def _run_decode(circ: dict):
    """Run build_circ.js's own `decode(CIRC)` helper (a from-scratch port of
    the shipped VLQ decoder in index.dc.html's circ()) and return its report.
    """
    script = f"""
    const mod = require({json.dumps(str(SITE / "build_circ.js"))});
    const C = {json.dumps(circ)};
    process.stdout.write(JSON.stringify(mod.decode(C)));
    """
    result = subprocess.run(["node", "-e", script], capture_output=True, text=True,
                            cwd=SITE, timeout=60)
    if result.returncode != 0:
        raise AssertionError(f"node failed: {result.stderr}")
    return json.loads(result.stdout)


def test_build_riv_is_byte_identical_on_a_rerun_of_the_same_bundle():
    bundle = _bundle()
    a = _run_build("build_riv.js", bundle)
    b = _run_build("build_riv.js", bundle)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_build_circ_is_byte_identical_on_a_rerun_of_the_same_bundle():
    bundle = _bundle()
    a = _run_build("build_circ.js", bundle)
    b = _run_build("build_circ.js", bundle)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_build_riv_field_layouts_match_the_documented_shape():
    out = _run_build("build_riv.js", _bundle())
    riv = out["RIV"]
    # pairs[i]: [a, b, wins_by_a, meetings, first_season, last_season, tourn, meetings_there]
    for p in riv["pairs"]:
        assert len(p) == 8
    for k in riv["killers"]:
        assert len(k) == 4
    assert len(riv["sn"]) == len(riv["sr"])
    # Eve (5) giant-killed Fay is NOT a giant kill (same rating direction); Eve's
    # elim loss to Alice is not a kill either (Eve did not win it). The upset
    # Alice pulled beating Eve (a 150+ point gap, in an elim) should show up.
    assert riv["ups"], "the elimination upset from the fixture should be recorded"


def test_build_circ_output_round_trips_through_the_shipped_vlq_decoder():
    out = _run_build("build_circ.js", _bundle())
    circ = out["CIRC"]
    decoded = _run_decode(circ)
    assert decoded["n"] == circ["n"]
    assert decoded["edges"] == circ["edges"]
    assert decoded["idsSorted"] is True
    assert decoded["degSum"] == circ["edges"], (
        "sum of forward degree must equal the edge count - deg[i] counts only "
        "edges to higher-numbered neighbours")
    assert decoded["meetChunks"] == circ["edges"], (
        "one 3-character meet chunk per forward edge")


def test_build_circ_groups_partition_every_node_exactly_once():
    out = _run_build("build_circ.js", _bundle())
    circ = out["CIRC"]
    assert sum(g["size"] for g in circ["groups"]) == circ["n"]
    assert len(circ["groups"]) == circ["count"]


def test_build_circ_modularity_is_a_fraction():
    out = _run_build("build_circ.js", _bundle())
    # Modularity of a real graph can dip slightly negative for a pathological
    # partition, but never below -0.5 or above 1 - if it does, the Louvain
    # port has a sign or normalisation bug.
    assert -0.5 <= out["CIRC"]["mod"] <= 1.0
