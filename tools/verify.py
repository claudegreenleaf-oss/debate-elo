"""Data-integrity checks, run against the built database and the raw dumps.

Every check answers one question with a number, and prints the offending rows
when the number is not zero. The point is to be able to say "no rounds are
missing" and have it mean something, rather than to have it not crash.

    PYTHONPATH=. python3 tools/verify.py
"""
from __future__ import annotations

import collections
import gzip
import json
import pathlib
import re
import sqlite3
import sys

DB = pathlib.Path("data/npdl.sqlite")
CACHE = pathlib.Path("data/cache")

FAILS: list[str] = []


def check(name: str, bad: int, detail: str = "", note: str = "") -> None:
    ok = bad == 0
    mark = "ok  " if ok else "FAIL"
    print(f"  [{mark}] {name:52} {bad:>7}")
    if note:
        print(f"         {note}")
    if not ok:
        FAILS.append(name)
        if detail:
            for line in detail.splitlines()[:8]:
                print(f"         {line}")


def rows(conn, sql, *a):
    return conn.execute(sql, a).fetchall()


def one(conn, sql, *a):
    return conn.execute(sql, a).fetchone()[0]


# --------------------------------------------------------------- completeness
def completeness(conn) -> None:
    """Every parli ballot in the raw dump should have become a match.

    A dump records one ballot per judge per team, so a three-judge panel is six
    ballots for one debate. Comparing sections rather than ballots is what makes
    the two sides comparable.
    """
    print("\nCOMPLETENESS — is every round in the database?")
    scoped = {r[0] for r in rows(conn, "SELECT tourn_id FROM tournaments")}
    kept_events = collections.defaultdict(set)
    for r in rows(conn, "SELECT tourn_id, event_id FROM events"):
        kept_events[r[0]].add(r[1])

    missing_rounds = 0
    worst: list[str] = []
    checked = 0
    for tid in sorted(scoped):
        f = CACHE / f"tourn_{tid}.json.gz"
        if not f.exists():
            continue
        try:
            dump = json.loads(gzip.open(f).read())
        except Exception:
            continue
        checked += 1
        want = 0
        for cat in dump.get("categories") or []:
            for ev in cat.get("events") or []:
                if ev.get("id") is None or int(ev["id"]) not in kept_events.get(tid, ()):
                    continue
                for rd in ev.get("rounds") or []:
                    for sec in rd.get("sections") or []:
                        bs = sec.get("ballots") or []
                        # Only sections that actually produced a result. A bye
                        # has one entry and no opponent; an unjudged room has
                        # ballots but no win/loss on any of them. Counting those
                        # as missing rounds put the shortfall at 3,576 when the
                        # real figure is 54.
                        if len(bs) < 2:
                            continue
                        if len({b.get("entry") for b in bs}) < 2:
                            continue
                        if not any(any(sc.get("tag") == "winloss"
                                       for sc in (b.get("scores") or [])) for b in bs):
                            continue
                        want += 1
        have = one(conn, "SELECT COUNT(*) FROM matches WHERE tourn_id = ?", tid)
        if have < want:
            missing_rounds += want - have
            worst.append((want - have, tid, want, have))
    worst.sort(reverse=True)
    detail = "\n".join(
        f"tourn {t}: dump has {w} sections, db has {h} matches (short {d})"
        for d, t, w, h in worst[:8])
    check("decided rounds in the dump but not the database", missing_rounds, detail,
          note=f"compared {checked} tournaments section-by-section")
    check("tournaments in the database with no cached dump",
          sum(1 for t in scoped if not (CACHE / f"tourn_{t}.json.gz").exists()))


