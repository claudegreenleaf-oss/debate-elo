"""Turn Tabroom tournament dumps into a normalised match database.

The unit of record is a *match*: one debate between a government entry and an
opposition entry in one section, carrying the ballot split (2-1, 3-0, 1-0 ...).
Byes, forfeits and unjudged sections are dropped rather than scored, because
feeding them to a rating system invents evidence that does not exist.
"""
from __future__ import annotations

import logging
import re
import sqlite3

from . import config, fetch
from .config import season_of

log = logging.getLogger(__name__)

TRAILING_CODE_RE = re.compile(r"\s+([A-Z][A-Za-z]{0,3})$")


def _school_from(code: str | None, name: str | None) -> str | None:
    """Best-effort school name out of a Tabroom entry code.

    Codes look like "Menlo-Atherton AL" (school + partner initials) or
    "Campolindo Harvey & Babb" (school + surnames).
    """
    if not code:
        return None
    code = code.strip()
    if name:
        name = name.strip()
        if code.endswith(name) and len(code) > len(name):
            return code[: -len(name)].strip() or None
    if m := TRAILING_CODE_RE.search(code):
        head = code[: m.start()].strip()
        if head:
            return head
    return None


def _ballot_won(ballot: dict) -> int | None:
    for score in ballot.get("scores") or []:
        if score.get("tag") == "winloss" and score.get("value") is not None:
            try:
                return 1 if float(score["value"]) > 0 else 0
            except (TypeError, ValueError):
                return None
    return None


def _ballot_speakers(ballot: dict) -> list[tuple[int, float | None]]:
    out: list[tuple[int, float | None]] = []
    for score in ballot.get("scores") or []:
        if score.get("tag") == "point" and score.get("speaker"):
            try:
                pts = float(score["value"]) if score.get("value") is not None else None
            except (TypeError, ValueError):
                pts = None
            out.append((int(score["speaker"]), pts))
    return out


def _sorted_rounds(event: dict) -> list[dict]:
    rounds = [r for r in (event.get("rounds") or []) if r.get("sections")]

    def key(r: dict) -> tuple:
        label = r.get("name")
        try:
            num = float(label)
        except (TypeError, ValueError):
            num = 1e6  # named rounds (Finals, Semis) sort after numbered ones
        return (str(r.get("start_time") or ""), num, str(r.get("id")))

    return sorted(rounds, key=key)


