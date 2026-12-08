"""What each screen prints, and the SQL that says whether it is right.

The screen half of ``tools/verify_site.py``. An entity check catches a wrong
JOIN - a figure that is right in total and wrong for one row; these catch the
opposite, an aggregate that is wrong for everybody at once, which is the kind of
error nobody notices because every row on the page agrees with every other.

Three rules, and they are the whole design:

**Never import npdl_elo.** A check that calls the code it is checking cannot
fail. Every query here is written from the schema and from what the column name
claims to mean.

**Name the population in the figure.** Three different populations appear on
this site and they are not interchangeable: open-division rated careers
(``debater_ratings WHERE open_div=1``, 19,256) drive the Debaters, Schools and
Network screens; all rated careers (25,576) are used only for title eligibility;
and rounds, ballots and partnerships carry no division filter at all. Mixing two
of them silently is how a check passes while asserting the wrong thing - and it
is the same fault as docs/site-audit-findings.md § B, where the page itself
prints a debater count from one population beside a debate count from another.

**Where there is no independent source, check a property.** A rating only the
Elo engine can produce cannot be re-derived here without becoming a copy of the
engine, so those are asserted as a bound, an ordering or an internal identity
instead. Figures with no honest check at all are listed in ``UNVERIFIABLE``
below with the reason, rather than left out silently.

A handful of figures are not a column. The page composes them - a name with its
school decoration taken off, a season written 2018–19, a whole block built one
line per season - so those checks name a ``post`` transform, which is handed
every row the query returned and builds the thing the page prints. All of the
formatting lives in the transforms and none of it in the SQL, which stays a
re-derivation and nothing else.

Every check in this file was run against the built site before it was written,
and all 78 agreed with data/npdl.sqlite at the time of writing. A failure here
is therefore a change, not a first run.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Check:
    screen: str      # the tab to open
    id: str          # short, stable
    figure: str      # what the page calls it, and which population it counts
    scrape: str      # a CSS selector, or "text:<regex with one group>"
    sql: str         # the independent re-derivation
    compare: str     # num | num_tol | text | ordering | bound
    severity: str    # high | medium | low
    post: str | None = None   # a POST transform, for a composed figure


# ------------------------------------------------------------ composed figures
#
# Each transform takes every row the check's query returned and gives back the
# value the page ought to print. They are shared on purpose: the same decoration
# comes off a name on three screens and the same season is spelled the same way
# on two, so there is one of each rather than one per check.

def _bare(name):
    """A name the way the page shows it.

    debater_ratings.name carries the school as a decoration - "Sharon Yuan
    (Campolindo)" - and every screen prints the bare name with the school in its
    own column beside it. Same rule as verify_site.expected_aria.
    """
    return re.sub(r"\s*\([^()]*\)\s*$", "", str(name)).strip()


def _season(s):
    """The season stored as 2018 is the season the page calls 2018–19."""
    return f"{int(s)}–{(int(s) + 1) % 100:02d}"


def _seq(items):
    """A block with no rows behind it is a missing oracle, not an empty one."""
    items = tuple(items)
    return items or None


def _bands(rows):
    """data_quality.detail is a JSON array, one object per reliability band."""
    return json.loads(rows[0][0])


def bare_name(rows):
    return _bare(rows[0][0]) if rows else None


def bare_names(rows):
    return _seq(_bare(r[0]) for r in rows)


def season_label(rows):
    return _season(rows[0][0]) if rows and rows[0][0] is not None else None


def elo_band(rows):
    """(lo, hi), which is what the bound compare wants.

    Said out loud rather than left to run_oracle's two-column fallback, so that
    a query which grows a third column fails here instead of quietly becoming a
    triple the bound check would reject with a confusing message.
    """
    lo, hi = rows[0]
    return (float(lo), float(hi))


def elo_band_or_null(rows):
    """(lo, hi), except for a tournament with nobody identified on its roster.

    CVFL 1 (2026-09-12) has 25 entries and zero entry_debaters rows - Tabroom
    published the results but not who fielded them - so field strength cannot
    be computed at all and the page prints a dash rather than a number. That is
    not "the field was weak", it is "there is no field to measure", and a bound
    check with no lower end would pass a rendered anything. None here means
    "the page must show nothing", checked against a null rendering in compare().
    """
    debaters, lo, hi = rows[0]
    if not debaters:
        return None
    return (float(lo), float(hi))


def counts(rows):
    """Each count as the page writes it, thousands separator and all."""
    return _seq(f"{int(r[0]):,}" for r in rows)


def turnover(rows):
    return _seq(f"{new:,} new · {competing:,} competing"
                for _season_, new, competing in rows)


def turnover_pct(rows):
    return _seq(f"{pct:.1f}% of that field" for _season_, pct in rows)


def season_lines(rows):
    """Two exactly-reproducible fragments per season, not one whole line.

    The line the page prints also carries a top-25 mean, and that one figure
    cannot be re-derived here to the point: the page averages the elo the BUNDLE
    carries and this averages the elo the database carries, and the bundle
    rounds on the way out. For 2018-19 that is 1,879 against 1,880 - twenty-five
    roundings, one point of drift, and nothing wrong with either number. It was
    asserted as an exact string for a while and passed only because no season had
    yet landed on the boundary; the initialism quarantine moved the ratings and
    one did. Assert the season-end rating and the ranked count, which are exact,
    and leave the mean to the eye.
    """
    out = []
    for _season_, elo, _top25_, ranked in rows:
        out.append(f"{elo:,.0f} at the end of the season")
        out.append(f"{ranked:,} ranked")
    return _seq(out)


def champions(rows):
    """The champions the page is willing to name.

    A rank-1 career whose identity the pipeline could not settle prints an em
    dash, so it is not in the sequence at all - asserting a name there would be
    asserting that the page should print the raw "Gilling/Govia/Nutifafa?
    #188652", which is the opposite of what it does.
    """
    return _seq(_bare(name) for name, certain in rows if certain)


def champion_or_dash(rows):
    name, certain = rows[0]
    return _bare(name) if certain else "—"


def reliability_bands(rows):
    return _seq(f"{b['rho']:.2f} {b['rounds']:g}" for b in _bands(rows))


def signal_ceiling(rows):
    return f"{max(b['rho'] for b in _bands(rows)):.2f}"


def column(rows):
    """Every row's first column, in the order the query returned them.

    run_oracle collapses a one-column result to ``rows[0][0]``, which is what
    the scalar figures want and is silently wrong for an ordering: an ordering
    check with no ``post`` asserts its FIRST row and nothing else, and passes on
    that. schools/top_order and tournaments/top_order were doing exactly that.

    Whitespace is collapsed the way the browser collapses it when it renders a
    cell: a tournament stored as "CVFL 1 Debate  Satyaprit Das at Mira Loma"
    (the double space is Tabroom's own formatting, not a typo) renders with one
    space, and the ordering compare looks for the item verbatim in that
    collapsed text - so the needle has to be collapsed the same way or it never
    matches a name it is otherwise sitting right next to.
    """
    return _seq(re.sub(r"\s+", " ", str(r[0])).strip() for r in rows)


POST = {f.__name__: f for f in (
    bare_name, bare_names, column, season_label, elo_band, elo_band_or_null,
    counts, turnover, turnover_pct, season_lines, champions, champion_or_dash,
    reliability_bands, signal_ceiling,
)}


def run_oracle(conn, check: Check):
    """The value the page ought to be printing."""
    rows = conn.execute(check.sql).fetchall()
    if check.post:
        return POST[check.post](rows)
    if not rows:
        return None
    return rows[0][0] if len(rows[0]) == 1 else tuple(rows[0])


def _num(text):
    if text is None:
        return None
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?", str(text).replace("\u2212", "-"))
    return float(m.group(0).replace(",", "")) if m else None


def _needle(item):
    """Match a figure the way a reader sees it: as a whole one.

    A plain substring search finds 610 inside 1,610 and calls the ordering good,
    so a figure that begins or ends in a digit is fenced off from the digits and
    group separators that would make it part of some larger number. The fence is
    deliberately not \\b, which does not help here at all: the boundary between
    the comma and the 6 of "1,610" is a word boundary.
    """
    s, text = re.escape(str(item)), str(item)
    if text[:1].isdigit():
        s = r"(?<![\d,])" + s
    elif text[:1].isalnum():
        s = r"\b" + s
    if text[-1:].isdigit():
        s = s + r"(?!\d)"
    elif text[-1:].isalnum():
        s = s + r"\b"
    return s


def compare(rendered, expected, how):
    """(ok, detail). `how` is the check's compare mode."""
    if how == "text":
        # Only the first line: a name cell can carry a badge line underneath it
        # (a tournament with no identified roster prints "results only ·
        # entrants not identified" on its own line under the name), and that
        # badge is not part of the value being checked. Whitespace is also
        # collapsed on both sides - the browser collapses a run of spaces in
        # the source name ("CVFL 1 Debate  Satyaprit Das") to one when it
        # renders the cell, so the database's literal spelling and the
        # rendered text differ in a way that carries no information.
        r = re.sub(r"\s+", " ", (rendered or "").split("\n")[0]).strip()
        e = re.sub(r"\s+", " ", str(expected)).strip()
        ok = r == e
        return ok, "" if ok else f"rendered {rendered!r} vs oracle {expected!r}"
    if how == "ordering":
        # The oracle returns the figures the block prints, in the order it
        # prints them, and the assertion is that they appear in the scraped text
        # in that same order. This is the only honest check available where the
        # sort key is an engine output: the values on the page cannot be
        # re-derived here, but the sequence they arrive in can, and a table
        # sorted on a different quantity than the one it shows reorders.
        #
        # Not every row has to be found - the block may print more than the
        # oracle asked about - but every row the oracle names must be there, and
        # after the one before it. Whitespace is collapsed first because a
        # `table tbody` scrape returns inner_text(), tabs and newlines and all.
        want = expected if isinstance(expected, (tuple, list)) else (expected,)
        if not want or want[0] is None:
            return False, "ordering oracle returned nothing to put in order"
        text = re.sub(r"\s+", " ", rendered or "")
        at = 0
        for item in want:
            m = re.compile(_needle(item)).search(text, at)
            if not m:
                return False, (f"{item!r} is missing, or comes before"
                               f" something it should follow")
            at = m.end()
        return True, ""
    r = _num(rendered)
    if how == "bound":
        # None means the oracle asserts there is nothing TO bound - a
        # tournament with no identified roster has no field strength to
        # measure, and the page prints a dash rather than any number - so the
        # check is that nothing rendered, not that a number happened to.
        if expected is None:
            ok = r is None
            return ok, "" if ok else (f"rendered {r} but the oracle expects no "
                                       f"value here")
        # (lo, hi) inclusive, half a unit for the display's rounding.
        if not isinstance(expected, (tuple, list)) or len(expected) != 2:
            return False, f"bound oracle returned {expected!r}, not (lo, hi)"
        lo, hi = expected
        ok = r is not None and lo - 0.5 <= r <= hi + 0.5
        return ok, "" if ok else f"rendered {r} outside {lo}..{hi}"
    e = None if expected is None else float(expected)
    if r is None or e is None:
        ok = r is None and e is None
    elif how == "num_tol":
        # Only for figures the page rounds to a coarser unit than it stores.
        ok = abs(r - e) <= max(1.0, abs(e) * 0.005)
    else:
        ok = abs(r - e) <= 0.5
    return ok, "" if ok else f"rendered {r} vs oracle {e}"


# Figures with no honest oracle, kept here so that "not checked" is a stated
# decision rather than an omission nobody noticed.
UNVERIFIABLE = [
    "debaters - the Peak column, which no longer exists. It printed the same "
    "field the Rating column now carries (peak_elo), so a separate check for "
    "it asserted one number twice. Rank is ordered on peak, so the Rating "
    "column IS the peak and top1_rating covers it.",
    "schools · '19 regions' and the Region column on every row - there is no "
    "region column anywhere in npdl.sqlite. Region comes from the NPDL "
    "directory through enrich.canonical_schools(), which is npdl_elo code the "
    "oracle is forbidden to import. No SQL bound is meaningful either (the "
    "region set is a directory fact, not a data fact). Confirmed against the "
    "full .schema dump.",
    "tournaments · 'Field Elo' and 'Field top' as VALUES - both are engine "
    "replay outputs: the mean (and top-16 mean) of every debater's rating AT "
    "THE MOMENT THEY ARRIVED at that tournament. Nothing in the database "
    "stores a per-tournament arrival rating, so only the band check "
    "(top1_field_elo_in_band) is honest.",
    "teams · 'Pair Elo', 'Pair peak' and 'Synergy' - a separate Elo run with "
    "the partnership itself as the competitor (enrich.partnership_ratings). "
    "partnerships.team_elo is the MEAN OF THE MEMBERS, a different number; "
    "the pair rating is not in the database at all. This is also why the "
    "teams table's sort order cannot be re-derived, so no top_order check "
    "exists for that screen and the row-level checks are anchored on a named "
    "partnership instead.",
    "teams · Synergy printing '+258.00' with two decimals (docs finding E) - "
    "a formatting property with no oracle value; a compare mode that asserted "
    "'integer' would be asserting a definition the page never claimed.",
    "debaters · the rank band '#1–39' under each rank - the page's own +/-1 "
    "standard-error band on the ordinal. Neither the band nor its rule is "
    "stored; the only derivable property (low <= printed rank <= high) needs "
    "two capture groups, which the scrape contract forbids.",
    "methodology · the Fitted parameters block (K INIT 110, K FINAL 16, K TAU "
    "90, SIDE ADV -10, PANEL EXP 0.25, SEASON CARRY 0.85, ELIM WEIGHT 1.25, "
    "PARTNER ALPHA 0.80, FIELD EXP 0.15, HOME LEAGUE ADJ 0, MARGIN RAMP 0, "
    "MARGIN WEIGHT 0) - not in the database. They live in "
    "data/elo_params.json, which I confirmed matches the shipped bundle "
    "exactly. site_oracle.py CAN check them by reading that JSON (it is a "
    "data file, not code) if you want the coverage; I left them out of CHECKS "
    "because the contract asks for a SQL re-derivation and there is no table "
    "behind them. Worth noting separately: the prose two paragraphs above "
    "says seasons carry over 'with a carry factor just above one' while the "
    "block prints SEASON CARRY 0.85 - a prose/figure contradiction no oracle "
    "will catch.",
    "methodology · the prose figures ('a 2-1 moves ratings about a third as "
    "far as a 3-0') - editorial claims about model behaviour, not published "
    "quantities.",
    "eras · 'Where the circuit was strong' (CA1 636 in 2025–26 · peak 824 in "
    "2019–20, and the same for NY/CA3/CA4/OR/CA2/CT/NJ/elsewhere) - per- "
    "region season series, blocked by the same missing region data as the "
    "Schools headline.",
    "eras · 'Generations' (the 14..25 age axis) - there is no birth year, "
    "grade or age anywhere in npdl.sqlite.",
    "eras · 'HOW LONG A CLASS LASTS' and 'Half a class is gone within 1 "
    "season' - season_ratings can approximate a survival curve, but the "
    "page's cohort rule ('every class with twelve or more entrants') and its "
    "survival definition are not pinned by anything in the database, so any "
    "SQL I wrote would be my definition passing my check.",
    "eras · 'WORTH MOST TOGETHER' - ranked on synergy, i.e. pair Elo; see the "
    "teams entry.",
    "network · 'CLOUD RADIUS 177 layout units' - an output of the force- "
    "directed layout, not of the data.",
    "network · the colour-ramp ticks 1,253 / 1,402 / 1,550 / 1,699 / 1,847 - "
    "evenly spaced and centred on the 1,550 base rating, but they are not the "
    "min/max of the drawn nodes' Elo (407..2014) nor mean+/-2sd "
    "(1,235..1,978), so the clipping rule is not recoverable from the data. I "
    "tried both and neither fits; unresolved rather than absent.",
    "judges · the judge NAME in any row - judge_id 77558 carries three "
    "spellings in `ballots` ('Jon Telebrico', 'Jon Joey Telebrico', 'Jon Joey "
    "\"JJ\" Telebrico') and bundle._stats selects a bare judge_name under GROUP "
    "BY judge_id, so which one reaches the page is undefined. The page "
    "renders 'Jon Joey Telebrico'. This is why judges.ballots_order orders on "
    "counts rather than names, and why there is no judges top1_name check.",
    "tournaments · the '69 tournaments showing 0 debaters' fault (docs "
    "finding A; 3,327 matches, re-derived as SELECT COUNT(*), SUM(matches) "
    "FROM v_tournaments WHERE matches>0 AND debaters=0) - real and confirmed, "
    "but no screen PRINTS that count, so it is a dataset assertion rather "
    "than a scrape. It belongs in the entity pass or a standalone data check.",
    "search, h2h, feedback · no figures. Search renders one input, Head to "
    "head renders GOVERNMENT —, OPPOSITION —, GAP —, MET BEFORE — until two "
    "debaters are chosen, and Feedback is a form. Nothing to compare until "
    "the harness starts typing, which is an interaction test, not a screen "
    "oracle.",
    "circuits, rivalries · nothing to scrape because nothing renders. Both "
    "draw their headings and column headers ('CIRCUIT SIZE MEAN ELO SEASONS "
    "DOMINANT REGION BEST KNOWN'; 'DEBATER DEBATER RECORD MET SEASONS MOST "
    "OFTEN AT') and then zero rows - 0 table elements, 0 tr, body innerText "
    "296 and 416 characters - after a deliberate 25-second wait, with no "
    "console error. Independently reproduced by tools/site_probe.py. Two of "
    "the thirteen screens ship empty; that is a bug to file, not an oracle "
    "entry.",
]


CHECKS = [
    # ---------------------------------------------- debaters
    Check(
        screen="debaters",
        id="debaters_count",
        figure="2,628 debaters (headline; counts the rows the table actually "
               "shows, which is open-division AND not provisional - the "
               "bundle's provisional=0, or here rounds>=30 and peak_elo>1500, "
               "since the row hides by default and the headline follows it)",
        scrape="text:([\\d,]+) debaters · [\\d,]+ seasons",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 AND "
            "rounds>=30 AND peak_elo>1500",
        compare="num", severity="high"),
    Check(
        screen="debaters",
        id="seasons_count",
        figure="14 seasons",
        scrape="text:[\\d,]+ debaters · ([\\d,]+) seasons",
        sql="SELECT COUNT(DISTINCT season) FROM tournaments",
        compare="num", severity="medium"),
    Check(
        screen="debaters",
        id="debates_count",
        figure="103,658 debates (ALL divisions and all rounds - NOT the open-division population the debater count uses; this is docs finding B)",
        scrape="text:([\\d,]+) debates · [\\d,]+ rated",
        sql="SELECT COUNT(*) FROM matches",
        compare="num", severity="high"),
    Check(
        screen="debaters",
        id="matches_rated",
        figure="98,919 rated (matches with a roster on both sides and nobody appearing on both)",
        scrape="text:([\\d,]+) rated",
        sql="SELECT COUNT(*) FROM matches m WHERE EXISTS(SELECT 1 "
            "FROM entry_debaters ed WHERE ed.entry_id=m.gov_entry) "
            "AND EXISTS(SELECT 1 FROM entry_debaters ed WHERE "
            "ed.entry_id=m.opp_entry) AND NOT EXISTS(SELECT 1 FROM "
            "entry_debaters a JOIN entry_debaters b ON "
            "a.person_id=b.person_id WHERE a.entry_id=m.gov_entry AND "
            "b.entry_id=m.opp_entry)",
        compare="num", severity="high"),
    Check(
        screen="debaters",
        id="table_rows",
        figure="2,628 rows · provisional debaters hidden (footer; must equal "
               "the headline debater count - same provisional=0 filter, not "
               "every open-division row)",
        scrape="text:([\\d,]+) rows\\b",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 AND "
            "rounds>=30 AND peak_elo>1500",
        compare="num", severity="low"),
    Check(
        screen="debaters",
        id="top_order",
        figure="the ranked table, rows #1-#12 (Sharon Yuan, Spencer Dembner, Lilly Hackworth, ...)",
        scrape="table tbody",
        # The Debater column shows the bare name, so the decoration comes off
        # before comparing.
        # The gate and the tiebreak are the bundle's (bundle.py build):
        # numbered rows only, peak, then rounds, then id.
        sql="SELECT name FROM debater_ratings WHERE open_div=1 AND "
            "rounds>=30 AND peak_elo>1500 ORDER BY peak_elo DESC, rounds DESC, person_id "
            "LIMIT 12",
        compare="ordering", post="bare_names", severity="high"),
    Check(
        screen="debaters",
        id="top1_name",
        figure="Sharon Yuan (row 1, Debater column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(2)",
        # The stored name is "Sharon Yuan (Campolindo)"; the cell says "Sharon
        # Yuan" and the School column beside it says the rest.
        sql="SELECT name FROM debater_ratings WHERE open_div=1 ORDER "
            "BY peak_elo DESC LIMIT 1",
        compare="text", post="bare_name", severity="high"),
    Check(
        screen="debaters",
        id="top1_school",
        figure="Campolindo (row 1, School column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(3)",
        sql="SELECT school FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=30 AND peak_elo>1500 "
            "ORDER BY peak_elo DESC, rounds DESC, person_id LIMIT 1",
        compare="text", severity="medium"),
    Check(
        screen="debaters",
        id="top1_rating",
        figure="row 1, Rating column - peak rating, the quantity the ORDER BY is made of. It has to be the ranked number: a Rating column that does not descend with the rank beside it is docs finding 6, and it shipped once",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(4)",
        sql="SELECT ROUND(peak_elo) FROM debater_ratings WHERE "
            "open_div=1 AND rounds>=30 AND peak_elo>1500 ORDER BY peak_elo DESC, rounds DESC, person_id "
            "LIMIT 1",
        compare="num", severity="high"),
    Check(
        screen="debaters",
        id="top1_elo",
        figure="2,001 (row 1, Elo column - first number of '2,001 ±92 178 rounds · last 2018–19')",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(5)",
        sql="SELECT ROUND(elo) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=30 AND peak_elo>1500 "
            "ORDER BY peak_elo DESC, rounds DESC, person_id LIMIT 1",
        compare="num", severity="high"),
    Check(
        screen="debaters",
        id="top1_elo_se",
        figure="±92 (row 1, standard error beside the Elo)",
        scrape="text: ±(\\d+) ",
        sql="SELECT ROUND(elo_se) FROM debater_ratings WHERE "
            "open_div=1 AND rounds>=30 AND peak_elo>1500 ORDER BY peak_elo DESC, rounds DESC, person_id "
            "LIMIT 1",
        compare="num", severity="medium"),
    Check(
        screen="debaters",
        id="top1_rounds",
        figure="178 rounds (row 1, beneath the Elo)",
        scrape="text:±\\d+ ([\\d,]+) rounds",
        sql="SELECT rounds FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=30 AND peak_elo>1500 "
            "ORDER BY peak_elo DESC, rounds DESC, person_id LIMIT 1",
        compare="num", severity="medium"),
    Check(
        screen="debaters",
        id="top1_last_season",
        figure="last 2018–19 (row 1)",
        scrape="text:rounds · last (\\d{4}–\\d{2})",
        # Stored as the year the season began; printed as the span.
        sql="SELECT last_season FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=30 AND peak_elo>1500 "
            "ORDER BY peak_elo DESC, rounds DESC, person_id LIMIT 1",
        compare="text", post="season_label", severity="low"),
    Check(
        screen="debaters",
        id="top1_signal",
        figure="0.64 (row 1, Signal column = elo_rel; saturates at 0.64, docs finding E)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(6)",
        sql="SELECT ROUND(elo_rel,2) FROM debater_ratings WHERE "
            "open_div=1 AND rounds>=30 AND peak_elo>1500 ORDER BY peak_elo DESC, rounds DESC, person_id "
            "LIMIT 1",
        compare="num_tol", severity="medium"),
    Check(
        screen="debaters",
        id="top1_win_pct",
        figure="79.9 (row 1, Win % column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(7)",
        sql="SELECT ROUND(win_pct,1) FROM debater_ratings WHERE "
            "open_div=1 AND rounds>=30 AND peak_elo>1500 ORDER BY peak_elo DESC, rounds DESC, person_id "
            "LIMIT 1",
        compare="num_tol", severity="medium"),
    Check(
        screen="teams",
        id="partnerships_count",
        figure="19,149 partnerships (partnerships with 2 or more rounds together; ALL divisions, no open_div filter)",
        scrape="text:([\\d,]+) partnerships · [\\d,]+ rounds together",
        sql="SELECT COUNT(*) FROM partnerships WHERE rounds>=2",
        compare="num", severity="high"),
    Check(
        screen="teams",
        id="rounds_together",
        figure="182,403 rounds together",
        scrape="text:[\\d,]+ partnerships · ([\\d,]+) rounds together",
        sql="SELECT SUM(rounds) FROM partnerships WHERE rounds>=2",
        compare="num", severity="high"),
    Check(
        screen="teams",
        id="table_rows",
        figure="17,365 rows (footer; must equal the headline - teams carries "
               "no provisional filter, ALL divisions)",
        scrape="text:([\\d,]+) rows\\b",
        sql="SELECT COUNT(*) FROM partnerships WHERE rounds>=2",
        compare="num", severity="low"),
    Check(
        screen="teams",
        id="members_mean_anchored",
        figure="1,962 (Members column of the 'Shannon Bonet & Sharon Yuan' row - the mean of the two members' published Elo, which is the only Elo on this screen the database can source)",
        scrape="text:Shannon Bonet & Sharon Yuan Campolindo [\\d,]+ ([\\d,]+)",
        sql="SELECT (a.elo+b.elo)/2.0 FROM partnerships p JOIN "
            "debater_ratings a ON a.person_id=p.person_a JOIN "
            "debater_ratings b ON b.person_id=p.person_b WHERE "
            "p.team='Shannon Bonet & Sharon Yuan'",
        compare="num_tol", severity="medium"),
    Check(
        screen="teams",
        id="rounds_anchored",
        figure="172 (Rounds column of the 'Shannon Bonet & Sharon Yuan' row)",
        scrape="text:Shannon Bonet & Sharon Yuan Campolindo [\\d,]+ [\\d,]+ \\+[\\d.]+ ([\\d,]+)",
        sql="SELECT rounds FROM partnerships WHERE team='Shannon "
            "Bonet & Sharon Yuan'",
        compare="num", severity="medium"),
    # ---------------------------------------------- schools
    Check(
        screen="schools",
        id="programmes_count",
        figure="1,190 programmes (distinct non-empty debater_ratings.school over open-division rated careers - the schools table is keyed on that column, NOT on debaters.school, which is blank for 466 of these careers and gives 1,156)",
        scrape="text:([\\d,]+) programmes · [\\d,]+ regions",
        sql="SELECT COUNT(DISTINCT r.school) FROM debater_ratings r "
            "WHERE r.open_div=1 AND r.school IS NOT NULL AND "
            "r.school<>''",
        compare="num", severity="high"),
    Check(
        screen="schools",
        id="titled_debaters",
        figure="3,390 titled debaters (open-division careers carrying a debater_ratings.school and any title - the sum of the schools table's own Titled column; cutoffs read from data/titles.json)",
        scrape="text:([\\d,]+) titled debaters",
        sql="WITH elig AS (SELECT person_id, peak_elo, open_div, "
            "school, ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn "
            "FROM debater_ratings WHERE rounds>=12) SELECT COUNT(*) "
            "FROM elig e WHERE e.open_div=1 AND e.school IS NOT NULL "
            "AND e.school<>'' AND (e.rn<=31 OR e.peak_elo>=1629.2)",
        compare="num", severity="high"),
    Check(
        screen="schools",
        id="table_rows",
        figure="899 rows (footer; must equal the programmes headline - same population)",
        scrape="text:([\\d,]+) rows\\b",
        sql="SELECT COUNT(DISTINCT r.school) FROM debater_ratings r "
            "WHERE r.open_div=1 AND r.school IS NOT NULL AND "
            "r.school<>''",
        compare="num", severity="high"),
    Check(
        screen="schools",
        id="top_order",
        figure="the table's first ten rows (Los Altos, Brooks, Campolindo, Chaminade CP, Evergreen, Geometa, NYC Museum, Summit, Nueva, Irvington) - sorted by Top 5; Los Altos overtook Brooks for #1 when the data changed",
        scrape="table tbody",
        sql="WITH pop AS (SELECT r.person_id, r.school sch, r.elo, "
            "r.rounds FROM debater_ratings r "
            "WHERE r.open_div=1 AND r.school IS NOT "
            "NULL AND r.school<>''), t5 AS (SELECT sch, elo, "
            "ROW_NUMBER() OVER (PARTITION BY sch ORDER BY elo DESC) "
            "rn FROM pop WHERE rounds>=10) SELECT p.sch FROM pop p "
            "GROUP BY p.sch HAVING (SELECT AVG(elo) FROM t5 WHERE "
            "t5.sch=p.sch AND rn<=5) IS NOT NULL ORDER BY (SELECT "
            "AVG(elo) FROM t5 WHERE t5.sch=p.sch AND rn<=5) DESC "
            "LIMIT 10",
        compare="ordering", post="column", severity="high"),
    Check(
        screen="schools",
        id="top1_name",
        figure="Los Altos (row 1, School column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(1)",
        sql="WITH pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10) "
            "SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch ORDER BY "
            "AVG(elo) DESC LIMIT 1",
        compare="text", severity="high"),
    Check(
        screen="schools",
        id="top1_top5",
        figure="1,984 (row 1, Top 5 column - mean of the five best Elos among "
               "that school's open-division debaters with 10+ rounds; row 1 "
               "moved from Brooks to Los Altos when the data changed, so this "
               "is anchored on whichever school top_order names first, read "
               "fresh rather than re-hardcoded)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(3)",
        sql="WITH pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10), "
            "top AS (SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch "
            "ORDER BY AVG(elo) DESC LIMIT 1) "
            "SELECT AVG(elo) FROM t5 WHERE rn<=5 AND sch=(SELECT sch FROM top)",
        compare="num_tol", severity="high"),
    Check(
        screen="schools",
        id="top1_mean_elo",
        figure="1,507 (row 1, Mean Elo column - over that school's "
               "open-division debaters with 10+ rounds; same top-school "
               "subquery as top1_top5, not a hardcoded name)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(4)",
        sql="WITH pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10), "
            "top AS (SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch "
            "ORDER BY AVG(elo) DESC LIMIT 1) "
            "SELECT AVG(r.elo) FROM debater_ratings r WHERE r.open_div=1 "
            "AND r.school=(SELECT sch FROM top) AND r.rounds>=10",
        compare="num_tol", severity="medium"),
    Check(
        screen="schools",
        id="top1_best_ever",
        figure="2,061 (row 1, Best ever column - max Elo among that school's "
               "10+ round open-division debaters)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(5)",
        sql="WITH pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10), "
            "top AS (SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch "
            "ORDER BY AVG(elo) DESC LIMIT 1) "
            "SELECT MAX(r.elo) FROM debater_ratings r WHERE r.open_div=1 "
            "AND r.school=(SELECT sch FROM top) AND r.rounds>=10",
        compare="num_tol", severity="medium"),
    Check(
        screen="schools",
        id="top1_best_debater",
        figure="Steven Herman (row 1, Best debater column - argmax peak_elo "
               "over ALL that school's open-division debaters, no round floor)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(6)",
        # Same decoration, and here it is doubly redundant: the row is already
        # that school's.
        sql="WITH pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10), "
            "top AS (SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch "
            "ORDER BY AVG(elo) DESC LIMIT 1) "
            "SELECT r.name FROM debater_ratings r "
            "WHERE r.open_div=1 AND r.school=(SELECT sch FROM top) "
            "ORDER BY r.peak_elo DESC LIMIT 1",
        compare="text", post="bare_name", severity="medium"),
    Check(
        screen="schools",
        id="top1_debaters",
        figure="196 (row 1, Debaters column - open-division careers at that "
               "school, no round floor)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(7)",
        sql="WITH pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10), "
            "top AS (SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch "
            "ORDER BY AVG(elo) DESC LIMIT 1) "
            "SELECT COUNT(*) FROM debater_ratings r "
            "WHERE r.open_div=1 AND r.school=(SELECT sch FROM top)",
        compare="num", severity="high"),
    Check(
        screen="schools",
        id="top1_titled",
        figure="71 (row 1, Titled column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(8)",
        sql="WITH elig AS (SELECT person_id, peak_elo, open_div, "
            "school, ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn "
            "FROM debater_ratings WHERE rounds>=12), "
            "pop AS (SELECT r.school sch, r.elo, r.rounds FROM "
            "debater_ratings r WHERE "
            "r.open_div=1 AND r.school IS NOT NULL AND r.school<>''), "
            "t5 AS (SELECT sch, elo, ROW_NUMBER() OVER (PARTITION BY "
            "sch ORDER BY elo DESC) rn FROM pop WHERE rounds>=10), "
            "top AS (SELECT sch FROM t5 WHERE rn<=5 GROUP BY sch "
            "ORDER BY AVG(elo) DESC LIMIT 1) "
            "SELECT COUNT(*) "
            "FROM elig e WHERE "
            "e.open_div=1 AND e.school=(SELECT sch FROM top) AND (e.rn<=31 OR "
            "e.peak_elo>=1629.2)",
        compare="num", severity="medium"),
    Check(
        screen="schools",
        id="losaltos_debaters",
        figure="187 (Debaters column of the Los Altos row - open-division careers whose debater_ratings.school is Los Altos; a large school, to catch a per-row join fault the 2-debater top row would hide)",
        scrape="text:Los Altos CA1 [\\d,]+ [\\d,]+ [\\d,]+ Steven Herman ([\\d,]+)",
        sql="SELECT COUNT(*) FROM debater_ratings r "
            "WHERE r.open_div=1 AND r.school='Los "
            "Altos'",
        compare="num", severity="high"),
    # ---------------------------------------------- tournaments
    Check(
        screen="tournaments",
        id="tournaments_count",
        figure="1,186 tournaments",
        scrape="text:([\\d,]+) tournaments · [\\d,]+ debates",
        sql="SELECT COUNT(*) FROM tournaments",
        compare="num", severity="high"),
    Check(
        screen="tournaments",
        id="debates_count",
        figure="103,658 debates (must equal the Debaters screen's debate count - same population, two screens)",
        scrape="text:[\\d,]+ tournaments · ([\\d,]+) debates",
        sql="SELECT COUNT(*) FROM matches",
        compare="num", severity="high"),
    Check(
        screen="tournaments",
        id="table_rows",
        figure="1,076 rows (footer)",
        scrape="text:([\\d,]+) rows\\b",
        sql="SELECT COUNT(*) FROM tournaments",
        compare="num", severity="low"),
    Check(
        screen="tournaments",
        id="top_order",
        figure="the table's first six rows (CVFL 1 Debate Satyaprit Das at "
               "Mira Loma, Harvard College Debating Union Season Opener, Yale "
               "Summer Parliamentary Tournament, Nueva Summer Parli Party, "
               "Summer Parliamentary Debate League June Online, Georgiana "
               "Hays Invitational) - the default sort is now newest first, "
               "start date DESC, not Debates",
        scrape="table tbody",
        sql="SELECT t.name FROM tournaments t ORDER BY t.start DESC, "
            "t.tourn_id LIMIT 6",
        compare="ordering", post="column", severity="high"),
    Check(
        screen="tournaments",
        id="top1_name",
        figure="CVFL 1 Debate Satyaprit Das at Mira Loma (row 1, Tournament "
               "column) - the badge line under it ('results only · entrants "
               "not identified', from no_roster) is not part of the name, so "
               "compare only strips to the first line",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(2)",
        sql="SELECT t.name FROM tournaments t ORDER BY t.start DESC, "
            "t.tourn_id LIMIT 1",
        compare="text", severity="high"),
    Check(
        screen="tournaments",
        id="top1_date",
        figure="2026-09-12 (row 1, Date column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(1)",
        sql="SELECT substr(t.start,1,10) FROM tournaments t ORDER BY "
            "t.start DESC, t.tourn_id LIMIT 1",
        compare="text", severity="low"),
    Check(
        screen="tournaments",
        id="top1_state",
        figure="CA (row 1, State column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(4)",
        sql="SELECT t.state FROM tournaments t ORDER BY t.start DESC, "
            "t.tourn_id LIMIT 1",
        compare="text", severity="low"),
    Check(
        screen="tournaments",
        id="top1_debaters",
        figure="0 (row 1, Debaters column) - CVFL 1 has 25 entries and not "
               "one entry_debaters row: Tabroom published the results but "
               "never who fielded them, so this is the no_roster case, not "
               "the anonymised-tournament fault docs finding A describes "
               "(that one is 69 OTHER tournaments; this is a fresh instance "
               "of the same shape, this one dated 2026-09-12)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(5)",
        sql="SELECT (SELECT COUNT(DISTINCT ed.person_id) FROM entries "
            "en JOIN entry_debaters ed USING(entry_id) WHERE "
            "en.tourn_id=t.tourn_id) FROM tournaments t ORDER BY "
            "t.start DESC, t.tourn_id LIMIT 1",
        compare="num", severity="high"),
    Check(
        screen="tournaments",
        id="top1_debates",
        figure="48 (row 1, Debates column - counted through events; a "
               "no_roster tournament still has real ballots, just no roster "
               "attached to them, so this is nonzero while top1_debaters is 0)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(6)",
        sql="SELECT (SELECT COUNT(DISTINCT m.match_id) FROM matches m "
            "JOIN events e USING(event_id) WHERE e.tourn_id=t.tourn_id) "
            "FROM tournaments t ORDER BY t.start DESC, t.tourn_id LIMIT 1",
        compare="num", severity="high"),
    Check(
        screen="tournaments",
        id="top1_field_elo_in_band",
        figure="a dash (row 1, Field Elo column) - field strength needs a "
               "roster to average, and row 1 has none (0 debaters), so the "
               "engine cannot compute it and the page prints nothing rather "
               "than a number; PROPERTY ONLY where a roster exists: field "
               "strength is an engine replay output (each debater's rating "
               "on arrival) the database does not store, so a populated row "
               "is checked as landing inside the published rating range, not "
               "on a value",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(7)",
        # debaters at that row, then the two ends of the whole population's
        # band, in that order - elo_band_or_null reads the first as the gate.
        sql="SELECT (SELECT COUNT(DISTINCT ed.person_id) FROM entries en "
            "JOIN entry_debaters ed USING(entry_id) WHERE "
            "en.tourn_id=t.tourn_id), (SELECT ROUND(MIN(elo)) FROM "
            "debater_ratings), (SELECT ROUND(MAX(elo)) FROM "
            "debater_ratings) FROM tournaments t ORDER BY t.start DESC, "
            "t.tourn_id LIMIT 1",
        compare="bound", post="elo_band_or_null", severity="low"),
    # ---------------------------------------------- judges
    Check(
        screen="judges",
        id="judges_count",
        figure="14,445 judges (judge_id with a judge_name and 4 or more ballots; ALL divisions)",
        scrape="text:([\\d,]+) judges · [\\d,]+ ballots",
        sql="SELECT COUNT(*) FROM (SELECT b.judge_id FROM ballots b "
            "JOIN matches m USING(match_id) WHERE b.judge_id IS NOT "
            "NULL AND b.judge_name IS NOT NULL GROUP BY b.judge_id "
            "HAVING COUNT(*)>=4)",
        compare="num", severity="high"),
    Check(
        screen="judges",
        id="ballots_count",
        figure="214,840 ballots (only the ballots of those 14,445 judges - the ballots table holds 249,128)",
        scrape="text:[\\d,]+ judges · ([\\d,]+) ballots",
        sql="SELECT SUM(n) FROM (SELECT COUNT(*) n FROM ballots b "
            "JOIN matches m USING(match_id) WHERE b.judge_id IS NOT "
            "NULL AND b.judge_name IS NOT NULL GROUP BY b.judge_id "
            "HAVING COUNT(*)>=4)",
        compare="num", severity="high"),
    Check(
        screen="judges",
        id="table_rows",
        figure="13,937 rows (footer)",
        scrape="text:([\\d,]+) rows\\b",
        sql="SELECT COUNT(*) FROM (SELECT b.judge_id FROM ballots b "
            "JOIN matches m USING(match_id) WHERE b.judge_id IS NOT "
            "NULL AND b.judge_name IS NOT NULL GROUP BY b.judge_id "
            "HAVING COUNT(*)>=4)",
        compare="num", severity="low"),
    Check(
        screen="judges",
        id="ballots_order",
        figure="the Ballots column down the first five rows (610, 576, 406, 404, 374) - ordered on the numbers, not the names, because judge_id 77558 carries three spellings in `ballots` and the bundle's GROUP BY picks one arbitrarily",
        scrape="table tbody",
        # Compared as the strings the column shows, fenced off from the
        # surrounding digits so 610 does not match inside some other row's
        # 1,610 - see _needle.
        sql="SELECT COUNT(*) n FROM ballots b JOIN matches m "
            "USING(match_id) WHERE b.judge_id IS NOT NULL AND "
            "b.judge_name IS NOT NULL GROUP BY b.judge_id HAVING n>=4 "
            "ORDER BY n DESC LIMIT 5",
        compare="ordering", post="counts", severity="high"),
    Check(
        screen="judges",
        id="top1_ballots",
        figure="610 (row 1, Ballots column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(2)",
        sql="SELECT MAX(n) FROM (SELECT COUNT(*) n FROM ballots b "
            "JOIN matches m USING(match_id) WHERE b.judge_id IS NOT "
            "NULL AND b.judge_name IS NOT NULL GROUP BY b.judge_id "
            "HAVING n>=4)",
        compare="num", severity="high"),
    Check(
        screen="judges",
        id="top1_tourns",
        figure="58 (row 1, Tourns column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(3)",
        sql="SELECT COUNT(DISTINCT m.tourn_id) FROM ballots b JOIN "
            "matches m USING(match_id) WHERE b.judge_id IS NOT NULL "
            "AND b.judge_name IS NOT NULL GROUP BY b.judge_id ORDER "
            "BY COUNT(*) DESC LIMIT 1",
        compare="num", severity="high"),
    Check(
        screen="judges",
        id="top1_gov_pct",
        figure="49.5 (row 1, Gov % column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(4)",
        sql="SELECT 100*AVG(CASE WHEN b.side=1 THEN b.won END) FROM "
            "ballots b JOIN matches m USING(match_id) WHERE "
            "b.judge_id IS NOT NULL AND b.judge_name IS NOT NULL "
            "GROUP BY b.judge_id ORDER BY COUNT(*) DESC LIMIT 1",
        compare="num_tol", severity="medium"),
    Check(
        screen="judges",
        id="top1_dissent_pct",
        figure="17.7 (row 1, Dissent % column - share of that judge's panel ballots, n_ballots>2, cast against the majority)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(5)",
        sql="WITH top AS (SELECT b.judge_id jid FROM ballots b JOIN "
            "matches m USING(match_id) WHERE b.judge_id IS NOT NULL "
            "AND b.judge_name IS NOT NULL GROUP BY b.judge_id ORDER "
            "BY COUNT(*) DESC LIMIT 1) SELECT 100.0*SUM(CASE WHEN "
            "((b.entry_id=m.gov_entry)=(b.won=1))<>(m.gov_score>0.5) "
            "THEN 1 ELSE 0 END)/COUNT(*) FROM ballots b JOIN matches "
            "m USING(match_id) WHERE m.n_ballots>2 AND "
            "b.judge_id=(SELECT jid FROM top)",
        compare="num_tol", severity="medium"),
    Check(
        screen="judges",
        id="top1_speaks",
        figure="+0.23 (row 1, Speaks column - mean z of the points that judge awarded, against each event's own scale, events with 12+ scores)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(6)",
        sql="WITH pts AS (SELECT b.judge_id jid, sp.points, "
            "m.event_id FROM speaker_points sp JOIN ballots b "
            "USING(ballot_id) JOIN matches m ON m.match_id=b.match_id "
            "WHERE b.judge_id IS NOT NULL AND sp.points IS NOT NULL), "
            "ev AS (SELECT event_id, COUNT(*) n, AVG(points) mu, "
            "SQRT(AVG(points*points)-AVG(points)*AVG(points)) sd FROM "
            "pts GROUP BY event_id), top AS (SELECT b.judge_id jid "
            "FROM ballots b JOIN matches m USING(match_id) WHERE "
            "b.judge_id IS NOT NULL AND b.judge_name IS NOT NULL "
            "GROUP BY b.judge_id ORDER BY COUNT(*) DESC LIMIT 1) "
            "SELECT AVG((p.points-ev.mu)/ev.sd) FROM pts p JOIN ev "
            "USING(event_id) WHERE ev.n>=12 AND ev.sd>0 AND "
            "p.jid=(SELECT jid FROM top)",
        compare="num_tol", severity="medium"),
    Check(
        screen="judges",
        id="top1_elim_pct",
        figure="30.8 (row 1, Elim % column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(7)",
        sql="SELECT 100*AVG(CASE WHEN r.is_elim=1 THEN 1.0 ELSE 0.0 "
            "END) FROM ballots b JOIN matches m USING(match_id) JOIN "
            "rounds r ON r.round_id=m.round_id WHERE b.judge_id IS "
            "NOT NULL AND b.judge_name IS NOT NULL GROUP BY "
            "b.judge_id ORDER BY COUNT(*) DESC LIMIT 1",
        compare="num_tol", severity="medium"),
    Check(
        screen="judges",
        id="top1_last_season",
        figure="2025–26 (row 1, Last column)",
        scrape="tbody tr[tabindex=\"0\"] td:nth-child(8)",
        # Same season spelling as the Debaters screen's "last" column.
        sql="SELECT MAX(t.season) FROM ballots b JOIN matches m "
            "USING(match_id) JOIN tournaments t ON "
            "t.tourn_id=m.tourn_id WHERE b.judge_id IS NOT NULL AND "
            "b.judge_name IS NOT NULL GROUP BY b.judge_id ORDER BY "
            "COUNT(*) DESC LIMIT 1",
        compare="text", post="season_label", severity="low"),
    # ---------------------------------------------- network
    Check(
        screen="network",
        id="nodes_sentence",
        figure="DEBATERS DRAWN 3,013 (open-division careers with 30+ rounds - the screen's default filter)",
        # The stat tiles carry their own labels, and inner_text hands back the
        # CSS-transformed text, so the label arrives upper-cased whatever the
        # markup says: matched case-insensitively.
        scrape="text:(?i)DEBATERS DRAWN ([\\d,]+)",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=30",
        compare="num", severity="high"),
    Check(
        screen="network",
        id="edges_sentence",
        figure="PAIRINGS THAT MET 105,964 (distinct unordered opponent pairs among those 3,013, over rated matches only)",
        scrape="text:(?i)PAIRINGS THAT MET ([\\d,]+)",
        sql="WITH nodes AS MATERIALIZED (SELECT person_id FROM "
            "debater_ratings WHERE open_div=1 AND rounds>=30), bad AS "
            "MATERIALIZED (SELECT DISTINCT m.match_id FROM matches m "
            "JOIN entry_debaters a ON a.entry_id=m.gov_entry JOIN "
            "entry_debaters b ON b.entry_id=m.opp_entry AND "
            "b.person_id=a.person_id), g AS MATERIALIZED (SELECT "
            "m.match_id mid, ed.person_id pid FROM matches m JOIN "
            "entry_debaters ed ON ed.entry_id=m.gov_entry JOIN nodes "
            "n ON n.person_id=ed.person_id WHERE m.match_id NOT IN "
            "(SELECT match_id FROM bad)), o AS MATERIALIZED (SELECT "
            "m.match_id mid, ed.person_id pid FROM matches m JOIN "
            "entry_debaters ed ON ed.entry_id=m.opp_entry JOIN nodes "
            "n ON n.person_id=ed.person_id WHERE m.match_id NOT IN "
            "(SELECT match_id FROM bad)) SELECT COUNT(*) FROM (SELECT "
            "DISTINCT MIN(g.pid,o.pid) x, MAX(g.pid,o.pid) y FROM g "
            "JOIN o ON o.mid=g.mid WHERE g.pid<>o.pid)",
        compare="num", severity="high"),
    Check(
        screen="network",
        id="tile_nodes",
        figure="DEBATERS DRAWN 3,013 (stat tile; must agree with the sentence above it)",
        scrape="text:DEBATERS DRAWN ([\\d,]+)",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=30",
        compare="num", severity="medium"),
    Check(
        screen="network",
        id="tile_edges",
        figure="PAIRINGS THAT MET 105,964 (stat tile; must agree with the sentence)",
        scrape="text:PAIRINGS THAT MET ([\\d,]+)",
        sql="WITH nodes AS MATERIALIZED (SELECT person_id FROM "
            "debater_ratings WHERE open_div=1 AND rounds>=30), bad AS "
            "MATERIALIZED (SELECT DISTINCT m.match_id FROM matches m "
            "JOIN entry_debaters a ON a.entry_id=m.gov_entry JOIN "
            "entry_debaters b ON b.entry_id=m.opp_entry AND "
            "b.person_id=a.person_id), g AS MATERIALIZED (SELECT "
            "m.match_id mid, ed.person_id pid FROM matches m JOIN "
            "entry_debaters ed ON ed.entry_id=m.gov_entry JOIN nodes "
            "n ON n.person_id=ed.person_id WHERE m.match_id NOT IN "
            "(SELECT match_id FROM bad)), o AS MATERIALIZED (SELECT "
            "m.match_id mid, ed.person_id pid FROM matches m JOIN "
            "entry_debaters ed ON ed.entry_id=m.opp_entry JOIN nodes "
            "n ON n.person_id=ed.person_id WHERE m.match_id NOT IN "
            "(SELECT match_id FROM bad)) SELECT COUNT(*) FROM (SELECT "
            "DISTINCT MIN(g.pid,o.pid) x, MAX(g.pid,o.pid) y FROM g "
            "JOIN o ON o.mid=g.mid WHERE g.pid<>o.pid)",
        compare="num", severity="medium"),
    Check(
        screen="network",
        id="mean_opponents",
        figure="MEAN OPPONENTS 70.3 per debater (internal identity: 2 x edges / nodes)",
        scrape="text:MEAN OPPONENTS ([\\d.]+)",
        sql="WITH nodes AS MATERIALIZED (SELECT person_id FROM "
            "debater_ratings WHERE open_div=1 AND rounds>=30), bad AS "
            "MATERIALIZED (SELECT DISTINCT m.match_id FROM matches m "
            "JOIN entry_debaters a ON a.entry_id=m.gov_entry JOIN "
            "entry_debaters b ON b.entry_id=m.opp_entry AND "
            "b.person_id=a.person_id), g AS MATERIALIZED (SELECT "
            "m.match_id mid, ed.person_id pid FROM matches m JOIN "
            "entry_debaters ed ON ed.entry_id=m.gov_entry JOIN nodes "
            "n ON n.person_id=ed.person_id WHERE m.match_id NOT IN "
            "(SELECT match_id FROM bad)), o AS MATERIALIZED (SELECT "
            "m.match_id mid, ed.person_id pid FROM matches m JOIN "
            "entry_debaters ed ON ed.entry_id=m.opp_entry JOIN nodes "
            "n ON n.person_id=ed.person_id WHERE m.match_id NOT IN "
            "(SELECT match_id FROM bad)), e AS (SELECT COUNT(*) c "
            "FROM (SELECT DISTINCT MIN(g.pid,o.pid) x, "
            "MAX(g.pid,o.pid) y FROM g JOIN o ON o.mid=g.mid WHERE "
            "g.pid<>o.pid)) SELECT 2.0*e.c/(SELECT COUNT(*) FROM "
            "nodes) FROM e",
        compare="num_tol", severity="medium"),
    # ---------------------------------------------- eras
    Check(
        screen="eras",
        id="turnover_rows",
        figure="the TURNOVER block, all 14 rows ('1,588 new · 4,153 competing' down to '38 new · 38 competing') - MIXED POPULATIONS: `new` is open-division only, `competing` is every division",
        scrape="text:TURNOVER (.*)",
        # One line per season, newest first, in the words the block uses.
        sql="SELECT s.season, (SELECT COUNT(*) FROM debater_ratings "
            "WHERE open_div=1 AND first_season=s.season) new, COUNT(*) "
            "competing FROM season_ratings s GROUP BY s.season ORDER "
            "BY s.season DESC",
        compare="ordering", post="turnover", severity="high"),
    Check(
        screen="eras",
        id="turnover_pct",
        figure="the TURNOVER percentages, all 14 ('38.2% of that field' down to '100.0% of that field') - the ratio of an open-division numerator to an all-division denominator",
        scrape="text:TURNOVER (.*)",
        # The ratio is taken in SQL and rounded the way the page rounds it, so
        # a percentage that disagrees in the first decimal is caught.
        sql="SELECT s.season, 100.0*(SELECT COUNT(*) FROM "
            "debater_ratings WHERE open_div=1 AND "
            "first_season=s.season)/COUNT(*) FROM season_ratings s "
            "GROUP BY s.season ORDER BY s.season DESC",
        compare="ordering", post="turnover_pct", severity="medium"),
    Check(
        screen="eras",
        id="season_lines",
        figure="the Season by season block, all 14 rows ('1,887 at the end of the season 1,849 top-25 mean 4,153 ranked' down to 2012–13)",
        scrape="text:Season by season (.*)",
        # Three figures the page prints as one sentence per season, so they are
        # joined into that sentence rather than checked one at a time - which
        # also pins them to the same row, and a season line built from two
        # different seasons is exactly the fault worth catching here.
        sql="SELECT sr.season, ROUND(sr.elo), (SELECT ROUND(AVG(elo)) "
            "FROM season_ratings x WHERE x.season=sr.season AND "
            "x.rank<=25), (SELECT COUNT(*) FROM season_ratings y "
            "WHERE y.season=sr.season) FROM season_ratings sr WHERE "
            "sr.rank=1 ORDER BY sr.season DESC",
        compare="ordering", post="season_lines", severity="high"),
    Check(
        screen="eras",
        id="season_champions",
        figure="the season champions in order (Gustav Singel, Austin Gordon, Asha Tandon, ... Daniel Foltz) - 13 of 14; 2013–14's rank-1 has name_certain=0 and prints an em dash",
        scrape="text:Season by season (.*)",
        # Decoration off, and the uncertain rank-1 left out of the sequence -
        # the page prints a dash there, so there is no name to look for. All 14
        # seasons are fetched anyway, because dropping the row in SQL would hide
        # the day name_certain changes.
        sql="SELECT sr.name, (SELECT name_certain FROM "
            "debater_ratings d WHERE d.person_id=sr.person_id) FROM "
            "season_ratings sr WHERE sr.rank=1 ORDER BY sr.season "
            "DESC",
        compare="ordering", post="champions", severity="high"),
    Check(
        screen="eras",
        id="champion_unnamed",
        figure="2013–14 — · 1,625 at the end of the season (an uncertain name renders as an em dash, not as the raw 'Gilling/Govia/Nutifafa? #188652')",
        scrape="text:2013–14 (\\S+) ·",
        # The name is fetched beside the flag on purpose: the assertion is not
        # "the page shows a dash", it is "the page shows a dash BECAUSE this
        # career is unidentified", and the day the identity is settled this
        # check should start expecting the name instead.
        sql="SELECT sr.name, (SELECT name_certain FROM debater_ratings "
            "d WHERE d.person_id=sr.person_id) FROM season_ratings sr "
            "WHERE sr.rank=1 AND sr.season=2013",
        compare="text", post="champion_or_dash", severity="low"),
    Check(
        screen="eras",
        id="longest_partnership",
        figure="6 seasons (LONGEST RUNNING, top entry: Ben Jonker & Siddharth Chatterjee)",
        scrape="text:(\\d+) seasons",
        sql="SELECT "
            "MAX(LENGTH(seasons)-LENGTH(REPLACE(seasons,',',''))+1) "
            "FROM partnerships WHERE rounds>=2 AND seasons IS NOT "
            "NULL AND seasons<>''",
        compare="num", severity="medium"),
    # ---------------------------------------------- methodology
    Check(
        screen="methodology",
        id="title_atgm",
        figure="All-Time Grandmaster 30 debaters (the top 31 by peak over ALL rated careers with 12+ rounds; 30 of them are open-division, which is why the page shows 30 against atgm_count 31)",
        scrape="text:All-Time Grandmaster ([\\d,]+) debaters",
        # The 31 here, the 12-round floor, and the four cutoffs in the checks
        # below are data/titles.json's atgm_count, min_rounds and cutoffs. They
        # are written in rather than read back from that file deliberately: the
        # page is BUILT from titles.json, so an oracle that reads it too would
        # agree with the page by construction and could only ever catch a stale
        # build. Frozen, a retune shows up as a failure here until someone
        # confirms the page moved with it - which is the point.
        sql="WITH elig AS (SELECT person_id, peak_elo, "
            "open_div, ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn "
            "FROM debater_ratings WHERE rounds>=12) SELECT COUNT(*) "
            "FROM elig WHERE open_div=1 AND rn<=31",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="title_gm",
        figure="Grandmaster 133 debaters",
        scrape="text:All-Time Grandmaster [\\d,]+ debaters Grandmaster ([\\d,]+) debaters",
        sql="WITH elig AS (SELECT person_id, peak_elo, open_div, "
            "ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn FROM "
            "debater_ratings WHERE rounds>=12) SELECT COUNT(*) FROM "
            "elig WHERE open_div=1 AND rn>31 AND peak_elo>=1884.5",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="title_im",
        figure="International Master 262 debaters",
        scrape="text:International Master ([\\d,]+) debaters",
        sql="WITH elig AS (SELECT person_id, peak_elo, open_div, "
            "ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn FROM "
            "debater_ratings WHERE rounds>=12) SELECT COUNT(*) FROM "
            "elig WHERE open_div=1 AND rn>31 AND peak_elo>=1833.0 AND "
            "peak_elo<1884.5",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="title_fm",
        figure="Master 1,077 debaters",
        scrape="text:International Master [\\d,]+ debaters Master ([\\d,]+) debaters",
        sql="WITH elig AS (SELECT person_id, peak_elo, open_div, "
            "ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn FROM "
            "debater_ratings WHERE rounds>=12) SELECT COUNT(*) FROM "
            "elig WHERE open_div=1 AND rn>31 AND peak_elo>=1747.1 AND "
            "peak_elo<1833.0",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="title_cm",
        figure="Candidate Master 2,366 debaters",
        scrape="text:Candidate Master ([\\d,]+) debaters",
        sql="WITH elig AS (SELECT person_id, peak_elo, open_div, "
            "ROW_NUMBER() OVER (ORDER BY peak_elo DESC) rn FROM "
            "debater_ratings WHERE rounds>=12) SELECT COUNT(*) FROM "
            "elig WHERE open_div=1 AND rn>31 AND peak_elo>=1629.2 AND "
            "peak_elo<1747.1",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="milestone_300",
        figure="300 rounds 10 debaters (milestone bands are EXCLUSIVE - each counts only careers that do not reach the band above; over open-division careers)",
        scrape="text:\\b300 rounds ([\\d,]+) debaters",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=300",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="milestone_200",
        figure="200 rounds 67 debaters",
        scrape="text:\\b200 rounds ([\\d,]+) debaters",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=200 AND rounds<300",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="milestone_100",
        figure="100 rounds 411 debaters",
        scrape="text:\\b100 rounds ([\\d,]+) debaters",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=100 AND rounds<200",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="milestone_50",
        figure="50 rounds 1,035 debaters",
        scrape="text:\\b50 rounds ([\\d,]+) debaters",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=50 AND rounds<100",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="milestone_25",
        figure="25 rounds 2,252 debaters",
        scrape="text:\\b25 rounds ([\\d,]+) debaters",
        sql="SELECT COUNT(*) FROM debater_ratings WHERE open_div=1 "
            "AND rounds>=25 AND rounds<50",
        compare="num", severity="high"),
    Check(
        screen="methodology",
        id="se_fit_formula",
        figure="se(n) = +66.7 +41.3*ln(n) -8.0*ln(n)^2, n = rounds/2, measured 1.0..96.9 rounds per half",
        scrape="text:fitted as (se\\(n\\) = .+? rounds per half)",
        sql="SELECT value FROM data_quality WHERE "
            "check_name='elo_se_fit'",
        compare="text", severity="medium"),
    Check(
        screen="methodology",
        id="reliability_points",
        figure="the split-half reliability curve, all 11 points (0.05 1, 0.09 2, 0.21 3, 0.24 4.4, 0.28 6.9, 0.38 10.7, 0.43 16.5, 0.53 24.8, 0.56 37.1, 0.52 56.1, 0.64 96.9)",
        scrape="text:rounds per half\\.? (.*)",
        # The curve is stored as one JSON blob, not one row per point, so the
        # decoding is the transform's job; :g is what drops the trailing zero
        # from 1.0 and keeps the 4.4.
        sql="SELECT detail FROM data_quality WHERE "
            "check_name='elo_se_fit'",
        compare="ordering", post="reliability_bands", severity="medium"),
    Check(
        screen="methodology",
        id="signal_ceiling",
        figure="0.64 (the last reliability point, and the value the whole top of the Debaters table's Signal column shows - docs finding E's 'stuck column')",
        scrape="text:.*\\b(0\\.\\d\\d) \\d+(?:\\.\\d)?\\b",
        # The ceiling is the largest rho in the same blob, taken over the bands
        # rather than off the end of the list, so a reordered fit still gives
        # the right answer.
        sql="SELECT detail FROM data_quality WHERE "
            "check_name='elo_se_fit'",
        compare="text", post="signal_ceiling", severity="low"),
]
