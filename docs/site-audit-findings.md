# Site audit — what was wrong, what is fixed, what is still open

Written while wiring the verification harness (`tools/site_probe.py`,
`tools/verify_site.py`) against the built site. Every number here is reproducible
from `data/npdl.sqlite` or from `reports/site_probe.json`.

The order is by consequence, not by discovery.

---

## Fixed

### 1. "Extemporaneous Debate" was in the parliamentary database

**8,826 matches — 7.8% of the whole table — and the entirety of NSDA Nationals.**

`config.NON_FORMAT_RE` is the list of debate-adjacent events that must never be
swept into a format. It contained `extemp`. It was written as

```python
r"\b(congress|…|extemp|oratory|interp|…)\b"
```

and the closing `\b` applies to the whole group, so `extemp` only ever matched
the literal word "Extemp". Tabroom spells it **"Extemporaneous Debate"**, where
the boundary falls mid-word, so the pattern never fired. `congress` missed
"Congressional Debate" and `interp` missed "Interpretation" in exactly the same
way.

Nothing downstream caught it because `classify_format` still returned `None` for
these — not by rejecting them, but by failing to match any format afterwards.
The rejection list was dead code for its most common inputs, and a
tournament-context fallback at ingest time then admitted them.

Extemp Debate is a one-on-one speech event. Its entries are individuals, so they
never linked to a partnership, which is why the Tournaments screen showed

> National Speech and Debate Tournament · **0 debaters · 2,518 debates** · Field Elo — · Field top —

Fixed in `npdl_elo/config.py` (`extemp\w*`, `congress\w*`, `interp\w*`,
`orator\w*`, plus `mock\s*trial`, which was missing entirely). `spar` deliberately
keeps its `\b` so it cannot eat "Sparta".

Because a database ingested under older rules keeps whatever they let in, and
nothing revisited the decision, `publish.clean` now re-applies it on every run —
`_drop_non_format_events`, step 1d. It removes **only names the rules positively
reject**. An event called merely "Varsity", "Novice" or "Round Robin" does not
identify its own format and was classified from tournament context; those are
real parli rounds and they stay.

Effect: matches 112,578 → 103,658, tournaments 1,191 → 1,186. **Only 114 of the
8,920 removed matches were rated** (16 person links across 3,765 entries), so
this corrects the published counts rather than the ratings.

Pinned by `tests/test_formats.py::test_the_longer_spelling_is_rejected_too`.

### 2. Two-letter entry codes were being read as real schools

Tournaments that anonymise their field — CHSSA State, the GGSA and CFL series,
Yale — put the entry code in the school field, so the Debaters table showed
schools called `AN` (96 debaters), `AG` (88), `AB` (86). **135 distinct codes,
2,210 debaters**, running `AA..AZ`, `BA..BZ` and the bare single letters, which is
a generated sequence rather than anything a coach typed. Confirmed at the source:
those entries' codes read `"AD Lindemuth & Twomey"`.

They are quarantined rather than canonicalised, because a code is anonymous by
design and two tournaments' `AD` are two different schools.
`publish._quarantine_school_codes`, step 2a. The cut at ≤2 characters is safe:
the NPDL directory's shortest short name is three (BOW, CCA, GPA, OES).

### 3. …and `canonicalise` then attached them to real schools

Worse than cosmetic. `rankings.canonicalise` matched a raw string against any
canonical name **beginning with** it, so:

| typed | resolved to |
|---|---|
| `AG` | Aveson Global Leadership Academy |
| `AB` | Abraham Lincoln |
| `AR` | Archbishop Mitty |
| `AS` | Ashland |

and, in the other direction, the four-character canonical key `west` swallowed
**Westfield, Western Washington, West Sylvan, Westmoore and Westfield/Watkinson**
into West High School — 155 debaters filed under a school none of them attended.
The same fault put Berkeley Carroll into Berkeley High, Hunter Middle into Hunter
College High and Columbia Secondary into Columbia Grammar.

This reached `school_c`, the region shown on every profile, the schools table —
**and `identity.py`'s same-school test for merging duplicate accounts**, so it was
affecting identity resolution, not only display.

