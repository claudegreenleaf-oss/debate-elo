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


# --- duplicate Tabroom accounts ---------------------------------------------

def _as_date(s: str | None):
    from datetime import date
    try:
        return date(int(s[:4]), int(s[5:7]), int(s[8:10]))
    except (TypeError, ValueError, IndexError):
        return None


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
        groups[(r["school"].strip().lower(), r["last_name"].strip().lower())].append(r)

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
