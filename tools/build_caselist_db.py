"""Build data/caselist.sqlite from the opencaselist mirror.

The mirror (~/debate-search/data/meta/<caselist>/<School>.json on a6000-box,
never fetched live - see npdl_elo/caselist.py's module docstring) is read
ONLY from a private copy under this package's own directory; it never writes
back to the shared mirror. One row per school per caselist, holding every
team it registered and every round each team disclosed.

    python tools/build_caselist_db.py --source ~/debate-search-rounds/data/meta \\
        --out data/caselist.sqlite

The ``cites`` table comes from each team record's own embedded ``cites``
array in the meta files, which carries a ``round_id`` that joins straight to
``rounds``. The mirror also has a separate ``data/cards/<caselist>-cites.jsonl.gz``
per caselist, checked and NOT used here: those records key a cite by
(school, team, side, tournament, round) rather than by round_id, so folding
them in would mean re-solving the same string-matching problem this table
exists to avoid, for a source that is otherwise identical.

Idempotent: given the same source files, two runs produce byte-identical
tables (see tests/test_caselist.py's determinism test, and the box-level
sha256 check in this package's report). Primary keys are the caselist's own
``team_id``/``round_id``/``cite_id`` - confirmed by direct check to be unique
across the WHOLE opencaselist install, not just within one caselist, because
opencaselist runs the three high-school formats as one shared database with
one id sequence (0 collisions found comparing hsld25's and hspf25's team_id
sets, which overlap almost entirely in RANGE but not in a single value). A
build still verifies this on every run and fails loudly if a later file ever
disagrees with an id it already wrote.
"""
from __future__ import annotations

import argparse
import datetime
import glob
import json
import logging
import os
import pathlib
import sqlite3
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from npdl_elo import caselist  # noqa: E402

log = logging.getLogger("build_caselist_db")

DEFAULT_OUT = pathlib.Path(__file__).resolve().parents[1] / "data" / "caselist.sqlite"

SCHEMA = """
PRAGMA journal_mode=WAL;

CREATE TABLE meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE caselists (
    caselist   TEXT PRIMARY KEY,
    format     TEXT,
    season     INTEGER,
    n_schools  INTEGER,
    n_teams    INTEGER,
    n_rounds   INTEGER
);

CREATE TABLE schools (
    caselist   TEXT,
    school     TEXT,
    school_id  INTEGER,
    PRIMARY KEY (caselist, school)
);

CREATE TABLE teams (
    team_id      INTEGER PRIMARY KEY,
    caselist     TEXT,
    format       TEXT,
    season       INTEGER,
    school       TEXT,
    school_id    INTEGER,
    name         TEXT,
    display_name TEXT,
    archived     INTEGER,
    created_at   TEXT
);
CREATE INDEX ix_teams_caselist ON teams(caselist);
CREATE INDEX ix_teams_school   ON teams(caselist, school);

CREATE TABLE rounds (
    round_id     INTEGER PRIMARY KEY,
    team_id      INTEGER REFERENCES teams(team_id),
    caselist     TEXT,
    format       TEXT,
    season       INTEGER,
    side         TEXT,
    tournament   TEXT,
    round_label  TEXT,
    opponent     TEXT,
    judge        TEXT,
    report       TEXT,
    opensource   TEXT,
    created_at   TEXT
);
CREATE INDEX ix_rounds_team       ON rounds(team_id);
CREATE INDEX ix_rounds_tournament ON rounds(caselist, tournament);

-- Bookkeeping only: WHICH rounds had a cite record, not the record's own
-- evidence text. The full card/document text this table's "cites" field
-- originally carried already lives in the debate-search mirror (and, more
-- fully, in data/cards/<caselist>.jsonl.gz there) - copying it here made the
-- database 3.3 GB for 440,645 rows, almost all of it in this one column.
-- cites_length keeps the one fact a size like that would otherwise lose: how
-- much text was disclosed, without disclosing it a second time.
CREATE TABLE cites (
    cite_id      INTEGER PRIMARY KEY,
    round_id     INTEGER REFERENCES rounds(round_id),
    team_id      INTEGER,
    title        TEXT,
    cites_length INTEGER,
    created_at   TEXT
);
CREATE INDEX ix_cites_round ON cites(round_id);

CREATE TABLE positions (
    round_id       INTEGER REFERENCES rounds(round_id),
    seq            INTEGER,
    side           TEXT,
    position_raw   TEXT,
    position_norm  TEXT,
    PRIMARY KEY (round_id, seq)
);
"""

