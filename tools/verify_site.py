"""Check every number the site prints against an independent re-derivation.

Two passes, because two different things go wrong.

**Screens** (``--screens``) walks the thirteen sections once, scrapes the figures
each one prints, and compares them with SQL written against the raw tables. This
is where a wrong aggregate lives.

**Entities** (``--entities N``) samples N debaters, schools, tournaments, judges
and partnerships, opens each one's drilldown panel, and checks the panel against
that row's own SQL. This is where a wrong JOIN lives - an aggregate can be right
in total and wrong for every individual - and it is embarrassingly parallel, so
it shards.

    python3 tools/verify_site.py --screens
    python3 tools/verify_site.py --entities 400
    python3 tools/verify_site.py --entities 4000 --shard 7/64      # one worker
    tools/verify_site_fanout.sh 4000 64                            # all of them

The oracle is deliberately NOT imported from ``npdl_elo``. A check that calls the
code it is checking cannot fail. Every query here is written from the schema and
from what the column name claims to mean; where the only honest source is the
published table - a rating only the Elo engine can produce - the check is on a
PROPERTY instead: a bound, an ordering, an internal identity.

Console errors are captured per screen. The boot-time SVG placeholder noise is
filtered (see ``site/README.md`` § "The one trap"); anything else is reported.
"""
from __future__ import annotations

import argparse
import json
import pathlib
import random
import re
import sqlite3
import sys
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

DB = ROOT / "data" / "npdl.sqlite"
URL = "http://localhost:8731/index.html"

# On a headless Linux box there is no GPU, so Chromium falls back to SwiftShader
# and rasterises this design's glass - large backdrop-filter blurs on every
# surface - in software. That path wedges the renderer: the page loads, fires its
# console noise, and then never answers another CDP message, so page.evaluate()
# hangs forever and does not even honour its own timeout. Turning the software
# GPU off entirely boots the same page in 2.6s. Harmless on a Mac, where the
# checks are on text rather than on pixels either way.
LAUNCH_ARGS = ["--disable-gpu", "--disable-software-rasterizer",
               "--disable-accelerated-2d-canvas"]

PAL = '[aria-label^="open the command palette"]'
DLG = '[role="dialog"][aria-label="Command palette"]'
PANEL = '[role="dialog"]:not([aria-label="Command palette"])'
ROW = 'tbody tr[tabindex="0"]'

# A palette row's kind and its name, read off the two elements that hold them
# rather than off the row's flattened text. The row is a three-column grid - a
# kind chip, the name over its subtitle, then the stat line - so the kind is the
# row's first direct <span> and the name is its first <b>, the label slot, which
# the template puts ahead of the stat block's own <b>s. One evaluate for the
# whole list is also cheaper than the inner_text() round trip per row it
# replaces.
OPTION_IDENT = ("els => els.map(e => ["
                "  (e.querySelector(':scope > span') || {}).textContent || '',"
                "  (e.querySelector('b') || {}).textContent || ''])")

PILL = {"debaters", "h2h", "teams", "schools", "tournaments"}

# Structural, expected, and not ours: boot() re-fetches index.html and swaps the
# template, so for one frame the raw "{{ x }}" placeholders sit in SVG
# attributes the browser tries to parse.
BOOT_NOISE = ("{{", "Expected number", "Expected length",
              "Expected moveto path command", "cannot be parsed")


def real_errors(errors):
    return [e for e in errors if not any(n in e for n in BOOT_NOISE)]


# What each kind's drilldown prints that no other kind's does. Used to prove a
# panel is the thing that was asked for; see the "kind" check.
#
# Chosen to be unique, which several obvious choices are not: "ELO" is a
# substring of "FIELD ELO" and "PAIR ELO", and a TOURNAMENT panel prints
# "N debaters · N debates" in its header, so finding "N debaters" is no evidence
# at all that the panel is a school's.
MARKER = {
    "debater": r"#[\d,]+\s+of\s+[\d,]+",
    "school": r"\bTOP FIVE MEAN\b",
    "team": r"\bPAIR ELO\b",
    "tournament": r"\bFIELD ELO\b|\bFIELD TOP\b",
    "judge": r"\bGOVERNMENT RATE\b|\bDISSENT\b",
}


def expected_aria(label, spec):
    """The name the panel should be titled with, given what we searched for.

    debater_ratings.name carries the school as a decoration - "Alan Fishman
    (Univ of Pacific)" - and the page prints the bare name with the school
    beside it, so the decoration is stripped before comparing. Nothing else is:
    a genuinely different name is the whole point of the check.
    """
    if spec.get("strip_decoration"):
        return _strip_trailing_paren(str(label))
    return str(label).strip()