Rewritten so that an extension must begin at a word boundary, the canonical stem
must be ≥ 6 characters, and whatever the string adds past the stem must be
harmless — a role word (`Speech and Debate`, `Senior`, `Parliamentary`) or a
place name the directory itself carries in its parenthetical. That last part is
what keeps `Notre Dame San Jose` → "Notre Dame High School (San Jose)" while
rejecting `University HS, Irvine`, whose directory entry is `University (Fresno)`.

Truncations still resolve (`Cypres`, `Stuyve`, `Tualat`, `DeTol`) through a
separate branch with a 5-character floor, which is what excludes the codes.

### 4. Four pairs of different schools shared one comparison key

`_school_key` strips the parenthetical, so `Cleveland High School (CA)` and
`Cleveland High School (OR)` both keyed to `cleveland`, and `school_lookup` kept
whichever sorted first. Every bare "Cleveland" in the data was quietly assigned
to the Californian one, region included, and the Oregon spelling was then merged
into it. Same for Abraham Lincoln vs Lincoln, Saint Mary's vs St. Mary's, and
three Tafts.

The bare entries are genuinely both — 77 entries at Californian tournaments, 23
at Oregon ones — so no single answer is right. Ambiguous keys now resolve to
`None`, and a string that names its own state still resolves through a qualified
key (`cleveland@or`).

### 5. School variants were never merged

`_collapse_school_variants` folded punctuation and spacing only, so "Evergreen"
and "Evergreen Valley" stayed two schools. It now unions that rule with the NPDL
directory — two spellings that resolve to one record are one school — using a
union-find so the two rules compose instead of competing.

Distinct schools **1,642 → 1,362**, and `school` now equals `school_c` exactly.
The label is the league's own short name, except when that is a bare acronym:
"CCA" is a worse thing to print than the "Canyon Crest" 70 debaters register
under, so acronyms fall back to the most common spelling.

### 6. The rank column and the Elo column disagreed

The Debaters table is ordered by `rank_stat` (glicko-2 less three of its standard
deviations) but printed `elo`, so the site had **Sharon Yuan first on 2,001 and
Spencer Dembner second on 2,014**. `bundle.py` carries a comment saying exactly
this and shipping `rank_stat` to fix it — but the shipped `bundle.json` did not
contain the field, and `debater_ratings` had no `open_div` column, so
`bundle.build()` raised on every run.

Both were a missed migration, not a design problem: `_ensure_columns` already
adds `open_div`, it had simply never been run since the code changed. A
`publish` pass applied it (6,320 careers spent entirely in novice or JV, matching
the code comment) and the bundle now ships `rank_stat`. Verified: the Rating
column descends monotonically across all 19,256 rows while Elo does not.

### 7. A school panel's headcount disagreed with its own roster

Found by the entity pass, and the largest of these by reach: **171 of 1,156
school panels printed a headcount the list directly beneath it contradicted**,
and 13 printed a non-zero count above an entirely empty body — the CCA panel
said "70 debaters" and rendered nobody.

Two halves of the same fault. The page draws the header from the schools row and
the roster from the debaters rows filtered on `d.school === o.school`, and
`bundle.py` was keying those two on different strings: the schools table on the
NPDL directory's canonical name, the debaters rows on `debater_ratings.school`.
They agreed only where the directory happened to be the identity. All 70 of
CCA's people carry "Canyon Crest", so not one matched the row keyed "CCA"; and
551 debaters whose directory school is empty were dropped from a count while
staying in the roster.

Fixed by keying both on `debater_ratings.school` — which is what
`_collapse_school_variants` already canonicalises, so it is the right side to
keep, and it is what the page prints in the table. The directory survives as
`school_c` and as the region. 30 of 1,190 labels revert to the fuller spelling
people register under ("Francis Parker" over "Parker"), which is the same
preference §5 already made for acronyms.

`bundle._check_school_contract` now fails the build if the two ever diverge
again, because this is a property of the shipped artefact rather than of any one
function. Pinned by `tests/test_bundle.py`. After the fix: **0 of 1,190 rows
disagree**.

### 8. 83 schools were entry codes with the last surname chopped off

Ingest stores `entries.school` as the entry code minus its final token, so code
`"AK Hoang & Chen"` arrives as school `"AK Hoang &"`. Step 2b already nulls
anything holding a spaced ampersand, but that rule matched `'% & %'` — an
ampersand *with something after it* — and these end on one. So they went
straight through: **83 distinct values, 98 open-division careers**, filed under
"Oaks Christian Baird &", "SD Liu &", "Kefer &".

