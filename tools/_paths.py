"""Repo root and data paths for the tools/ scripts.

Every existing script in here opens the database through
``os.path.expanduser("~/debate-elo")``, which stopped existing in the 2026-06
reorg - the repo now lives under ``~/Code/THOMAS/Debate Elo``. Rather than bake
a second absolute path that will rot the same way, resolve the root from this
file's own location, which is correct wherever the checkout sits.

New tools should ``from _paths import ROOT, DATA, connect``. The older ones are
left alone: they are the recorded prior art for measurements already made, and
rewriting their headers would make it look as though those numbers were produced
by code that has since changed.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
DB = DATA / "npdl.sqlite"
REPORTS = ROOT / "reports"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def connect():
    from npdl_elo import db
    return db.connect(str(DB))


def params():
    """The shipped Elo parameters."""
    import json
    from npdl_elo.ratings import EloParams
    return EloParams(**json.load(open(DATA / "elo_params.json")))