def _strip_trailing_paren(s):
    """Drop one balanced parenthetical from the end of a name.

    It has to be balanced, not "(" then anything-but-a-paren then ")": several
    schools are themselves parenthesised - "Miles Mason (Shuang Wen School
    (PS 184m))", "Josh Pontefract (Cleveland HS (OR))" - and a non-nesting
    pattern eats only the inner pair, leaving "Miles Mason (Shuang Wen School",
    which the palette cannot find. Nine debaters were unopenable for this alone.
    """
    s = s.rstrip()
    if not s.endswith(")"):
        return s
    depth = 0
    for i in range(len(s) - 1, -1, -1):
        if s[i] == ")":
            depth += 1
        elif s[i] == "(":
            depth -= 1
            if depth == 0:
                return s[:i].rstrip()
    return s          # unbalanced: leave it alone rather than guess


def fold_label(s):
    """Compare names the way a reader would: case, spacing and the several
    apostrophes Tabroom uses are not differences."""
    s = s.replace("’", "'").replace("´", "'").replace("`", "'")
    return re.sub(r"\s+", " ", s).strip().casefold()


def option_is(option_kind, option_name, kind, label):
    """Is this palette row that kind, named exactly that?

    Both halves are compared whole, against the elements that hold them. The
    rule this replaces read the row's FLATTENED text - "SCHOOL Cypress 6 titled
    CA4 · best …" - and accepted the name as soon as the next character was not
    alphanumeric, on the theory that the stat line runs straight on. A longer
    NAME satisfies that too, because it also continues with a space: searching
    "Sonora" opened "Sonora High Schoo, La Habra", "Chaminade" opened
    "Chaminade CP", "Modern" opened "Modern Rhetoric", "Halsey" opened "Halsey
    Bulldogs Natan". 80 checks - 42 school, 30 tournament, 8 debater - walked to
    the wrong entity that way. The panel's aria-label caught every one, so
    nothing wrong was ever reported, but those entities went unverified. A
    boundary that has to be guessed at is no boundary; the name's own element
    has ends.
    """
    return (fold_label(option_kind) == fold_label(kind)
            and fold_label(option_name) == fold_label(label))


def guess_kind(text):
    for kind, pat in MARKER.items():
        if re.search(pat, text, re.I):
            return kind
    return "unrecognised"


def first_cell(row_text):
    """A table row's first cell. inner_text() separates cells with tabs or
    newlines, so the split has to happen before any whitespace is collapsed."""
    head = re.split(r"[\t\n]", row_text or "", 1)[0]
    return re.sub(r"\s+", " ", head).strip()


def num(text):
    """The first number in a scraped string, commas and signs and all."""
    if text is None:
        return None
    m = re.search(r"[−–—+]?\d[\d,]*(?:\.\d+)?", str(text).replace("−", "-"))
    if not m:
        return None
    return float(m.group(0).replace(",", "").replace("−", "-")
                 .replace("–", "-").replace("—", "-").replace("+", ""))


def close(a, b):
    """Same number, allowing only for the page's rounding.

    This used to be a 2% relative tolerance, which is far too loose for the
    things being compared: every figure here is either a count or an already
    rounded rating, so 2% is not slack, it is a blind spot. It let a judge whose
    page said 610 ballots against an oracle's 612 be scored as agreeing - and
    that 2-ballot gap was the whole symptom of a real keying bug. Half a unit is
    the honest allowance: it forgives which way a display rounded and nothing
    else.
    """
    if a is None or b is None:
        return a is None and b is None
    return abs(a - b) <= 0.5


# Known console errors. Reported in their own bucket rather than against every
# entity that trips them: a known error repeated 4,000 times buries the new one
# that matters. See docs/site-audit-findings.md § D - two elements claim the
# view-transition name "nav-surface". Remove the entry when the page fixes it;
# the count in the summary is what says whether it is still happening.
KNOWN_CONSOLE = ("duplicate view-transition-name",)


def classify_errors(errors):
    """(new, known) - console errors we have never seen, and ones we have."""
    new, known = [], []
    for e in errors:
        (known if any(k in e for k in KNOWN_CONSOLE) else new).append(e)
    return new, known


# --------------------------------------------------------------- entity checks
#
# One dict per drilldown kind: how to pick a sample, how to open it, and what to
# assert about the panel it opens. `probe` is a regex over the panel's flattened
# text; `sql` is that row's own re-derivation.
#
# **Every sample is restricted to labels that identify exactly one entity.** The
# harness opens an entity the way a user does - by typing its name - and a name
# is not a key: "Skyhawk Smackdown" names thirteen different tournaments, and the
# palette opens whichever one it ranks first. Checking the 2025 edition's panel
# against the 2018 edition's SQL reported four failures that were entirely the
# harness's own. Ambiguous labels are excluded from the pool and COUNTED, not
# silently dropped - `excluded` is reported in every shard.

# The name without its school decoration, in SQL, so the sample can be made
# unique on the string the page actually shows.
_BARE = ("TRIM(SUBSTR(name, 1, CASE WHEN INSTR(name, ' (') > 0"
         " THEN INSTR(name, ' (') - 1 ELSE LENGTH(name) END))")

