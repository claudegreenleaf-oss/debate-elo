"""Attach human-readable names to Tabroom person ids.

Tabroom's public dumps identify a debater only by a numeric ``speaker`` id on
their speaker-point rows. That id is stable across tournaments and seasons -
which is exactly what a rating system needs - but it carries no name. The only
name material available is the *entry* label, e.g.::

    entry_code = "Menlo-Atherton AL"
    entry_name = "Adl-Tabatabai & Liu"

which names the partnership, not the individuals, and gives no clue which of the
two person ids owns which surname.

The fix is constraint propagation. A debater's surname must appear in the label
of *every* entry they have ever competed in, so intersecting those label sets
usually collapses to a single surname as soon as someone changes partners. Pairs
who never split are then resolved by elimination once either partner is known
through some other entry, and that inference cascades.
"""
from __future__ import annotations

import logging
import re
import sqlite3
from collections import Counter, defaultdict

log = logging.getLogger(__name__)

SPLIT_RE = re.compile(r"\s*(?:&|\+|/|,| and )\s*", re.I)
SUFFIX_RE = re.compile(r"\b(jr|sr|ii|iii|iv)\.?$", re.I)


def _surnames(entry_name: str | None) -> list[str]:
    """Surnames present in an entry label, in label order."""
    if not entry_name:
        return []
    parts = [p.strip() for p in SPLIT_RE.split(entry_name) if p.strip()]
    out = []
    for part in parts:
        part = SUFFIX_RE.sub("", part).strip()
        if not part:
            continue
        # "Vera Geshev" -> Geshev; "Adl-Tabatabai" -> Adl-Tabatabai
        tokens = part.split()
        out.append(tokens[-1] if len(tokens) > 1 else part)
    return out


def resolve_all(conn: sqlite3.Connection) -> int:
    """Fill debaters.last_name / school / display_name. Returns count named."""
    entries: dict[int, dict] = {}
    for row in conn.execute(
        "SELECT entry_id, code, name, school FROM entries"
    ):
        entries[row["entry_id"]] = {
            "surnames": _surnames(row["name"]),
            "school": row["school"],
        }

    people: dict[int, list[int]] = defaultdict(list)
    entry_people: dict[int, list[int]] = defaultdict(list)
    for row in conn.execute("SELECT entry_id, person_id FROM entry_debaters"):
        people[row["person_id"]].append(row["entry_id"])
        entry_people[row["entry_id"]].append(row["person_id"])

    # Candidate surname set per person: intersection over all their entries.
    candidates: dict[int, set[str]] = {}
    for pid, eids in people.items():
        cand: set[str] | None = None
        for eid in eids:
            names = set(entries.get(eid, {}).get("surnames") or [])
            if not names:
                continue
            cand = names if cand is None else (cand & names)
            if not cand:  # contradiction (typo / renamed entry): restart
                cand = names
        candidates[pid] = cand or set()

    resolved: dict[int, str] = {
        pid: next(iter(c)) for pid, c in candidates.items() if len(c) == 1
    }

    # Elimination: on a two-person entry, a known partner fixes the other.
    for _ in range(40):
        progress = False
        for eid, pids in entry_people.items():
            surnames = entries.get(eid, {}).get("surnames") or []
            # Works for any entry size: if all but one member is known, the
            # remaining surname belongs to the remaining debater.
            if len(pids) != len(surnames) or len(pids) < 2:
                continue
            known = [p for p in pids if p in resolved]
            unknown = [p for p in pids if p not in resolved]
            if len(known) == 1 and len(unknown) == 1:
                taken = resolved[known[0]]
                left = [s for s in surnames if s != taken]
                if len(left) == 1:
                    resolved[unknown[0]] = left[0]
                    candidates[unknown[0]] = {left[0]}
                    progress = True
        if not progress:
            break

    # Schools: whichever school the person competed for most often.
    schools: dict[int, str | None] = {}
    for pid, eids in people.items():
        counts = Counter(
            entries[eid]["school"] for eid in eids if entries.get(eid, {}).get("school")
        )
        schools[pid] = counts.most_common(1)[0][0] if counts else None

    # Real names from the school rosters win outright where present; the
    # partnership-label inference below is only a fallback for competitors the
    # roster never listed.
    roster: dict[int, tuple[str | None, str | None]] = {}
    try:
        roster = {
            r["person_id"]: (r["first"], r["last"])
            for r in conn.execute("SELECT person_id, first, last FROM students")
        }
    except sqlite3.OperationalError:
        roster = {}

    named = 0
    for pid in people:
        if pid in roster:
            first, last = roster[pid]
            full = " ".join(x for x in (first, last) if x).strip()
            if full:
                school = schools.get(pid)
                conn.execute(
                    "UPDATE debaters SET last_name=?, school=?, display_name=?"
                    " WHERE person_id=?",
                    (last or full, school,
                     f"{full} ({school})" if school else full, pid))
                named += 1
                continue
        last = resolved.get(pid)
        if not last and candidates.get(pid):
            # Ambiguous - typically partners who never split, so we know the
            # pair's two surnames but not who is who. Show both candidates and
            # keep the person id, so two teammates never collapse into one
            # indistinguishable label.
            options = sorted(candidates[pid])
            last = options[0]
            display = f"{'/'.join(options)}? #{pid} ({schools.get(pid) or 'unknown'})"
        elif last:
            display = f"{last} ({schools.get(pid)})" if schools.get(pid) else last
            named += 1
        else:
            display = f"Debater {pid}"
        conn.execute(
            "UPDATE debaters SET last_name=?, school=?, display_name=? WHERE person_id=?",
            (last, schools.get(pid), display, pid),
        )
    conn.commit()
    log.info("named %d/%d debaters unambiguously", named, len(people))
    return named