# Required keys per record. A missing one is a malformed mirror file, not a
# skippable oddity - fail loudly rather than write a row with silent NULLs
# that would look like a real absence of data.
_TEAM_KEYS = ("team_id", "school_id", "name", "display_name", "archived", "created_at")
_ROUND_KEYS = ("round_id", "team_id", "side", "tournament", "round",
               "opponent", "judge", "report", "opensource", "created_at")
_CITE_KEYS = ("cite_id", "round_id", "title", "cites", "created_at")


def _require(d: dict, keys: tuple[str, ...], what: str) -> None:
    missing = [k for k in keys if k not in d]
    if missing:
        raise ValueError(f"malformed {what}: missing {missing} in {d!r}")


def iter_school_files(source: pathlib.Path, families: tuple[str, ...]) -> list[pathlib.Path]:
    """Every school JSON under the source dir, for the given caselist families,
    sorted so a rebuild always processes files in the same order."""
    out: list[pathlib.Path] = []
    for entry in sorted(os.listdir(source)):
        parsed = caselist.parse_caselist_id(entry)
        if parsed is None:
            continue
        family, _fmt, _season = parsed
        if family not in families:
            continue
        cdir = source / entry
        if not cdir.is_dir():
            continue
        out.extend(sorted(pathlib.Path(p) for p in glob.glob(str(cdir / "*.json"))))
    return out