ENTITY = {
    "debater": {
        "marker": MARKER["debater"],
        "palette_kind": "Debater",
        "strip_decoration": True,
        # Unique on the BARE name, not on the stored one. debater_ratings.name
        # carries the school - "Shawn Schulz (Leland)" - so two people with the
        # same name are two distinct strings here and passed a uniqueness test
        # while being one indistinguishable query to the page, which prints and
        # searches the bare name. 1,290 debaters are in that position; ten of
        # them landed in one sample and failed every numeric check at once,
        # which reads exactly like a broken rating and was the wrong person.
        "sample": "SELECT person_id, name FROM debater_ratings"
                  " WHERE COALESCE(open_div,1)=1 AND rounds >= 4",
        # Uniqueness is decided in Python against this, the whole population the
        # page indexes - NOT against the sample. Filtering collisions out in SQL
        # first is what let "zhang" through: eight debaters are called some case
        # of Zhang, SQL's BINARY grouping kept the lower-case one as "unique",
        # and by the time the fold ran the seven rows that would have exposed it
        # had already been dropped. A uniqueness test cannot be applied to a set
        # that has had its duplicates removed.
        "population": "SELECT name FROM debater_ratings"
                      " WHERE COALESCE(open_div,1)=1",
        "tab": "debaters",
        "checks": [
            # Elo and its standard error, printed "ELO 1,829 ±96". The labels are
            # upper-cased by CSS and inner_text() returns the TRANSFORMED text,
            # so every pattern here is case-insensitive - matching "Elo" against
            # the rendered "ELO" silently scraped None and passed nothing.
            ("elo", r"\bELO\s+([\d,]+)\s*±",
             "SELECT ROUND(elo) FROM debater_ratings WHERE person_id=?"),
            ("elo_se", r"\bELO\s+[\d,]+\s*±\s*(\d+)",
             "SELECT ROUND(elo_se) FROM debater_ratings WHERE person_id=?"),
            # Rank, re-derived by counting who outranks them rather than by
            # reading the rank the bundle stored. This is the check that catches
            # an ORDER BY built on one quantity while the page prints another -
            # which shipped: the site had #1 on 2,001 and #2 on 2,014.
            # Checked as a RANGE, not an equality, and deliberately. The page
            # ships a POSITIONAL rank - the row's index in the sorted table -
            # while the honest independent re-derivation, "how many people are
            # rated above this one", is a COMPETITION rank, and the two differ
            # by exactly the size of the tie. Insisting they match made 20 of 32
            # debaters fail by 1 to 3 places, none of which is an error in
            # either number. What is worth asserting is that the printed rank
            # lies inside its own tie group: below that it claims people above
            # it that are not, above it the ORDER BY is not the column shown.
            ("rank", r"#([\d,]+)\s+of\s+[\d,]+",
             "SELECT 1 + (SELECT COUNT(*) FROM debater_ratings b"
             " WHERE COALESCE(b.open_div,1)=1 AND b.rounds >= 1"
             "   AND b.peak_elo"
             "     > a.peak_elo),"
             " (SELECT COUNT(*) FROM debater_ratings b"
             " WHERE COALESCE(b.open_div,1)=1 AND b.rounds >= 1"
             "   AND b.peak_elo"
             "     >= a.peak_elo)"
             " FROM debater_ratings a WHERE a.person_id=?", "range"),
            # Rounds actually played, counted from the entries, not read out of
            # the rating row that also stores it. This is the check that would
            # catch a rating built on a different round set than the one shown.
            #
            # A round only counts if it could be rated at all, and two things
            # stop that: a side with nobody linked to it (Tabroom published the
            # entry but not its people - 74 debaters have at least one), and the
            # single match in the whole table where one person is entered on
            # BOTH sides and so would be debating themselves. Counting those
            # made the oracle read 1-3 rounds high for 4.6% of debaters, which
            # looked like a site bug and was a definition. With both excluded
            # this reproduces debater_ratings.rounds for 25,576 of 25,576.
            ("rounds", r"([\d,]+)\s+rounds\s*·",
             "SELECT COUNT(*) FROM (SELECT m.match_id FROM matches m"
             " JOIN entries e ON e.entry_id IN (m.gov_entry, m.opp_entry)"
             " JOIN entry_debaters ed USING (entry_id)"
             " WHERE ed.person_id=?"
             "   AND EXISTS (SELECT 1 FROM entry_debaters g"
             "               WHERE g.entry_id=m.gov_entry)"
             "   AND EXISTS (SELECT 1 FROM entry_debaters o"
             "               WHERE o.entry_id=m.opp_entry)"
             "   AND NOT EXISTS (SELECT 1 FROM entry_debaters a"
             "                   JOIN entry_debaters b ON a.person_id=b.person_id"
             "                   WHERE a.entry_id=m.gov_entry"
             "                     AND b.entry_id=m.opp_entry)"
             " GROUP BY m.match_id)"),
            ("peak", r"\bPEAK\s+([\d,]+)",
             "SELECT ROUND(peak_elo) FROM debater_ratings WHERE person_id=?"),
            ("win_pct", r"\bWIN\s*%\s*([\d.]+)",
             "SELECT ROUND(win_pct,1) FROM debater_ratings WHERE person_id=?"),
        ],
        "invariants": [
            ("peak_at_least_elo",
             "SELECT CASE WHEN peak_elo >= elo - 0.05 THEN 1 ELSE 0 END"
             " FROM debater_ratings WHERE person_id=?"),
            ("wins_within_rounds",
             "SELECT CASE WHEN wins <= rounds THEN 1 ELSE 0 END"
             " FROM debater_ratings WHERE person_id=?"),
            ("win_pct_in_range",
             "SELECT CASE WHEN win_pct BETWEEN 0 AND 100 THEN 1 ELSE 0 END"
             " FROM debater_ratings WHERE person_id=?"),
        ],
    },
    "school": {
        "marker": MARKER["school"],
        "palette_kind": "School",
        # Sampled from the OPEN-DIVISION population, because that is the one the
        # site publishes. `v_schools` is a plain GROUP BY over debater_ratings
        # with no division filter and has 1,381 names; the bundle's schools table
        # is folded over the debaters rows, which bundle.build already filters to
        # open_div=1, so it has 1,190. The 191 in the difference are schools
        # whose every rated career was spent in novice or JV - they are not on
        # the site to be found, and sampling them reported 135 "the palette
        # returns nothing" failures that were the harness asking for pages the
        # site deliberately does not publish. Containment is clean in the other
        # direction: no shipped school is missing from v_schools.
        "sample": "SELECT school, school FROM ("
                  "  SELECT school, COUNT(*) d FROM debater_ratings"
                  "   WHERE school IS NOT NULL AND school <> ''"
                  "     AND COALESCE(open_div,1)=1"
                  "   GROUP BY school) WHERE d >= 2",
        "excluded": "SELECT COUNT(*) FROM ("
                    "  SELECT school FROM debater_ratings"
                    "   WHERE school IS NOT NULL AND school <> ''"
                    "   GROUP BY school"
                    "  EXCEPT"
                    "  SELECT school FROM debater_ratings"
                    "   WHERE school IS NOT NULL AND school <> ''"
                    "     AND COALESCE(open_div,1)=1 GROUP BY school)",
        "tab": "schools",
        "checks": [
            # The panel's own words are "4 debaters" in the header and
            # "DEBATERS 4 all seasons" in the tile, and the number it prints is
            # the OPEN-DIVISION population - the same filter the Debaters screen
            # uses. Counting every rated debater instead made this fail on any
            # school with a novice-only career in it, which is the harness
            # asserting a definition the page never claimed. (That the two
            # populations are hard to tell apart on the page is a real finding,
            # but it is finding B, not this check.)
            ("debaters", r"·\s*([\d,]+)\s+debaters",
             "SELECT COUNT(*) FROM debater_ratings"
             " WHERE school=? AND COALESCE(open_div,1)=1"),
        ],
        "invariants": [],
        "key_is_text": True,
    },
    "tournament": {
        "marker": MARKER["tournament"],
        "palette_kind": "Tournament",
        # Unique on the FOLDED name. SQLite groups under BINARY collation, so
        # "NUEVA PARLI INVITATIONAL" and "Nueva Parli Invitational" are two
        # distinct strings and both passed a uniqueness test - while the site's
        # palette and this file's own identity check both fold case and
        # whitespace, so neither could tell the two editions apart. Four
        # tournaments leaked through that gap, the palette opened the other
        # edition, and its perfectly correct number was compared against the
        # sampled edition's oracle. Fold on the same side of the comparison as
        # everything that consumes it.
        "sample": "SELECT tourn_id, name FROM v_tournaments WHERE matches >= 8",
        "population": "SELECT name FROM v_tournaments",
        "tab": "tournaments",
        "checks": [
            # Counted through the events, which is what "debates at this
            # tournament" means once events that are not this format have been
            # dropped - see publish._drop_non_format_events.
            ("debates", r"([\d,]+)\s+debates",
             "SELECT COUNT(DISTINCT m.match_id) FROM matches m"
             " JOIN events e USING (event_id) WHERE e.tourn_id=?"),
        ],
        "invariants": [
            # matches.tourn_id and the event's own tourn_id are two independent
            # spellings of the same fact. They can only disagree if a match
            # outlived the event it belonged to, which is exactly what a partial
            # delete leaves behind.
            ("match_tourn_agrees_with_event",
             "SELECT CASE WHEN (SELECT COUNT(*) FROM matches WHERE tourn_id=?1)"
             " = (SELECT COUNT(DISTINCT m.match_id) FROM matches m"
             "    JOIN events e USING (event_id) WHERE e.tourn_id=?1)"
             " THEN 1 ELSE 0 END"),
        ],
    },
    # Judges are NOT reachable through the palette - it resolves a name to the
    # person of that name, so every judge who also debated opened their debater
    # profile and was then checked against judge SQL. They have their own screen
    # and their panels open from its rows, so that is how they are sampled; the
    # screen is a top-N table, so the pool is however many rows it renders.
    "judge": {
        "marker": MARKER["judge"],
        "open": "table",
        "tab": "judges",
        "key_is_text": True,
        "sample": "SELECT judge_name, judge_name FROM ballots"
                  " WHERE judge_id IS NOT NULL GROUP BY judge_name"
                  " HAVING COUNT(DISTINCT judge_id) = 1",
        # Keyed on judge_id, deliberately, even though the sample is a name.
        # The page prints the bundle's judges row verbatim and that row is
        # grouped by judge_id, so one judge's ballots include every spelling of
        # their name: id 32480 has 204 ballots as "Timothy Lewis" and 4 more as
        # "Tim Lewis". 363 judge_ids carry more than one spelling and 20,744
        # ballots carry a name with no id at all, so a name-keyed count is a
        # different set of ballots and disagreed with the page for 606 of 13,925
        # judges. The sample's HAVING COUNT(DISTINCT judge_id)=1 is what makes
        # the subselect below unambiguous.
        "checks": [
            ("ballots", r"([\d,]+)\s+ballots\s*·",
             "SELECT COUNT(*) FROM ballots b JOIN matches m USING (match_id)"
             " WHERE b.judge_id = (SELECT judge_id FROM ballots"
             "   WHERE judge_name = ?1 AND judge_id IS NOT NULL LIMIT 1)"),
            ("tournaments", r"·\s*([\d,]+)\s+tournaments",
             "SELECT COUNT(DISTINCT m.tourn_id) FROM ballots b"
             " JOIN matches m USING (match_id)"
             " WHERE b.judge_id = (SELECT judge_id FROM ballots"
             "   WHERE judge_name = ?1 AND judge_id IS NOT NULL LIMIT 1)"),
        ],
        "invariants": [],
    },
}