def link_entries_from_rosters(conn: sqlite3.Connection) -> int:
    """Attach debaters to entries that speaker points could not reach.

    Entry-to-person links normally come from speaker-point rows, so a
    tournament that published results but no speaks loses every competitor -
    and with them every one of its debates. The school roster in the same dump
    lists exactly who was registered, with real names, so an entry labelled
    "Smith & Jones" can be matched against the roster for that tournament.

    A match is only accepted when the surname is unique within the tournament,
    since linking the wrong person is far worse than leaving an entry
    unlinked.
    """
    roster: dict[int, dict[str, list[int]]] = defaultdict(lambda: defaultdict(list))
    try:
        rows = conn.execute(
            "SELECT ts.tourn_id, ts.person_id, s.last FROM tournament_students ts"
            " JOIN students s USING (person_id) WHERE s.last IS NOT NULL")
    except sqlite3.OperationalError:
        return 0
    for r in rows:
        roster[r["tourn_id"]][r["last"].strip().lower()].append(r["person_id"])

    unlinked = conn.execute(
        "SELECT e.entry_id, e.tourn_id, e.name FROM entries e"
        " LEFT JOIN entry_debaters ed USING (entry_id)"
        " WHERE ed.person_id IS NULL AND e.name IS NOT NULL").fetchall()

    linked = 0
    for row in unlinked:
        pool = roster.get(row["tourn_id"])
        if not pool:
            continue
        for surname in _surnames(row["name"]):
            hits = pool.get(surname.strip().lower())
            if not hits or len(hits) != 1:
                continue          # absent, or ambiguous within this tournament
            pid = hits[0]
            conn.execute("INSERT OR IGNORE INTO debaters (person_id) VALUES (?)", (pid,))
            cur = conn.execute(
                "INSERT OR IGNORE INTO entry_debaters VALUES (?,?)",
                (row["entry_id"], pid))
            linked += cur.rowcount
    conn.commit()
    log.info("recovered %d entry-debater links from school rosters", linked)
    return linked


# --- duplicate Tabroom accounts ---------------------------------------------

def _as_date(s: str | None):
    from datetime import date
    try:
        return date(int(s[:4]), int(s[5:7]), int(s[8:10]))
    except (TypeError, ValueError, IndexError):
        return None


MAX_CAREER_YEARS = 7.0


def _career_span(a, b) -> float:
    """Years from the earlier debater's first round to the later one's last."""
    if not a or not b:
        return 0.0
    dates = [_as_date(x) for x in (a["first_seen"], a["last_seen"],
                                   b["first_seen"], b["last_seen"])]
    dates = [d for d in dates if d]
    if len(dates) < 2:
        return 0.0
    return (max(dates) - min(dates)).days / 365.25


