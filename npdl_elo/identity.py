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


def _solo_label(entry_name: str | None) -> str | None:
    """The full name on a one-competitor entry label, if it carries one.

    LD is debated one-on-one, so its entry label names a single person in full
    - "Cameron Sanders", not "Sanders & Liu". That is strictly more information
    than the surname the constraint solver was built to recover, and throwing it
    away would leave every LD debater displayed by surname alone. Parli
    mavericks and single-competitor entries in the team formats get the same
    treatment; where the label is only a surname this returns that surname and
    nothing changes.
    """
    if not entry_name:
        return None
    parts = [p.strip() for p in SPLIT_RE.split(entry_name) if p.strip()]
    if len(parts) != 1:
        return None
    label = SUFFIX_RE.sub("", parts[0]).strip()
    return label or None


def resolve_all(conn: sqlite3.Connection) -> int:
    """Fill debaters.last_name / school / display_name. Returns count named."""
    entries: dict[int, dict] = {}
    for row in conn.execute(
        "SELECT entry_id, code, name, school FROM entries"
    ):
        entries[row["entry_id"]] = {
            "surnames": _surnames(row["name"]),
            "solo": _solo_label(row["name"]),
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

    # Full names off one-competitor entries. Only entries with exactly one
    # linked person can speak for that person, and the commonest label wins so
    # that one mistyped entry cannot rename someone.
    solo_votes: dict[int, Counter] = defaultdict(Counter)
    for eid, pids in entry_people.items():
        solo = entries.get(eid, {}).get("solo")
        if solo and len(pids) == 1:
            solo_votes[pids[0]][solo] += 1
    full_names: dict[int, str] = {
        pid: votes.most_common(1)[0][0] for pid, votes in solo_votes.items()
    }

    # The roster's own school name, by chapter. This is the only source for a
    # debater whose entry code carries no school - codes like "Richard Colgrove"
    # or "124" parse to nothing, and 0 of parli's 5,437 schoolless debaters had
    # ANY entry that carried one. The name is present on 98.9% of roster rows.
    roster_school: dict[int, str] = {}
    roster_first: dict[int, str] = {}
    try:
        for r in conn.execute(
            "SELECT s.person_id AS pid, s.first AS first, c.name AS name"
            "  FROM students s LEFT JOIN chapters c USING (chapter)"
        ):
            if r["name"]:
                roster_school[r["pid"]] = r["name"]
            if r["first"]:
                roster_first[r["pid"]] = r["first"]
    except sqlite3.OperationalError:
        roster_school, roster_first = {}, {}

    # Schools: whichever school the person competed for most often.
    schools: dict[int, str | None] = {}
    for pid, eids in people.items():
        counts = Counter(
            entries[eid]["school"] for eid in eids if entries.get(eid, {}).get("school")
        )
        # Entry-derived school wins: it says who they competed FOR at each
        # tournament. The roster is the fallback, not the override.
        best = counts.most_common(1)[0][0] if counts else None
        # ...unless it is really the debater's own forename. `_school_from`
        # reads the trailing token of an entry code as team initials, and a
        # SHORT SURNAME qualifies: the code "Avani Rao" parses to school
        # "Avani". Tightening the parser to demand upper-case initials would
        # strip the school from 4,000-18,000 legitimate codes per format
        # ("Peninsula Le"), where the trailing token really is a surname and the
        # prefix really is the school - so the check belongs here, where the
        # debater's own name is known and the test can be exact.
        if best:
            # The forename can come from the roster or, for a one-competitor
            # entry, from the label itself - LD debaters often have no roster
            # row at all, and 718 of them were filed under their own forename.
            own = roster_first.get(pid)
            if not own:
                solo = full_names.get(pid) or ""
                own = solo.split()[0] if solo.split() else None
            if own and best.strip().lower() == str(own).strip().lower():
                best = None
        schools[pid] = best if best else roster_school.get(pid)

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
        if pid in full_names:
            # A one-competitor entry named them outright; no inference needed.
            full = full_names[pid]
            school = schools.get(pid)
            last = _surnames(full)[0] if _surnames(full) else full
            conn.execute(
                "UPDATE debaters SET last_name=?, school=?, display_name=?"
                " WHERE person_id=?",
                (last, school, f"{full} ({school})" if school else full, pid))
            named += 1
            continue
        last = resolved.get(pid)
        if not last and candidates.get(pid):
            # Ambiguous - typically partners who never split, so we know the
            # pair's two surnames but not who is who. Show both candidates and
            # keep the person id, so two teammates never collapse into one
            # indistinguishable label.
            #
            # This is as far as the data goes, and the tempting way out has been
            # tested and rejected. `entries.name` lists the partnership IN ORDER
            # and the entry code's initials agree with it - "South Western WYM"
            # against "Wolfgang & Yeagley & Maxwell" - so if entry_debaters kept
            # the same order, the k-th person could take the k-th surname and
            # ~30,800 profiles across the four formats would resolve.
            #
            # It does not, and the reason is structural rather than marginal.
            # Ingest harvests an entry's members from the speaker-point rows of
            # every ballot - there is no roster listing in the dump - and
            # accumulates them into a SET (ingest.entry_people). A set has no
            # order, so whatever order the source had is destroyed before it
            # reaches the database.
            #
            # Measured against entries whose names are already certain, rowid
            # order agrees with the listed order 57.2% of the time in parli,
            # 53.4% in PF, 55.2% in policy and 47.0% in LD. That is not a weak
            # signal worth strengthening - it is a coin flip, which is exactly
            # what set-iteration order should produce for a two-person entry.
            #
            # The dump was then checked directly, and it carries no per-entry
            # roster at all: a ballot has entry_code, entry_name and entry, and
            # its score rows have only {speaker, value, tag, id}. There is no
            # position field to capture, so a `slot` column has nothing to hold.
            #
            # The one ordering that does exist is the order of score rows within
            # a ballot, and it is genuinely stable - 20,411 PF entries have a
            # consistent first/second speaker across their rounds. It still does
            # not answer the question: matched against entries whose names are
            # certain, that order agrees with the order of names in entry_name
            # 46.4% of the time. Speaking position is simply not the order the
            # registration was typed in.
            #
            # Both available orderings have now been measured and both are coin
            # flips. With this source the ambiguity is permanent, and the
            # "Surname/Surname? #id" marker is the correct final answer rather
            # than a placeholder for future work.
            #
            # Nor can propagation help these: 3,965 of a 4,000-person PF sample
            # have exactly one partner ever, so there is no second entry whose
            # surname set could be intersected with the first.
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


def _states_of(conn: sqlite3.Connection) -> dict[int, set[str]]:
    """Which states each person has actually competed in."""
    out: dict[int, set[str]] = defaultdict(set)
    for r in conn.execute(
        "SELECT ed.person_id AS pid, t.state AS st FROM entry_debaters ed"
        " JOIN entries e USING (entry_id)"
        " JOIN tournaments t USING (tourn_id)"
        " WHERE t.state IS NOT NULL AND TRIM(t.state) != ''"
    ):
        out[r["pid"]].add(r["st"].strip().upper())
    return out


# An account change happens BETWEEN seasons, so the gap it leaves is an entire
# off-season - not the 120 days the rule originally allowed. Measured over
# same-name, same-school, non-overlapping pairs, the median gap is 322-687 days
# depending on format, and 120 days caught only 1-14% of them. 400 days covers
# "finished last season, came back this season on a new account" while staying
# under the two-year spacing that siblings sharing a name typically have.
DEFAULT_MAX_GAP_DAYS = 400


# A duplicate made for one tournament is small by definition. Allowing more than
# a few turns this from "registered twice" into "might be two people".
MAX_DUPLICATE_TOURNAMENTS = 3


def merge_duplicate_accounts(
    conn: sqlite3.Connection, max_gap_days: int = DEFAULT_MAX_GAP_DAYS,
    require_shared_state: bool = True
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
    #
    # The directory only knows NPDL schools, so for the other three formats the
    # fallback carries the weight - and a plain .lower() left "Menlo-Atherton"
    # and "MenloAtherton" looking like different schools. config.school_key also
    # drops punctuation and spacing, which is what actually makes the fallback
    # work outside parliamentary.
    canon: dict[str, str] = {}
    try:
        from . import config, rankings
        index = rankings.school_lookup()
        for row in conn.execute("SELECT DISTINCT school FROM debaters WHERE school IS NOT NULL"):
            rec = rankings.canonicalise(row["school"], index)
            canon[row["school"]] = config.school_key(
                rec["name"] if rec else row["school"])
    except Exception as exc:  # noqa: BLE001
        log.warning("school directory unavailable for merging: %s", exc)
        from . import config
        for row in conn.execute("SELECT DISTINCT school FROM debaters"
                                " WHERE school IS NOT NULL"):
            canon[row["school"]] = config.school_key(row["school"])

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
    # "Same name, never met" is only strong evidence inside one competitive
    # region. It was: this project began as a single parli league where any two
    # debaters plausibly could have met, so never meeting meant something.
    # Across all of Tabroom it means almost nothing - two different students
    # called Michael Chen in California and New York have never shared a
    # tournament either, and never will. Requiring a shared state restores the
    # premise the rule depends on.
    #
    # It does cost the genuine cross-country transfer, who now stays split. That
    # is the right way to be wrong: a false merge fuses two real careers and
    # corrupts both ratings permanently, while a missed merge just leaves two
    # thin records that are each individually correct. The same asymmetry is why
    # debaters who shared a tournament are never merged.
    states = _states_of(conn) if require_shared_state else {}
    blocked_by_state = 0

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
                if require_shared_state:
                    sa, sb = states.get(a, set()), states.get(b, set())
                    if sa and sb and not (sa & sb):
                        blocked_by_state += 1
                        continue  # different regions: far likelier two people
                # No sequential requirement: a debater routinely appears under
                # both their school and an "Independent" entry in the same
                # season, so the two records overlap in time while still being
                # one person. Never sharing a tournament is the real test.
                merges.append((a, b))

    # Third: the duplicate account created for a single big tournament. A
    # registrar signing a school up for Harvard or the Glenbrooks makes a fresh
    # Tabroom account for a student who already has one, so a long career gains
    # a one- or two-tournament twin. These cluster exactly where that story
    # predicts - Harvard 2016 and 2017, the Glenbrooks, the Barkley Forum, NSDA
    # Nationals - and not at camps, which was the first guess and was wrong.
    #
    # The evidence is stronger than "same name, same school". The pair never
    # shares a tournament, so the long-career id is ABSENT from the tournament
    # where its twin appears: a debater with eleven Harvard-less seasons and a
    # same-name, same-school id at Harvard is one person registered twice.
    #
    # Guards are deliberately tight, because a false merge fuses two real careers
    # permanently while a missed one leaves two individually-correct records:
    # exactly two accounts in the group, both names certain, never teammates,
    # never at one tournament, the small side at most a few tournaments, and its
    # span nested inside the long one.
    #
    # Identity comes from the RESOLVED display name here, not from `fullname`.
    # fullname is built from the students roster, and the accounts this branch
    # exists to catch are precisely the ones with no roster row - a registrar
    # made them for one weekend. Keying on the roster made the branch blind to
    # its own subject: Michael Tao, Kathy Liu and Nithin Chalapathi of West all
    # kept a seven-round twin. resolve_all has already run by this point, so
    # display_name carries the same "first last" the roster would have.
    nested_pairs = 0
    resolved_name: dict[int, str] = {}
    for pid, disp in conn.execute(
            "SELECT person_id, display_name FROM debaters"
            " WHERE display_name IS NOT NULL"):
        bare = re.sub(r"\s*\([^()]*\)\s*$", "", disp).strip().lower()
        if " " in bare:                       # a real first name, as above
            resolved_name[pid] = bare

    # The school likewise cannot come from debaters.school. Most of that column
    # is filled in later, by publish - at this point in the BUILD the one-weekend
    # account usually has none, so requiring it silently dropped every pair this
    # branch was written for. entries.school is set during ingest, so take the
    # school the person actually competed under.
    entry_school: dict[int, str] = {}
    for pid, school in conn.execute(
            "SELECT ed.person_id, e.school FROM entry_debaters ed"
            " JOIN entries e USING (entry_id)"
            " WHERE e.school IS NOT NULL AND TRIM(e.school) <> ''"):
        entry_school.setdefault(pid, school)

    by_school_name: dict[tuple, list[int]] = defaultdict(list)
    for pid, who in resolved_name.items():
        if pid in ambiguous or pid not in known:
            continue
        row = meta.get(pid)
        school = (row["school"] if row else None) or entry_school.get(pid)
        if not school:
            continue
        by_school_name[(canon.get(school, config.school_key(school)), who)].append(pid)

    for ids in by_school_name.values():
        if len(ids) < 2:
            continue
        # One long career plus however many one-weekend twins - NOT necessarily
        # exactly two. Requiring a pair made the branch miss its own cases: a
        # third Michael Tao account put the West group at three, the pair was
        # skipped, and the third id was then merged away by the transfer rule
        # anyway, leaving the twin behind. Take the largest account as the career
        # and test every other member against it individually.
        ids = sorted(ids, key=lambda p: len(tourns_of.get(p, set())), reverse=True)
        big = ids[0]
        tbig = tourns_of.get(big, set())
        if not tbig:
            continue
        rb = meta.get(big)
        if not (rb and rb["first_seen"] and rb["last_seen"]):
            continue
        for small in ids[1:]:
            tsmall = tourns_of.get(small, set())
            if not tsmall or len(tsmall) > MAX_DUPLICATE_TOURNAMENTS:
                continue
            if len(tbig) <= len(tsmall):
                continue
            if tbig & tsmall:                    # both at one tournament: two people
                continue
            if tuple(sorted((big, small))) in teammates:
                continue
            rs = meta.get(small)
            if not (rs and rs["first_seen"] and rs["last_seen"]):
                continue
            if not (rb["first_seen"] <= rs["first_seen"]
                    and rs["last_seen"] <= rb["last_seen"]):
                continue                          # the twin sits inside the career
            merges.append((big, small))
            nested_pairs += 1
    if nested_pairs:
        log.info("  single-tournament duplicate accounts: %d", nested_pairs)

    # A debater can switch accounts twice, giving chains like A -> B -> C.

    # Resolve every chain to one surviving id before touching the database,
    # otherwise the second merge points at a row the first already deleted.
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.get(x, x) != x:
            parent[x] = parent.get(parent[x], parent[x])
            x = parent[x]
        return x

    # Span is checked on the RESOLVED GROUP, not just on each pair. Every hop in
    # a chain can be inside the gap limit while the chain as a whole is not:
    # A->B->C->D with four short gaps produced twelve-year "careers" in LD -
    # Chris Wang 2014-2025, Grace Kim 2013-2025 - which no high-school debater
    # has. Those fused profiles then accumulated rating across every season
    # boundary in between and reached a peak of 4481 against a 2292 field max.
    #
    # A merge is only accepted if the union it creates still fits inside one
    # school career. Rejecting the hop that breaks the span is what stops a
    # chain running away; the earlier hops stand on their own evidence.
    spans: dict[int, tuple[str, str]] = {}
    for pid, row in meta.items():
        f, l = row["first_seen"], row["last_seen"]
        if f and l:
            spans[pid] = (f, l)
    group_span: dict[int, tuple[str, str]] = {}

    def span_of(root: int) -> tuple[str, str] | None:
        return group_span.get(root, spans.get(root))

    rejected_span = 0
    for keep, drop in merges:
        a, b = find(keep), find(drop)
        if a == b:
            continue
        sa, sb = span_of(a), span_of(b)
        if sa and sb:
            lo_seen = min(sa[0], sb[0])
            hi_seen = max(sa[1], sb[1])
            d0, d1 = _as_date(lo_seen), _as_date(hi_seen)
            if d0 and d1 and (d1 - d0).days / 365.25 > MAX_CAREER_YEARS:
                rejected_span += 1
                continue
            merged_span = (lo_seen, hi_seen)
        else:
            merged_span = sa or sb
        lo, hi = (a, b) if a < b else (b, a)
        parent[hi] = lo              # the earliest id survives
        if merged_span:
            group_span[lo] = merged_span

    if rejected_span:
        log.info("  merges refused for exceeding a %.0f-year career span: %d",
                 MAX_CAREER_YEARS, rejected_span)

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
    if require_shared_state:
        # The measurement that says whether the guard was worth having. At one
        # league's scale this is ~0; the bigger it gets, the more same-name
        # strangers the unguarded rule would have fused into one career.
        log.info("  transfer merges blocked by the shared-state guard: %d",
                 blocked_by_state)
    return merges


MAX_CAREER_GAP_SEASONS = 4


def split_discontinuous_careers(conn: sqlite3.Connection,
                                max_gap: int = MAX_CAREER_GAP_SEASONS) -> int:
    """Split one id that holds two careers separated by an impossible gap.

    A Tabroom `speaker` id is supposed to be one person, and mostly is. But ids
    get reused and reassigned, and the result is a profile like this one, which
    ranked first in LD all-time:

        2013-2017  code 'Marlborough GK'  Glenbrooks, Stanford, Greenhill, NDCA
        2025       code 'W Grace Kim'     UDCA Elementary Middle School

    A national-circuit LD debater at a Los Angeles high school, and then one
    entry nine years later at an elementary/middle school tournament. Nobody
    debates high school for nine years, and the two records are not the same
    person.

    This is a different signature from the same-name merge problem: nothing was
    merged here, the id arrived from Tabroom already carrying both. So it is
    fixed by SPLITTING rather than by refusing to join. Each run of seasons
    separated by more than `max_gap` becomes its own person, and only the
    earliest run keeps the original id, so nothing that already referred to the
    first career changes meaning.

    Returns the number of new people created.
    """
    seasons: dict[int, dict[int, list[int]]] = defaultdict(lambda: defaultdict(list))
    for r in conn.execute(
        "SELECT ed.person_id AS pid, t.season AS season, ed.entry_id AS eid"
        "  FROM entry_debaters ed JOIN entries e USING (entry_id)"
        "  JOIN tournaments t USING (tourn_id)"
        " WHERE t.season IS NOT NULL"
    ):
        seasons[r["pid"]][r["season"]].append(r["eid"])

    next_id = (conn.execute("SELECT MAX(person_id) FROM debaters").fetchone()[0] or 0)
    created = 0
    for pid, by_season in seasons.items():
        yrs = sorted(by_season)
        if len(yrs) < 2:
            continue
        runs, current = [], [yrs[0]]
        for a, b in zip(yrs, yrs[1:]):
            if b - a > max_gap:
                runs.append(current)
                current = [b]
            else:
                current.append(b)
        runs.append(current)
        if len(runs) < 2:
            continue
        base = conn.execute(
            "SELECT display_name, last_name, school FROM debaters WHERE person_id=?",
            (pid,)).fetchone()
        for run in runs[1:]:                      # the earliest run keeps the id
            next_id += 1
            created += 1
            first = min(by_season[y][0] for y in run)   # noqa: F841 - clarity
            conn.execute(
                "INSERT OR REPLACE INTO debaters (person_id, display_name,"
                " last_name, school) VALUES (?,?,?,?)",
                (next_id, base["display_name"] if base else None,
                 base["last_name"] if base else None,
                 base["school"] if base else None))
            eids = [e for y in run for e in by_season[y]]
            for eid in eids:
                conn.execute(
                    "UPDATE OR IGNORE entry_debaters SET person_id=?"
                    " WHERE entry_id=? AND person_id=?", (next_id, eid, pid))
                conn.execute(
                    "UPDATE speaker_points SET person_id=? WHERE person_id=?"
                    " AND ballot_id IN (SELECT ballot_id FROM ballots"
                    " WHERE entry_id=?)", (next_id, pid, eid))
        log.debug("split person %s into %d careers", pid, len(runs))
    conn.commit()
    if created:
        log.info("split %d discontinuous careers (gap > %d seasons)",
                 created, max_gap)
    return created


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