This is the residue of §2, one character short of a rule that already existed.
The catch-all now covers a trailing ampersand too, and the label-recovery branch
still gets first refusal, so "Oaks Christian Baird &" resolves to Oaks Christian
rather than being nulled. Pinned by
`tests/test_publish.py::test_a_truncated_entry_code_is_not_a_school`.

### 9. 1,908 debaters were never on this circuit at all

The rated pool was 50 separate populations wearing one leaderboard. Take the
who-played-whom graph and 23,511 of 25,419 people hang off a single component;
the other **1,908 sit in 49 islands that never met it**, and the large ones name
themselves from their own tournament lists:

| people | what it is |
|---:|---|
| 521 | Northeastern ProAms, UNC, Vassar — **college** parliamentary debate |
| 475 | KC Parliamentary Debate League, whole seasons of it |
| 239 | Eastview Invitational / Letterian State, a 2025 circuit of its own |
| 201 | Thomas S Foley Memorial, self-contained since 2017 |
| 45, 41 | an Urban Debate League day, and a NYC UDL club |
| 36 | SNFI Week 4 — a summer institute |

Some of them genuinely are parliamentary debate; that is not the point. A rating
summarises results against the field a debater actually faced, so a group that
plays only itself carries numbers on a scale nobody else shares, and printing
them in one table implies a comparison the data never made.

`publish._drop_disconnected_pockets`, step 3f. Their matches go with them —
every one has both sides inside the same island, so nothing in the retained pool
loses a round, and leaving them would have reproduced finding A. 3,236 matches
and 66 tournaments went; the pool is now a single connected component.

**"Nearly unconnected" was tested and deliberately not implemented.** Requiring
two meetings on an edge before it counts shatters the main pool too — the giant
component falls from 23,511 to 6,865, because most debaters never face the same
opponent twice — so the threshold cannot tell a weak link from an ordinary one.
Full disconnection is the only cut this graph supports.

---

## Open — noted, not fixed

### A. 71 tournaments still show "0 debaters" beside a full debate count

3,329 matches. It was 69 and 3,327 when this was written; the two it gained are
tournaments whose whole roster was the entry-code initialisms §9 removed, which
is the same fault arriving by a second route rather than a new one.

These are the **anonymised** tournaments from §2 — NUEVA PARLI
INVITATIONAL, CHSSA State, CFL SuperDebate. The rounds are real parliamentary
debate, but Tabroom never published the roster, so `entry_debaters` has no rows
and no person can be attached.

The data is right; the display is not. The Tournaments screen renders
"0 debaters · 177 debates" with Field Elo, Field top, Per debater and Field gap
all as em-dashes, which reads as a bug rather than as "the roster was not
published". **This needs an app change**, which is why it is here rather than
fixed: the screen should say the roster is unavailable.

### B. The headline counts describe two different populations

The Debaters screen prints

> 19,256 debaters · 14 seasons · 103,658 debates · 98,919 rated

The debater count is filtered to open division (`open_div = 1`); the debate
counts are not. A reader will divide one by the other. Either filter both or say
which is which.

### C. `--verify` cannot pass, and has not been able to for some time

`site/src/bundle-*.js` is the **scoped 12,388-debater / 399-tournament /
9-season** vintage the design was drawn against. `data/npdl.sqlite` is
**unscoped**: 19,256 rated debaters, 1,186 tournaments, 14 seasons. No school or
format edit adds five seasons — the check has been failing on vintage, not on
rules.

This is the same mismatch that makes the build refuse `bundle-riv.js` and
`bundle-circ.js`. Job 3 in `site/README.md` describes its blocker as round
identity; **round identity is the second blocker.** The first is that those two
files are a different dataset than the other three, so they cannot ship together
whatever the encoding work concludes.

`--verify` is a regression test on the *encoding rules*, and it can only run when
the input bundle is the same vintage as the snapshot. Worth saying so in
`site/README.md`, or regenerating the snapshot.

### D. Console error on three screens

`Unexpected duplicate view-transition-name: nav-surface` fires on Search, Judges
and Network. Two elements claim the same view-transition name — the command
palette surface and the nav pill. Cosmetic, but it is the only real console error
the site produces, and it will mask a future one.