def merge_duplicate_accounts(
    conn: sqlite3.Connection, max_gap_days: int = 120
) -> list[tuple[int, int]]:
    """Fuse two ids that are plainly the same person on a new Tabroom account.

    Debaters occasionally reappear under a fresh account mid-career, which
    splits one record into two and makes both look less established than they
    are. The signature is a shared school *and* surname, activity windows that
    do not overlap, and only a short gap between them - a genuinely different
    student turns up years later, not weeks.

    Two ids that ever debated *together* are never merged, since that proves
    they are two people. Only confidently-named debaters are considered: an
    ambiguous pair shares a fallback surname and would merge spuriously.
    """
    # Canonical schools matter here: "Cleveland" and "Cleveland HS (OR)" are one
    # programme, and without collapsing them two accounts of the same debater
    # look like they belong to different schools and are never considered.
    canon: dict[str, str] = {}
    try:
        from . import rankings
        index = rankings.school_lookup()
        for row in conn.execute("SELECT DISTINCT school FROM debaters WHERE school IS NOT NULL"):
            rec = rankings.canonicalise(row["school"], index)
            canon[row["school"]] = (rec["name"] if rec else row["school"]).lower()
    except Exception as exc:  # noqa: BLE001
        log.warning("school directory unavailable for merging: %s", exc)

    # A real first name makes this far safer than surname alone - two Lees at
    # one school are only the same person if they are both, say, Rachel Lee.
    fullname = {r["person_id"]: (f"{r['first']} {r['last']}").strip().lower()
                for r in conn.execute(
                    "SELECT person_id, first, last FROM students"
                    " WHERE last IS NOT NULL")}

    rows = list(conn.execute(
        "SELECT d.person_id, d.last_name, d.school, d.first_seen, d.last_seen,"
        " COUNT(ed.entry_id) AS n"
        " FROM debaters d JOIN entry_debaters ed USING (person_id)"
        " WHERE d.last_name IS NOT NULL AND d.school IS NOT NULL"
        " GROUP BY d.person_id"))
    ambiguous = {
        r["person_id"] for r in conn.execute(
            "SELECT person_id, display_name FROM debaters WHERE display_name LIKE '%?%'")
    }
    teammates = {
        (r["p1"], r["p2"]) for r in conn.execute(
            "SELECT a.person_id p1, b.person_id p2 FROM entry_debaters a"
            " JOIN entry_debaters b ON a.entry_id = b.entry_id"
            " AND a.person_id < b.person_id")
    }
    groups: dict[tuple, list] = defaultdict(list)
    for r in rows:
        if r["person_id"] in ambiguous:
            continue
        school = canon.get(r["school"], r["school"].strip().lower())
        who = fullname.get(r["person_id"]) or r["last_name"].strip().lower()
        groups[(school, who)].append(r)

    merges: list[tuple[int, int]] = []
    for grp in groups.values():
        if len(grp) < 2:
            continue
        grp = sorted(grp, key=lambda r: r["first_seen"] or "")
        for a, b in zip(grp, grp[1:]):
            last, first = _as_date(a["last_seen"]), _as_date(b["first_seen"])
            if not last or not first:
                continue
            if tuple(sorted((a["person_id"], b["person_id"]))) in teammates:
                continue
            if 0 < (first - last).days <= max_gap_days:
                merges.append((a["person_id"], b["person_id"]))   # keep the earlier id

    # Transfers: the same full name at two different schools is the same person
    # if the two ids never appear at a single tournament together. Someone who
    # moved schools cannot have competed as both on the same weekend.
    tourns_of: dict[int, set] = defaultdict(set)
    for r in conn.execute(
        "SELECT ed.person_id, e.tourn_id FROM entry_debaters ed"
        " JOIN entries e USING (entry_id)"):
        tourns_of[r["person_id"]].add(r["tourn_id"])
    # Only ids that actually debated: the student roster also lists competitors
    # who never appear in a parli result, and merging into one of those would
    # point entry_debaters at a person the debaters table has never heard of.
    # The school-and-surname rule above needs a school; this one does not - it
    # keys on the full name and on never having shared a tournament. Reusing the
    # same row set silently excluded every debater whose record carries no
    # school at all, which was 67 of the 81 groups left after a full pass.
    rows_named = list(conn.execute(
        "SELECT d.person_id, d.last_name, d.school, d.first_seen, d.last_seen,"
        " COUNT(ed.entry_id) AS n"
        " FROM debaters d JOIN entry_debaters ed USING (person_id)"
        " GROUP BY d.person_id"))
    known = {r["person_id"] for r in rows_named}
    meta = {r["person_id"]: r for r in rows_named}
    by_name: dict[str, list[int]] = defaultdict(list)
    for pid, who in fullname.items():
        if pid in ambiguous or pid not in known or " " not in who:
            continue          # need a real first name to risk this
        by_name[who].append(pid)
    # A debating career fits inside a school career. Every same-name group in the
    # data spans at most 6.6 years and 3.0 at the median, so a seven-year window
    # tells "one person on five accounts" from "two different people a decade
    # apart" far better than the old cap of four accounts did - that cap threw
    # out whole groups untested, and the groups it threw out were the worst
    # cases: debaters who re-register every season under a new ad-hoc chapter.
    # Austin Gordon was five separate profiles, 221 rounds in four fragments.
    # There is no cap on how many accounts one person may have had: capping it
    # only ever threw out the people who had the most, and the span plus the
    # never-shared-a-tournament test are what actually decide.
    for who, ids in by_name.items():
        if len(ids) < 2:
            continue
        ids = sorted(ids)
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                if tuple(sorted((a, b))) in teammates:
                    continue
                if tourns_of.get(a, set()) & tourns_of.get(b, set()):
                    continue  # both at one tournament: two different people
                if _career_span(meta.get(a), meta.get(b)) > MAX_CAREER_YEARS:
                    continue  # too far apart in time to be one school career
                # No sequential requirement: a debater routinely appears under
                # both their school and an "Independent" entry in the same
                # season, so the two records overlap in time while still being
                # one person. Never sharing a tournament is the real test.
                merges.append((a, b))

    # A debater can switch accounts twice, giving chains like A -> B -> C.

    # Resolve every chain to one surviving id before touching the database,
    # otherwise the second merge points at a row the first already deleted.
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    for keep, drop in merges:
        a, b = find(keep), find(drop)
        if a != b:
            lo, hi = (a, b) if a < b else (b, a)
            parent[hi] = lo          # the earliest id survives

    applied: list[tuple[int, int]] = []
    for drop in sorted({d for _, d in merges} | {k for k, _ in merges}):
        keep = find(drop)
        if keep == drop:
            continue
        conn.execute(
            "UPDATE OR IGNORE entry_debaters SET person_id=? WHERE person_id=?",
            (keep, drop))
        conn.execute("DELETE FROM entry_debaters WHERE person_id=?", (drop,))
        conn.execute("UPDATE speaker_points SET person_id=? WHERE person_id=?",
                     (keep, drop))
        conn.execute(
            "UPDATE debaters SET"
            " first_seen=MIN(COALESCE(first_seen,'9999'),"
            "   COALESCE((SELECT first_seen FROM debaters WHERE person_id=?),'9999')),"
            " last_seen=MAX(COALESCE(last_seen,''),"
            "   COALESCE((SELECT last_seen FROM debaters WHERE person_id=?),''))"
            " WHERE person_id=?", (drop, drop, keep))
        conn.execute("DELETE FROM debaters WHERE person_id=?", (drop,))
        applied.append((keep, drop))
    conn.commit()
    merges = applied
    log.info("merged %d duplicate Tabroom accounts", len(merges))
    return merges