# ------------------------------------------------------------- double counting
def double_counting(conn) -> None:
    print("\nDOUBLE COUNTING — is anything in there twice?")

    dupe_matches = rows(conn, """
        SELECT tourn_id, event_id, round_id, section_id, gov_entry, opp_entry, COUNT(*) n
        FROM matches GROUP BY tourn_id, event_id, round_id, section_id, gov_entry, opp_entry
        HAVING n > 1 ORDER BY n DESC""")
    check("identical matches recorded more than once", len(dupe_matches),
          "\n".join(f"tourn {r[0]} round {r[2]} section {r[3]}: {r[6]} copies" for r in dupe_matches))

    # The same two entries meeting twice in one round of one event is not
    # possible; across rounds it is normal (prelim then elim).
    same_pair = rows(conn, """
        SELECT tourn_id, round_id, gov_entry, opp_entry, COUNT(*) n
        FROM matches GROUP BY tourn_id, round_id, gov_entry, opp_entry
        HAVING n > 1""")
    check("one pairing appearing twice in the same round", len(same_pair),
          "\n".join(f"tourn {r[0]} round {r[1]}: entries {r[2]} v {r[3]} x{r[4]}" for r in same_pair))

    check("matches with the same entry on both sides",
          one(conn, "SELECT COUNT(*) FROM matches WHERE gov_entry = opp_entry"))

    # One person on both sides of one debate would double-count them and hand
    # them a guaranteed win.
    both_sides = rows(conn, """
        SELECT m.match_id, a.person_id FROM matches m
        JOIN entry_debaters a ON a.entry_id = m.gov_entry
        JOIN entry_debaters b ON b.entry_id = m.opp_entry AND b.person_id = a.person_id""")
    check("one debater on both sides of the same debate", len(both_sides),
          "\n".join(f"match {r[0]} person {r[1]}" for r in both_sides))

    check("entries with more than two debaters",
          one(conn, """SELECT COUNT(*) FROM (SELECT entry_id, COUNT(*) n FROM entry_debaters
                       GROUP BY entry_id HAVING n > 2)"""),
          note="parli is two-person; three would inflate everyone's round count")

    check("ballot counts that disagree with the score",
          one(conn, """SELECT COUNT(*) FROM matches WHERE n_ballots > 0
                       AND ABS(gov_score - (gov_ballots * 1.0 / n_ballots)) > 0.001"""))
    check("matches with no ballots", one(conn, "SELECT COUNT(*) FROM matches WHERE n_ballots <= 0"))
    check("scores outside 0..1",
          one(conn, "SELECT COUNT(*) FROM matches WHERE gov_score < 0 OR gov_score > 1"))


# ---------------------------------------------------------- duplicate people
def duplicate_people(conn) -> None:
    print("\nDUPLICATE DEBATERS — is one person in there as several?")
    fullname = {r[0]: f"{r[1]} {r[2]}".strip().lower() for r in
                rows(conn, "SELECT person_id, first, last FROM students WHERE last IS NOT NULL")}
    active = {r[0] for r in rows(conn, "SELECT DISTINCT person_id FROM entry_debaters")}
    tourns = collections.defaultdict(set)
    for r in rows(conn, "SELECT ed.person_id, e.tourn_id FROM entry_debaters ed"
                        " JOIN entries e USING (entry_id)"):
        tourns[r[0]].add(r[1])

    by_name = collections.defaultdict(list)
    for pid, who in fullname.items():
        if pid in active and " " in who:
            by_name[who].append(pid)
    groups = {w: v for w, v in by_name.items() if len(v) > 1}
    mergeable = {w: v for w, v in groups.items()
                 if all(not (tourns[a] & tourns[b])
                        for i, a in enumerate(v) for b in v[i + 1:])}
    check("same-name debaters that never met, so plausibly one person",
          len(mergeable),
          "\n".join(f"{w}: ids {v}" for w, v in list(mergeable.items())[:8]),
          note=f"{len(groups) - len(mergeable)} more share a name but shared a tournament,"
               " which proves they are different people")

    check("debaters with no rounds at all",
          one(conn, """SELECT COUNT(*) FROM debaters d WHERE NOT EXISTS
                       (SELECT 1 FROM entry_debaters ed WHERE ed.person_id = d.person_id)"""))
    check("entry_debaters rows pointing at a missing debater",
          one(conn, """SELECT COUNT(*) FROM entry_debaters ed WHERE NOT EXISTS
                       (SELECT 1 FROM debaters d WHERE d.person_id = ed.person_id)"""))