def ingest_tournament(
    conn: sqlite3.Connection, info: dict, dump: dict | None = None,
    fmt: str | None = None,
) -> dict:
    """Load one tournament (as returned by discover.inspect) into the database.

    ``info["events"]`` has already been narrowed to one format by discovery, so
    ``fmt`` only labels the rows; it does not re-select anything.
    """
    fmt = fmt or config.FORMAT
    tourn_id = info["tourn_id"]
    dump = dump or fetch.tournament_dump(tourn_id)
    if not dump:
        return {"matches": 0, "skipped": "no dump"}

    tstart = (info.get("start") or dump.get("start") or "")[:19]
    conn.execute(
        "INSERT OR REPLACE INTO tournaments VALUES (?,?,?,?,?,?,?,?)",
        (
            tourn_id, info.get("name") or dump.get("name"), info.get("webname"),
            tstart, info.get("season") or season_of(tstart),
            info.get("city"), info.get("state"), info.get("source"),
        ),
    )

    # School rosters: real names for every competitor the tournament registered.
    for school in dump.get("schools") or []:
        # The school's own name, kept against its chapter id. This is the only
        # source of a school for debaters whose entry code carries none.
        ch, cname = school.get("chapter"), school.get("name")
        if ch is not None and cname:
            conn.execute(
                "INSERT INTO chapters (chapter, name) VALUES (?,?)"
                " ON CONFLICT(chapter) DO UPDATE SET name=COALESCE(excluded.name, name)",
                (int(ch), str(cname).strip()))
        for student in school.get("students") or []:
            sid = student.get("id")
            if sid is None:
                continue
            first, last = student.get("first"), student.get("last")
            if not (first or last):
                continue
            conn.execute(
                "INSERT OR IGNORE INTO tournament_students VALUES (?,?,?)",
                (tourn_id, int(sid), student.get("chapter")))
            conn.execute(
                "INSERT INTO students (person_id, first, last, chapter)"
                " VALUES (?,?,?,?) ON CONFLICT(person_id) DO UPDATE SET"
                " first=COALESCE(excluded.first, first),"
                " last=COALESCE(excluded.last, last)",
                (int(sid), first, last, student.get("chapter")))

    # Judge workload across every event at this tournament, in this format or
    # not: a judge's reliability comes from their whole record, so someone with
    # three hundred policy rounds is not read as a first-timer in LD.
    judged: dict[int, list[int]] = {}
    rated_ids = {int(e["event_id"]) for e in info["events"] if e.get("event_id")}
    for cat in dump.get("categories") or []:
        for event in cat.get("events") or []:
            in_format = int(event.get("id") or 0) in rated_ids
            for rnd in event.get("rounds") or []:
                for section in rnd.get("sections") or []:
                    for ballot in section.get("ballots") or []:
                        jid = ballot.get("judge_person")
                        if not jid:
                            continue
                        rec = judged.setdefault(int(jid), [0, 0])
                        rec[0] += 1
                        rec[1] += int(in_format)
    for jid, (total, in_fmt) in judged.items():
        conn.execute(
            "INSERT OR REPLACE INTO judge_activity"
            " (judge_id, tourn_id, date, ballots, in_format) VALUES (?,?,?,?,?)",
            (jid, tourn_id, tstart[:10], total, in_fmt))

    wanted = {int(e["event_id"]): e for e in info["events"] if e.get("event_id")}
    stats = {"matches": 0, "byes": 0, "entries": 0, "rounds": 0}

    for cat in dump.get("categories") or []:
        for event in cat.get("events") or []:
            eid = int(event.get("id") or 0)
            if eid not in wanted:
                continue
            meta = wanted[eid]
            conn.execute(
                "INSERT OR REPLACE INTO events"
                " (event_id, tourn_id, name, abbr, category, division, format)"
                " VALUES (?,?,?,?,?,?,?)",
                (eid, tourn_id, meta.get("name"), meta.get("abbr"),
                 meta.get("category"), meta.get("division"), fmt),
            )

            # Pass 1: entry roster. Elimination ballots frequently carry no
            # speaker points, so entry->debater links must be harvested from
            # every ballot in the event before matches are built.
            entry_meta: dict[int, tuple[str | None, str | None]] = {}
            entry_people: dict[int, set[int]] = {}
            for rnd in event.get("rounds") or []:
                for section in rnd.get("sections") or []:
                    for ballot in section.get("ballots") or []:
                        entry = ballot.get("entry")
                        if not entry:
                            continue
                        entry = int(entry)
                        entry_meta.setdefault(
                            entry, (ballot.get("entry_code"), ballot.get("entry_name"))
                        )
                        for pid, _ in _ballot_speakers(ballot):
                            entry_people.setdefault(entry, set()).add(pid)

            for entry, (code, name) in entry_meta.items():
                conn.execute(
                    "INSERT OR REPLACE INTO entries VALUES (?,?,?,?,?,?)",
                    (entry, tourn_id, eid, code, name, _school_from(code, name)),
                )
                for pid in entry_people.get(entry, ()):
                    # Register the person before linking; names are resolved
                    # later (see identity.py) since dumps carry no roster.
                    conn.execute(
                        "INSERT OR IGNORE INTO debaters (person_id, first_seen,"
                        " last_seen) VALUES (?,?,?)",
                        (pid, tstart[:10], tstart[:10]),
                    )
                    conn.execute(
                        "UPDATE debaters SET first_seen=MIN(first_seen,?),"
                        " last_seen=MAX(last_seen,?) WHERE person_id=?",
                        (tstart[:10], tstart[:10], pid),
                    )
                    conn.execute(
                        "INSERT OR IGNORE INTO entry_debaters VALUES (?,?)", (entry, pid)
                    )
            stats["entries"] += len(entry_meta)

            # Pass 2: rounds and matches.
            for seq, rnd in enumerate(_sorted_rounds(event), start=1):
                rid = int(rnd.get("id") or 0)
                rtype = (rnd.get("type") or "").lower()
                is_elim = int(rtype in {"elim", "final", "elimination"})
                conn.execute(
                    "INSERT OR REPLACE INTO rounds VALUES (?,?,?,?,?,?,?,?)",
                    (rid, eid, tourn_id, str(rnd.get("name")), rtype,
                     rnd.get("start_time"), seq, is_elim),
                )
                stats["rounds"] += 1
                sort_key = f"{tstart[:10]}|{tourn_id:07d}|{seq:03d}|{eid:08d}"

                for section in rnd.get("sections") or []:
                    made = _ingest_section(
                        conn, section, rid, eid, tourn_id, sort_key, entry_people
                    )
                    if made:
                        stats["matches"] += 1
                    else:
                        stats["byes"] += 1

    conn.commit()
    return stats