# ------------------------------------------------------------------- the driver

class Site:
    def __init__(self, page):
        self.page = page
        self.errors: list[str] = []
        page.on("console", lambda m: self.errors.append(f"{m.type}: {m.text}")
                if m.type == "error" else None)
        page.on("pageerror", lambda e: self.errors.append(f"pageerror: {e}"))

    def boot(self, url):
        self.page.goto(url, wait_until="load", timeout=180000)
        self.page.wait_for_selector("[data-tab]", timeout=180000)
        self.page.wait_for_timeout(2500)
        self.errors.clear()

    def tab(self, name):
        if name in PILL:
            self.page.click(f'[data-tab="{name}"]')
            self.page.wait_for_timeout(800)
            return True
        self.page.click(PAL)
        self.page.wait_for_selector(DLG, timeout=8000)
        self.page.fill(f'{DLG} input[role="combobox"]', name)
        self.page.wait_for_timeout(450)
        opt = self.page.query_selector('#palette-list [role="option"]')
        if not opt:
            self.page.keyboard.press("Escape")
            return False
        opt.click()
        self.page.wait_for_timeout(800)
        if self.page.query_selector(DLG):
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(250)
        return True

    def table_rows(self, tab):
        """The labels a screen's own table renders, in its own order.

        For kinds the palette cannot reach. The table is however long the page
        chose to make it, so this is a census of what is on the screen rather
        than a sample of the database.
        """
        if not self.tab(tab):
            return []
        return [c for c in (first_cell(r.inner_text())
                            for r in self.page.query_selector_all(ROW)) if c]

    def open_from_table(self, tab, label):
        """Open a row's drilldown by clicking the row itself.

        The tables are virtualised and recycle their <tr> nodes, so a handle is
        only valid for as long as the list stays where it was. Playwright
        scrolls an element into view before clicking it, that scroll re-windows
        the list, and the handle then renders a DIFFERENT row - clicking a judge
        at list index t opened index 2t-24 for every t >= 25. So: scroll first,
        let the list settle, then find the row again and click that one.
        """
        if not self.tab(tab):
            return None
        for r in self.page.query_selector_all(ROW):
            if first_cell(r.inner_text()) != label:
                continue
            r.scroll_into_view_if_needed()
            self.page.wait_for_timeout(400)
            r = next((x for x in self.page.query_selector_all(ROW)
                      if first_cell(x.inner_text()) == label), None)
            if r is None:            # scrolled out of the rendered window
                return None
            r.click()
            self.page.wait_for_timeout(1300)
            panel = self.page.query_selector(PANEL)
            if not panel:
                return None
            got = {"text": re.sub(r"\s+", " ", panel.inner_text().replace("\n", " ")),
                   "aria": panel.get_attribute("aria-label")}
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(350)
            return got
        return None

    def open_by_search(self, label, kind=None):
        """Find an entity through the palette and open it. Returns panel text.

        Every option is prefixed with its kind - "SCHOOL Carter …", "DEBATER
        Carter Mitchell …" - so when a kind is given this walks to the first
        option that is both that kind and that name instead of taking whatever
        the ranker put on top. It has to: typing a school's name puts a person
        first for 169 of 1,156 schools, because the debaters are indexed before
        the schools and the ranker breaks ties on index position, so "Cypress"
        opens Cypress Ohebsion and "Merced" opens Mercedes Ferris. Taking the
        first hit made 14.6% of the schools screen unverifiable.

        Whether the entity WAS the first hit is returned as `first`, because
        that is a fact about the search worth reporting rather than hiding.
        """
        self.page.click(PAL)
        self.page.wait_for_selector(DLG, timeout=8000)
        self.page.fill(f'{DLG} input[role="combobox"]', label[:60])
        self.page.wait_for_timeout(700)
        opts = self.page.query_selector_all('#palette-list [role="option"]')
        opt, rank = (opts[0], 0) if opts else (None, -1)
        if kind and opts:
            ident = self.page.eval_on_selector_all(
                '#palette-list [role="option"]', OPTION_IDENT)
            opt, rank = None, -1
            for i, (o, (opt_kind, opt_name)) in enumerate(zip(opts, ident)):
                if option_is(opt_kind, opt_name, kind, label):
                    opt, rank = o, i
                    break
        if not opt:
            self.page.keyboard.press("Escape")
            self.page.wait_for_timeout(200)
            return None
        opt.click()
        self.page.wait_for_timeout(1300)
        panel = self.page.query_selector(PANEL)
        if not panel:
            return None
        text = panel.inner_text().replace("\n", " ")
        aria = panel.get_attribute("aria-label")
        self.page.keyboard.press("Escape")
        self.page.wait_for_timeout(350)
        return {"text": re.sub(r"\s+", " ", text), "aria": aria, "rank": rank}


