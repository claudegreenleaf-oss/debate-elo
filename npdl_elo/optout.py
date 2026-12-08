"""The removal request pipeline: data/optout.txt, honoured at publish.

Anyone who debated and wants their record off the public site can ask. The
mechanics: a plain-text blocklist (``data/optout.txt``), one entry per line, a
Tabroom person id or an *exact* display name, plus a free-text reason after a
tab. ``resolve()`` turns that file into a set of ``person_id``\\ s; the caller
(``publish.clean`` and ``publish.publish``) does the actual scrubbing and
exclusion, because it is the one place that already knows how to touch every
table safely.

What "honoured" means, precisely - the request is to be REMOVED, not to have
history rewritten:

* Their own row disappears from every published, per-person table:
  ``debater_ratings``, ``season_ratings``, ``partnerships``, and therefore
  from ``bundle.json``'s ``debaters`` list, the search index (built from
  ``debater_ratings``), and their own key in ``history``.
* Their MATCHES do not disappear. An opponent's rating was earned partly by
  playing this round, and erasing the round would silently change every
  opponent's Elo - the request is about this person's own listing, not about
  rewriting the record of who beat whom. Where the round still has to be
  shown (an opponent's history, a results panel, the six-degrees chain), the
  identity is replaced with the constant string "Withdrawn debater" - no
  name, no school, no id a reader could look up.

Name matching is exact and case-sensitive on purpose: a fuzzy match on a
common name is how an opt-out request quietly removes the WRONG person. If a
name matches more than one person, that is reported and nobody is touched -
see ``resolve()``.
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from .config import DATA

log = logging.getLogger(__name__)

OPTOUT_FILE = DATA / "optout.txt"

HEADER = """\
# Debate Elo opt-out list.
#
# One entry per line: a Tabroom person id, OR an exact display name (as it
# appears on the site), a tab, then a reason. The reason is kept for our own
# records and is never shown publicly. Lines starting with # are comments.
#
# To request removal: email OPTOUT_EMAIL_PLACEHOLDER with your name (as it
# appears on the site) or your Tabroom id, and we will add you here.
#
# Honoured by npdl_elo.optout / npdl_elo.publish at publish time: your rating,
# season and partnership rows are removed, and your name is replaced with
# "Withdrawn debater" wherever a round involving you is still shown (your
# matches stay in the data so your opponents' ratings remain correct).
#
# Add an entry with:
#   PYTHONPATH=. python -m tools.optout add <id-or-"Exact Name"> "<reason>"
"""


@dataclass(frozen=True)
class OptoutEntry:
    """One line of data/optout.txt, before resolution."""
    value: str      # a bare person_id, or an exact display name
    reason: str
    line_no: int


def parse_file(path: Path | None = None) -> list[OptoutEntry]:
    """Read the blocklist. Missing file is not an error - nobody has opted out."""
    if path is None:
        path = OPTOUT_FILE
    if not path.exists():
        return []
    entries = []
    for i, raw in enumerate(path.read_text().splitlines(), 1):
        line = raw.strip("\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # Tab-separated: value, then reason. A reason may contain spaces but
        # not a literal tab, which is the one thing this format cannot quote.
        parts = line.split("\t", 1)
        value = parts[0].strip()
        reason = parts[1].strip() if len(parts) > 1 else ""
        if not value:
            raise ValueError(f"{path}:{i}: empty entry (a bare tab with no value)")
        entries.append(OptoutEntry(value=value, reason=reason, line_no=i))
    return entries


def _ensure_schema(conn: sqlite3.Connection) -> None:
    # publish.CLEAN_SCHEMA also creates this table, but that script only runs
    # inside publish.publish() - after publish.clean(), which is where this
    # module's resolve()/scrub_identity() are actually called from. Created
    # here too, idempotently, so opt-out does not depend on running order.
    conn.execute("""
        CREATE TABLE IF NOT EXISTS optout_resolved (
            person_id  INTEGER PRIMARY KEY,
            source     TEXT,
            reason     TEXT
        )""")


def resolve(conn: sqlite3.Connection, path: Path | None = None) -> dict[int, str]:
    """Turn the blocklist into {person_id: reason}, matching and caching as needed.

    An id entry resolves directly. A name entry is matched against the
    CURRENT ``debaters.display_name`` - which is only meaningful before that
    field has been overwritten, so a name already recorded in
    ``optout_resolved`` (from an earlier run) is trusted without re-matching;
    only entries not yet in the cache are matched fresh. Raises on a name that
    matches nobody-not-yet-cached (probably a typo - nothing to remove is
    itself worth knowing) or matches more than one person (ambiguous; require
    the id instead rather than guess).

    ``path`` defaults to the module-level ``OPTOUT_FILE``, looked up at CALL
    time rather than bound as the parameter's default - so a test (or a tool
    that points ``NPDL_ELO_DATA`` elsewhere) can monkeypatch
    ``optout.OPTOUT_FILE`` and have every caller that does not pass its own
    path pick that up, including ``publish.clean``/``publish.publish``, which
    always call this with no path.
    """
    if path is None:
        path = OPTOUT_FILE
    _ensure_schema(conn)
    entries = parse_file(path)
    cache_rows = list(conn.execute(
        "SELECT person_id, source, reason FROM optout_resolved"))
    cached = {row["source"]: (row["person_id"], row["reason"]) for row in cache_rows}

    resolved: dict[int, str] = {}
    # Anyone already cached stays opted out even if a later run of this
    # function is not given their line again (the file is the SOURCE of new
    # requests, not the complete state - a line should not need to stay in
    # the file forever for the removal to stick).
    for row in cache_rows:
        resolved[row["person_id"]] = row["reason"]

    for e in entries:
        if e.value in cached:
            pid = cached[e.value][0]
            resolved[pid] = e.reason or cached[e.value][1]
            conn.execute(
                "UPDATE optout_resolved SET reason=? WHERE person_id=?",
                (resolved[pid], pid))
            continue

        if e.value.isdigit():
            pid = int(e.value)
            row = conn.execute(
                "SELECT 1 FROM debaters WHERE person_id=?", (pid,)).fetchone()
            if not row:
                log.warning(
                    "optout: person_id %s (line %d) is not in debaters - "
                    "recording it anyway, in case they are added on a future "
                    "ingest", pid, e.line_no)
        else:
            matches = [r[0] for r in conn.execute(
                "SELECT person_id FROM debaters WHERE display_name=?", (e.value,))]
            if len(matches) > 1:
                raise ValueError(
                    f"{path}:{e.line_no}: \"{e.value}\" matches {len(matches)} "
                    f"different person ids {matches} - an opt-out by name must be "
                    "unambiguous. Use the person_id instead.")
            if not matches:
                log.warning(
                    "optout: \"%s\" (line %d) matches nobody in debaters - "
                    "typo, or already removed under a different name; not "
                    "recorded until it matches someone", e.value, e.line_no)
                continue
            pid = matches[0]

        resolved[pid] = e.reason
        conn.execute(
            "INSERT OR REPLACE INTO optout_resolved (person_id, source, reason)"
            " VALUES (?,?,?)", (pid, e.value, e.reason))
    conn.commit()
    return resolved


WITHDRAWN_NAME = "Withdrawn debater"


def scrub_identity(conn: sqlite3.Connection, person_ids) -> int:
    """Overwrite the identity fields for every resolved id, in place.

    Run from ``publish.clean()``, BEFORE ``resolve()`` is called again on a
    later run - which is why name matching happens against the value cached
    in ``optout_resolved`` rather than re-reading ``display_name`` once this
    has run once. Idempotent: scrubbing an already-scrubbed row writes the
    same values back.

    Matches, entries and entry_debaters are deliberately untouched - see the
    module docstring. Removing a row there would either delete a round
    outright (changing an opponent's rounds-played and rating) or, for a
    2-person team, silently turn their partner's entry into what looks like a
    solo one.
    """
    ids = list(person_ids)
    n = 0
    for pid in ids:
        n += conn.execute(
            "UPDATE debaters SET display_name=?, last_name=NULL, school=NULL"
            " WHERE person_id=?", (WITHDRAWN_NAME, pid)).rowcount
        conn.execute(
            "UPDATE students SET first=NULL, last=NULL WHERE person_id=?", (pid,))
    return n