def _ingest_section(
    conn: sqlite3.Connection,
    section: dict,
    round_id: int,
    event_id: int,
    tourn_id: int,
    sort_key: str,
    entry_people: dict[int, set[int]],
) -> bool:
    """Build at most one match from a section. Returns True if a match was stored."""
    by_entry: dict[int, list[dict]] = {}
    for ballot in section.get("ballots") or []:
        if ballot.get("entry"):
            by_entry.setdefault(int(ballot["entry"]), []).append(ballot)

    # A bye or a walkover leaves a single entry in the room; nothing was contested.
    if len(by_entry) != 2:
        return False

    sides: dict[int, list[dict]] = {}
    for entry, ballots in by_entry.items():
        side = next((b.get("side") for b in ballots if b.get("side") in (1, 2)), None)
        sides[entry] = side

    entries = list(by_entry)
    gov = next((e for e in entries if sides[e] == 1), None)
    opp = next((e for e in entries if sides[e] == 2), None)
    if gov is None or opp is None:
        # Side data missing (rare, older tournaments): keep the match but mark
        # it side-unknown by ordering deterministically on entry id.
        gov, opp = sorted(entries)

    tally: dict[int, tuple[float, int, float | None]] = {}
    for entry in (gov, opp):
        wins = 0.0
        counted = 0
        points = 0.0
        point_ballots = 0
        for ballot in by_entry[entry]:
            won = _ballot_won(ballot)
            if won is None:
                continue
            wins += won
            counted += 1
            spk = _ballot_speakers(ballot)
            vals = [p for _, p in spk if p is not None]
            if vals:
                points += sum(vals)
                point_ballots += 1
        avg_points = points / point_ballots if point_ballots else None
        tally[entry] = (wins, counted, avg_points)

    gov_wins, gov_n, gov_pts = tally[gov]
    opp_wins, opp_n, opp_pts = tally[opp]
    n_ballots = max(gov_n, opp_n)
    decided = gov_wins + opp_wins

    # Require a real decision: at least one ballot, and the ballot count on each
    # side agreeing with the number of judges who actually rendered a decision.
    if n_ballots == 0 or decided == 0 or gov_n != opp_n:
        return False
    if abs(decided - n_ballots) > 1e-6:
        # Double-wins / double-losses indicate a data problem, not a result.
        return False

    cur = conn.execute(
        "INSERT INTO matches (round_id, event_id, tourn_id, section_id, gov_entry,"
        " opp_entry, gov_ballots, opp_ballots, n_ballots, gov_score, gov_points,"
        " opp_points, sort_key) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (round_id, event_id, tourn_id, int(section.get("id") or 0), gov, opp,
         gov_wins, opp_wins, n_ballots, gov_wins / n_ballots, gov_pts, opp_pts,
         sort_key),
    )
    match_id = cur.lastrowid

    for entry in (gov, opp):
        for ballot in by_entry[entry]:
            won = _ballot_won(ballot)
            if won is None:
                continue
            bid = int(ballot.get("id") or 0)
            judge_name = " ".join(
                x for x in (ballot.get("judge_first"), ballot.get("judge_last")) if x
            )
            conn.execute(
                "INSERT OR REPLACE INTO ballots VALUES (?,?,?,?,?,?,?)",
                (bid, match_id, entry, ballot.get("judge_person"), judge_name or None,
                 ballot.get("side"), won),
            )
            for pid, pts in _ballot_speakers(ballot):
                conn.execute(
                    "INSERT INTO speaker_points VALUES (?,?,?)", (bid, pid, pts)
                )
    return True