def fold_unique(conn, pool, spec, excluded, kind):
    """Keep only the rows whose label is unique once folded the page's way.

    Uniqueness is counted over `population` - every label the page indexes - and
    not over the sample, because the sample is a filtered subset and a name that
    collides with something outside it is just as ambiguous to type. Dropped
    rows are counted, never silently discarded.
    """
    seen = {}
    if spec.get("population"):
        for (label,) in conn.execute(spec["population"]):
            if label is None:
                continue
            k = fold_label(expected_aria(label, spec))
            seen[k] = seen.get(k, 0) + 1
    kept, dropped = [], 0
    for key, label in pool:
        if label is None:
            continue
        k = fold_label(expected_aria(label, spec))
        if seen.get(k, 1) > 1:
            dropped += 1
        else:
            kept.append((key, label))
    if dropped and excluded is not None:
        excluded[kind] = excluded.get(kind, 0) + dropped
    return kept


def one_scalar(conn, sql, arg):
    row = conn.execute(sql, (arg,)).fetchone()
    return None if row is None else row[0]


def one_scalar_noarg(conn, sql):
    row = conn.execute(sql).fetchone()
    return None if row is None else row[0]


def verify_entities(site, conn, kinds, n, shard, out, excluded=None):
    rng = random.Random(20260802 + (shard[0] if shard else 0))
    for kind in kinds:
        spec = ENTITY[kind]
        if excluded is not None and spec.get("excluded"):
            excluded[kind] = one_scalar_noarg(conn, spec["excluded"])
        if spec.get("open") == "table":
            pool = site.table_rows(spec["tab"])
            known = {r[1] for r in conn.execute(spec["sample"]).fetchall()}
            skipped = [p for p in pool if p not in known]
            if skipped and excluded is not None:
                excluded[kind] = len(skipped)
            pool = [(p, p) for p in pool if p in known]
        else:
            pool = conn.execute(spec["sample"]).fetchall()
            # Uniqueness has to be tested with the SAME fold the page uses, and
            # SQL cannot do it: SQLite groups under BINARY, so "SCDL State Quals
            # DEBATE" and "SCDL State Quals  DEBATE" are two names, and
            # "Sujith\t Thalamati" and "Sujith Thalamati" are two debaters. The
            # page folds both to one string, opens whichever it ranks first, and
            # the panel's own aria-label then agrees with what was searched - so
            # the check reads a real number off the wrong row and calls the site
            # wrong. This is the third time the same lesson has cost a false
            # failure; do it once, here, in the language that owns the fold.
            pool = fold_unique(conn, pool, spec, excluded, kind)
        if not pool:
            continue
        rng.shuffle(pool)
        if shard:
            i, total = shard
            pool = [p for j, p in enumerate(pool) if j % total == i]
        pool = pool[:n]
        for key, label in pool:
            if not label:
                continue
            site.errors.clear()
            try:
                # Search for what the page shows, not for what the database
                # stores: the palette rows are titled with the bare name.
                query = expected_aria(label, spec)
                if spec.get("open") == "table":
                    got = site.open_from_table(spec["tab"], query)
                else:
                    got = site.open_by_search(query, spec.get("palette_kind"))
            except Exception as exc:                       # a hung panel is a result
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "open", "ok": False,
                            "detail": f"{type(exc).__name__}: {exc}"})
                continue
            if not got:
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "open", "ok": False,
                            "detail": "palette returned no result / no panel"})
                continue
            # The panel has to BE the entity we asked for before its numbers
            # mean anything, and the panel says who it is: its aria-label is the
            # name it is showing. A unique name is still not an unambiguous
            # query - "Lang" is one person's whole name and also the start of a
            # dozen others', and the palette ranks a longer match first - which
            # is why a handful of debaters appeared to have the wrong Elo, rank,
            # peak and win% all at once. Reading the label the panel gives back
            # costs nothing and turns "wrong number" into "different entity".
            want = expected_aria(label, spec)
            got_aria = (got.get("aria") or "").strip()
            if want and got_aria and fold_label(got_aria) != fold_label(want):
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "identity", "ok": False,
                            "detail": f"searched {want!r}, opened {got_aria!r};"
                                      f" numbers not checked"})
                continue
            # Names also collide ACROSS kinds - there is a school called Carter
            # and a debater called Carter - and both panels are titled "Carter",
            # so the aria check above passes and the numbers still would not
            # mean what we think. The tiles say which kind it is.
            marker = spec.get("marker")
            if marker and not re.search(marker, got["text"], re.I):
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "kind", "ok": False,
                            "detail": f"opened a panel that is not a {kind}"
                                      f" ({guess_kind(got['text'])});"
                                      f" numbers not checked"})
                continue
            # Not a failure - the entity was found and its numbers are about to
            # be checked - but a fact about the search worth counting: a reader
            # who types this name does not get this thing first.
            if got.get("rank", 0) > 0:
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "outranked", "ok": True,
                            "observation": True,
                            "detail": f"first hit at position {got['rank']}"})
            arg = label if spec.get("key_is_text") else key
            for name, pattern, sql, *mode in spec["checks"]:
                m = re.search(pattern, got["text"], re.I)
                rendered = num(m.group(1)) if m else None
                try:
                    row = conn.execute(sql, (arg,)).fetchone()
                except Exception as exc:
                    out.append({"kind": kind, "key": key, "label": label,
                                "check": name, "ok": False,
                                "detail": f"oracle SQL failed: {exc}"})
                    continue
                if mode and mode[0] == "range":
                    lo, hi = (None, None) if row is None else (row[0], row[1])
                    ok = (rendered is not None and lo is not None
                          and lo - 0.5 <= rendered <= hi + 0.5)
                    expected = f"{lo}..{hi}"
                else:
                    expected = None if row is None else row[0]
                    ok = close(rendered,
                               None if expected is None else float(expected))
                out.append({"kind": kind, "key": key, "label": label,
                            "check": name, "ok": ok, "rendered": rendered,
                            "expected": expected,
                            "detail": "" if ok else
                                      f"rendered {rendered} vs oracle {expected}"})
            for name, sql in spec.get("invariants", []):
                try:
                    val = one_scalar(conn, sql, arg)
                except Exception as exc:
                    val = None
                    detail = f"invariant SQL failed: {exc}"
                else:
                    detail = "" if val == 1 else "invariant violated"
                out.append({"kind": kind, "key": key, "label": label,
                            "check": name, "ok": val == 1, "detail": detail})
            new_errs, known_errs = classify_errors(real_errors(site.errors))
            if new_errs:
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "console", "ok": False,
                            "detail": "; ".join(new_errs[:3])})
            if known_errs:
                out.append({"kind": kind, "key": key, "label": label,
                            "check": "console_known", "ok": True, "known": True,
                            "detail": "; ".join(known_errs[:1])})