# ----------------------------------------------------- duplicate partnerships
def duplicate_partnerships(conn) -> None:
    print("\nDUPLICATE PARTNERSHIPS")
    check("partnerships stored in both directions",
          one(conn, """SELECT COUNT(*) FROM partnerships p
                       JOIN partnerships q ON q.person_a = p.person_b AND q.person_b = p.person_a"""))
    check("partnerships of a person with themselves",
          one(conn, "SELECT COUNT(*) FROM partnerships WHERE person_a = person_b"))
    check("partnerships whose members are not stored in id order",
          one(conn, "SELECT COUNT(*) FROM partnerships WHERE person_a > person_b"),
          note="a fixed order is what stops the same pair being counted twice")
    check("partnerships referring to a debater that no longer exists",
          one(conn, """SELECT COUNT(*) FROM partnerships p WHERE
                       NOT EXISTS (SELECT 1 FROM debaters d WHERE d.person_id = p.person_a)
                    OR NOT EXISTS (SELECT 1 FROM debaters d WHERE d.person_id = p.person_b)"""))

    # Rounds together, counted straight from entries, must match the stored total.
    # Rateable matches only, which is what the stored count means: a debate the
    # other side has no named debaters for cannot be rated and is not counted.
    # Comparing against every match instead made 406 pairs look wrong; 12 are.
    real = collections.Counter()
    for r in rows(conn, """
            SELECT a.person_id p, b.person_id q, COUNT(*) n FROM matches m
            JOIN entry_debaters a ON a.entry_id IN (m.gov_entry, m.opp_entry)
            JOIN entry_debaters b ON b.entry_id = a.entry_id AND b.person_id > a.person_id
            WHERE EXISTS (SELECT 1 FROM entry_debaters x WHERE x.entry_id =
                    CASE WHEN m.gov_entry = a.entry_id THEN m.opp_entry ELSE m.gov_entry END)
            GROUP BY p, q"""):
        real[(r[0], r[1])] = r[2]
    stored = {(r[0], r[1]): r[2] for r in
              rows(conn, "SELECT person_a, person_b, rounds FROM partnerships")}
    off = [(k, stored[k], real.get(k, 0)) for k in stored if stored[k] != real.get(k, 0)]
    check("partnership round counts that disagree with the matches", len(off),
          "\n".join(f"pair {k}: stored {s}, actually {a}" for k, s, a in off[:8]))


# ------------------------------------------------------------- rating sanity
def rating_sanity(conn) -> None:
    print("\nRATING INPUTS")
    check("matches missing a sort key (order decides the ratings)",
          one(conn, "SELECT COUNT(*) FROM matches WHERE sort_key IS NULL OR sort_key = ''"))
    check("matches whose entries belong to another tournament",
          one(conn, """SELECT COUNT(*) FROM matches m JOIN entries e ON e.entry_id = m.gov_entry
                       WHERE e.tourn_id <> m.tourn_id"""))
    check("matches with no debaters on one side",
          one(conn, """SELECT COUNT(*) FROM matches m WHERE
                       NOT EXISTS (SELECT 1 FROM entry_debaters WHERE entry_id = m.gov_entry)
                    OR NOT EXISTS (SELECT 1 FROM entry_debaters WHERE entry_id = m.opp_entry)"""),
          note="these cannot be rated and are excluded, so this is a coverage figure")

    rateable = one(conn, """SELECT COUNT(*) FROM matches m WHERE
        EXISTS (SELECT 1 FROM entry_debaters WHERE entry_id = m.gov_entry)
        AND EXISTS (SELECT 1 FROM entry_debaters WHERE entry_id = m.opp_entry)""")
    total = one(conn, "SELECT COUNT(*) FROM matches")
    print(f"         {rateable:,} of {total:,} matches are rateable "
          f"({100 * rateable / total:.1f}%)")


def main() -> int:
    conn = sqlite3.connect(DB)
    print(f"verifying {DB}")
    completeness(conn)
    double_counting(conn)
    duplicate_people(conn)
    duplicate_partnerships(conn)
    rating_sanity(conn)
    print()
    if FAILS:
        print(f"{len(FAILS)} check(s) failed:")
        for f in FAILS:
            print(f"  - {f}")
        return 1
    print("all checks clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