def apply_roster_initials(conn: sqlite3.Connection) -> int:
    """Borrow first initials from the NPDL rankings workbooks.

    Tabroom entry labels carry surnames only, so two debaters called Lee at the
    same school are indistinguishable in a leaderboard. The league's own
    rankings sheets print an initial exactly where they needed to tell people
    apart ("J. Deutch", "R. C. Lee"), so those are worth importing for display.
    """
    from . import rankings
    try:
        index = rankings.surname_index()
    except Exception as exc:  # network or sheet-format failure is not fatal
        log.warning("roster initials unavailable: %s", exc)
        return 0
    updated = 0
    for row in conn.execute(
        "SELECT person_id, last_name, school, display_name FROM debaters"
        " WHERE last_name IS NOT NULL AND school IS NOT NULL"
    ).fetchall():
        forms = index.get((row["school"].lower(), row["last_name"].lower()))
        if not forms:
            continue
        initialled = sorted((f for f in forms if "." in f), key=len)
        if len(initialled) != 1:
            continue      # ambiguous or no initial recorded; leave the surname alone
        full = initialled[0]
        if full.lower() == row["last_name"].lower():
            continue
        display = f"{full} ({row['school']})" if row["school"] else full
        if "?" in (row["display_name"] or ""):
            continue      # never dress up a name we could not resolve
        conn.execute("UPDATE debaters SET display_name=? WHERE person_id=?",
                     (display, row["person_id"]))
        updated += 1
    conn.commit()
    log.info("applied roster initials to %d debaters", updated)
    return updated