def _scrape_screen(site, conn, site_oracle, screen, checks):
    """Every check on one screen, against the screen as it stands right now."""
    body = re.sub(r"\s+", " ", site.page.inner_text("body"))
    rows = []
    for c in checks:
        try:
            expected = site_oracle.run_oracle(conn, c)
        except Exception as exc:
            rows.append({"kind": "screens", "screen": screen, "check": c.id,
                         "ok": False, "rendered": None,
                         "detail": f"oracle failed: {exc}"})
            continue
        if c.scrape.startswith("text:"):
            m = re.search(c.scrape[5:], body)
            rendered = m.group(1) if m else None
        else:
            el = site.page.query_selector(c.scrape)
            rendered = el.inner_text() if el else None
        ok, detail = site_oracle.compare(rendered, expected, c.compare)
        rows.append({"kind": "screens", "screen": screen, "check": c.id,
                     "figure": c.figure, "ok": ok, "rendered": rendered,
                     "expected": expected, "severity": c.severity,
                     "detail": detail})
    return rows


def verify_screens(site, conn, out):
    try:
        from tools import site_oracle                      # noqa: F401
    except Exception:
        site_oracle = None
    try:
        import site_oracle as _so                          # same dir
        site_oracle = _so
    except Exception:
        pass
    if site_oracle is None or not getattr(site_oracle, "CHECKS", None):
        out.append({"kind": "screens", "check": "oracle",
                    "ok": False,
                    "detail": "tools/site_oracle.py absent or empty - run the"
                              " oracle workflow first; screen pass skipped"})
        return
    by_screen: dict[str, list] = {}
    for c in site_oracle.CHECKS:
        by_screen.setdefault(c.screen, []).append(c)
    for screen, checks in by_screen.items():
        site.errors.clear()
        tabname = {"search_h2h": "search", "network_misc": "network"}.get(screen, screen)
        try:
            if not site.tab(tabname):
                out.append({"kind": "screens", "screen": screen, "check": "reach",
                            "ok": False, "detail": "tab unreachable"})
                continue
        except Exception as exc:
            out.append({"kind": "screens", "screen": screen, "check": "reach",
                        "ok": False, "detail": str(exc)})
            continue
        # Scrape the whole screen, and if NOTHING on it scraped, give it another
        # go before believing that. A screen that has not finished rendering
        # looks exactly like a screen printing nothing, and the Network screen -
        # 3,013 nodes and 105,964 edges, reached through the palette rather than
        # a pill - is slow enough to lose that race: one run reported all five
        # of its figures as missing and the next reported none. A verifier that
        # cries wolf on a timing flake gets ignored, which costs more than the
        # extra second. A screen that is genuinely blank fails on the retry too.
        rows = _scrape_screen(site, conn, site_oracle, screen, checks)
        # Re-read once if anything failed, not only if EVERYTHING was blank. The
        # first version waited only on a wholly unrendered screen, which missed
        # the commoner race: these screens animate their figures, so a scrape can
        # land on an interpolated frame and read a number the page never settles
        # on. Eras did exactly that - its season block was reported missing a row
        # whose text appears nowhere in the finished page, and the same body
        # captured a second later compared clean. A genuinely wrong figure is
        # still wrong on the second read; only the race is forgiven.
        if rows and any(not r["ok"] for r in rows):
            # Reload before believing a failure. The pass walks thirteen screens
            # in one page, and the page keeps state across them - the season
            # selector above all - so a screen read after five others is not the
            # screen a reader arrives at. Eras reported a season row missing that
            # appears nowhere in the finished page, three runs identically, and
            # the same screen opened on a fresh load compared clean. Cheap,
            # because it only happens on a failure, and a real one survives it.
            url = site.page.url
            site.boot(url)
            if site.tab(tabname):
                site.page.wait_for_timeout(1200)
                rows = _scrape_screen(site, conn, site_oracle, screen, checks)
        out.extend(rows)
        errs = real_errors(site.errors)
        if errs:
            out.append({"kind": "screens", "screen": screen, "check": "console",
                        "ok": False, "detail": "; ".join(errs[:5])})


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=URL)
    ap.add_argument("--db", default=str(DB))
    ap.add_argument("--screens", action="store_true")
    ap.add_argument("--entities", type=int, default=0)
    ap.add_argument("--kinds", default="debater,school,tournament,judge")
    ap.add_argument("--shard", default="", help="i/N")
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    shard = None
    if args.shard:
        i, n = args.shard.split("/")
        shard = (int(i), int(n))

    conn = sqlite3.connect(f"file:{args.db}?mode=ro", uri=True)
    out: list[dict] = []
    excluded: dict[str, int] = {}

    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        browser = p.chromium.launch(args=LAUNCH_ARGS)
        page = browser.new_page(viewport={"width": 1512, "height": 1100})
        site = Site(page)
        site.boot(args.url)
        if args.screens:
            verify_screens(site, conn, out)
        if args.entities:
            verify_entities(site, conn, args.kinds.split(","),
                            args.entities, shard, out, excluded)
        browser.close()

    fails = [r for r in out if not r["ok"]]
    known = [r for r in out if r.get("known")]
    payload = {"shard": args.shard or "1/1", "checks": len(out),
               "failures": len(fails), "known": len(known),
               "excluded": excluded, "results": out}
    if args.out:
        pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.out).write_text(json.dumps(payload, indent=1))
    print(f"{len(out) - len(fails)}/{len(out)} passed"
          f"{' (shard ' + args.shard + ')' if args.shard else ''}")
    for r in fails[:40]:
        who = r.get("label") or r.get("screen") or r.get("kind")
        print(f"  FAIL {r.get('kind','')}/{who}/{r['check']}: {r.get('detail','')}")
    if len(fails) > 40:
        print(f"  ... and {len(fails) - 40} more")
    return 1 if fails else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except Exception:
        traceback.print_exc()
        sys.exit(2)