def build(source: pathlib.Path, out: pathlib.Path,
          families: tuple[str, ...] = tuple(caselist.CASELIST_FAMILIES)) -> dict:
    files = iter_school_files(source, families)
    if not files:
        raise ValueError(f"no caselist files found under {source} for {families}")

    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    conn = sqlite3.connect(out)
    conn.executescript(SCHEMA)

    seen_team_ids: dict[int, dict] = {}
    seen_round_ids: dict[int, dict] = {}
    seen_cite_ids: dict[int, dict] = {}
    caselist_stats: dict[str, dict] = {}
    skipped_positions = 0
    rounds_with_position = 0
    rounds_total = 0
    mtimes = []

    for path in files:
        mtimes.append(os.path.getmtime(path))
        with open(path, encoding="utf-8") as fh:
            doc = json.load(fh)
        _require(doc, ("caselist", "school", "teams"), "school file")
        cl = doc["caselist"]
        parsed = caselist.parse_caselist_id(cl)
        if parsed is None:
            raise ValueError(f"{path}: unrecognised caselist id {cl!r}")
        family, fmt, season = parsed
        school = doc["school"]

        stats = caselist_stats.setdefault(
            cl, {"format": fmt, "season": season, "schools": set(),
                 "n_teams": 0, "n_rounds": 0})
        stats["schools"].add(school)

        conn.execute(
            "INSERT OR IGNORE INTO schools (caselist, school, school_id) VALUES (?,?,?)",
            (cl, school, doc["teams"][0]["team"]["school_id"] if doc["teams"] else None),
        )

        for team_rec in doc["teams"]:
            _require(team_rec, ("team", "rounds"), f"team record in {path}")
            t = team_rec["team"]
            _require(t, _TEAM_KEYS, f"team in {path}")
            tid = t["team_id"]
            row = (tid, cl, fmt, season, school, t["school_id"], t["name"],
                   t["display_name"], t["archived"], t["created_at"])
            if tid in seen_team_ids and seen_team_ids[tid] != row:
                raise ValueError(
                    f"team_id {tid} collides: {seen_team_ids[tid]} vs {row} "
                    f"in {path} - the global-uniqueness assumption is wrong"
                )
            seen_team_ids[tid] = row
            stats["n_teams"] += 1

            for r in team_rec["rounds"]:
                _require(r, _ROUND_KEYS, f"round in {path} team {tid}")
                rid = r["round_id"]
                rrow = (rid, tid, cl, fmt, season, r["side"], r["tournament"],
                        r["round"], r["opponent"], r["judge"], r["report"],
                        r["opensource"], r["created_at"])
                if rid in seen_round_ids and seen_round_ids[rid] != rrow:
                    raise ValueError(
                        f"round_id {rid} collides: {seen_round_ids[rid]} vs "
                        f"{rrow} in {path}"
                    )
                seen_round_ids[rid] = rrow
                stats["n_rounds"] += 1
                rounds_total += 1

                positions = caselist.extract_positions(r["report"])
                if positions:
                    rounds_with_position += 1
                else:
                    skipped_positions += 1

            for c in team_rec.get("cites") or []:
                _require(c, _CITE_KEYS, f"cite in {path} team {tid}")
                cid = c["cite_id"]
                crow = (cid, c["round_id"], tid, c["title"], len(c["cites"] or ""), c["created_at"])
                if cid in seen_cite_ids and seen_cite_ids[cid] != crow:
                    raise ValueError(
                        f"cite_id {cid} collides: {seen_cite_ids[cid]} vs {crow} in {path}"
                    )
                seen_cite_ids[cid] = crow

    # Write in primary-key order, so the on-disk row order (and therefore a
    # `.dump`) is the same on every rebuild regardless of file-scan order.
    conn.executemany(
        "INSERT INTO teams VALUES (?,?,?,?,?,?,?,?,?,?)",
        (seen_team_ids[k] for k in sorted(seen_team_ids)),
    )
    conn.executemany(
        "INSERT INTO rounds VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (seen_round_ids[k] for k in sorted(seen_round_ids)),
    )
    conn.executemany(
        "INSERT INTO cites VALUES (?,?,?,?,?,?)",
        (seen_cite_ids[k] for k in sorted(seen_cite_ids)),
    )

    position_rows = []
    for rid in sorted(seen_round_ids):
        report = seen_round_ids[rid][10]
        for pos in caselist.extract_positions(report):
            position_rows.append((rid, pos.seq, pos.side, pos.position_raw, pos.position_norm))
    conn.executemany("INSERT INTO positions VALUES (?,?,?,?,?)", position_rows)

    conn.executemany(
        "INSERT INTO caselists VALUES (?,?,?,?,?,?)",
        sorted(
            (cl, s["format"], s["season"], len(s["schools"]), s["n_teams"], s["n_rounds"])
            for cl, s in caselist_stats.items()
        ),
    )

    report = {
        "n_files": len(files),
        "n_caselists": len(caselist_stats),
        "n_schools": sum(len(s["schools"]) for s in caselist_stats.values()),
        "n_teams": len(seen_team_ids),
        "n_rounds": len(seen_round_ids),
        "n_cites": len(seen_cite_ids),
        "rounds_with_position": rounds_with_position,
        "rounds_without_position": skipped_positions,
        "position_rate": rounds_with_position / rounds_total if rounds_total else 0.0,
    }

    conn.executemany(
        "INSERT INTO meta VALUES (?,?)",
        [
            ("source_dir", str(source)),
            ("source_file_count", str(len(files))),
            ("source_mtime_min", repr(min(mtimes)) if mtimes else ""),
            ("source_mtime_max", repr(max(mtimes)) if mtimes else ""),
            ("n_schools", str(report["n_schools"])),
            ("n_teams", str(report["n_teams"])),
            ("n_rounds", str(report["n_rounds"])),
            ("n_cites", str(report["n_cites"])),
            ("position_extraction_rate", f"{report['position_rate']:.4f}"),
            # Wall-clock, so it is the one meta row a determinism check has to
            # exclude on purpose - everything else here is a function of the
            # source files alone.
            ("build_date", datetime.datetime.now(datetime.timezone.utc).isoformat()),
        ],
    )
    conn.commit()
    conn.close()
    return report


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", required=True, type=pathlib.Path,
                    help="directory holding <caselist>/<School>.json (a private copy of the mirror)")
    p.add_argument("--out", type=pathlib.Path, default=DEFAULT_OUT)
    p.add_argument("--families", default=",".join(caselist.CASELIST_FAMILIES),
                    help="comma-separated caselist family prefixes, e.g. hsld,hspf,hspolicy")
    p.add_argument("-v", "--verbose", action="store_true")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                         format="%(levelname)-7s %(message)s")

    families = tuple(f.strip() for f in args.families.split(",") if f.strip())
    report = build(args.source, args.out, families)
    for k, v in report.items():
        log.info("%s: %s", k, v)
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