(The boot-time flood of `<polyline> attribute points: Expected number, "{{ r.spark }}"`
is **structural and expected**: `boot()` re-fetches `index.html` and replaces the
template, and for one frame the raw placeholders sit in SVG attributes. See
`site/README.md` § "The one trap". The probe filters these; do not "fix" them.)

### E. Smaller things

- **Synergy prints two decimals** (`+258.00`) where every other rating on the
  site is an integer.
- **Signal saturates at 0.64.** It is a pure function of round count — 10 rounds
  → 0.253, 100 → 0.589, everything past ~140 → 0.640 — so the entire top of the
  table shows the same value. Correct, but it reads as a stuck column; a reader
  cannot tell it is a ceiling.
- **Schools table has 1,190 rows against 1,381 distinct school values** on
  debaters. Now verified, and the gap is exactly the open-division filter: the
  bundle's schools table is folded over the debaters rows, which `bundle.build`
  already restricts to `open_div=1`, so a school whose every rated career was
  spent in novice or JV gets no row. Containment is clean in the other
  direction — no shipped school is missing from `v_schools`.

### F. An exactly-named entity can be absent from the palette's results

The command palette returns a bounded list, and it ranks the debaters table
before the schools table and breaks ties on index position. So a school whose
name is a prefix of, or identical to, a person's name loses to the people:
typing "Cypress" opens Cypress Ohebsion, "Merced" opens Mercedes Ferris.
Measured over a 60-per-kind sample, **132 schools, 25 tournaments and 13
debaters were reachable but not first**, and the school "Ella" is not in the
returned list at all — every debater named Ella, plus the school "Ella Baker",
fills it first.

This is a ranking question rather than a bug, and it is the same tension
`SPAN = 12` in `docs/HANDOFF.md` §3 already records: prominence is a tiebreaker
on a string score, and a low-bonus kind must not be hijacked by a high-bonus
one. Worth a decision, not a patch — the honest options are to reserve a slot
per kind, or to score an exact whole-name match above any prefix match.

---

## How this was found

`tools/site_probe.py` drives the built site once and writes down what each of the
thirteen screens really renders — tables, headers, figures, drilldown panels,
console errors — into `reports/site_probe.json`. Selectors written by reading a
457 KB generated design document are guesswork; this makes them fact.

§§1–6 were visible in that probe output or one SQL query away from it, except §1,
which came from asking why a tournament could have debates and no debaters.

§§7–8 and finding F came from `tools/verify_site.py`, which is the probe turned
into an assertion: it re-derives every figure the site prints from the raw tables
and compares. Two passes — 78 screen-level checks in `tools/site_oracle.py`, and
an entity pass that samples debaters, schools, tournaments and judges, opens each
one's drilldown the way a reader would, and checks that panel against that row's
own SQL. The entity pass shards, and `tools/verify_site_fanout.sh` runs it across
32 headless browsers on a6000-box: **22,750 checks in under eight minutes**.

Almost everything it reported at first was wrong *about the verifier*, and that
is worth recording, because each one is a way a check can lie:

- a name is not a key — thirteen tournaments are called "Skyhawk Smackdown", and
  1,290 debaters share a bare name with someone else once the "(School)"
  decoration is off;
- SQLite groups under `BINARY`, so "NUEVA PARLI INVITATIONAL" and "Nueva Parli
  Invitational" both passed a uniqueness test the page's own folding would have
  caught;
- the judges table is virtualised, and Playwright's scroll-into-view recycles the
  `<tr>`, so a captured handle clicks a *different* judge — deterministically
  list index `2t − 24` for `t ≥ 25`;
- judge counts key on `judge_id`, not name: 363 ids carry more than one spelling,
  and id 32480 has 204 ballots as "Timothy Lewis" and 4 as "Tim Lewis";
- a 2% comparison tolerance is a blind spot rather than slack — it scored 610
  ballots against 612 as agreeing, and that 2-ballot gap *was* the symptom;
- and the site's own definitions have to be asserted, not assumed: `rounds`
  excludes rounds one side has nobody linked to, and the single match in the
  table where one person is entered on both sides.

The rule that fell out of it: **check the panel is the entity you asked for
before you believe its numbers.** The panel says who it is — its `aria-label` —
and reading that turns "wrong number" into "different entity", which is a much
easier thing to be right about.
