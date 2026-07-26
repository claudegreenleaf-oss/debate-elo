# The page's data and helpers

Everything in `tools/page/*.js` is concatenated into one `<script>` by
`tools/make_page.py`, in file order: `app.js`, `app2.js`, `app3.js`, `app4.js`,
`app5.js`, `app6.js`. Function declarations hoist across the whole bundle, so a
later file may call a function defined in an earlier one and vice versa — but a
`const`/`let` at top level in a later file is NOT available while an earlier
file's top-level code runs.

`tools/page/*.css` are concatenated in the same order.

No build step, no modules, no libraries — the page must stay a single
self-contained file that works offline.

## The bundle

`D` is the parsed bundle. Column-oriented tables are expanded into arrays of
objects by `expand()`; the expanded ones already exist as globals:

| global | what |
|---|---|
| `debaters` | every debater, all-time |
| `byId` | `Map(person_id -> debater)` |
| `teams` | partnerships |
| `schools` | schools |
| `tourns` | tournaments, **indexed by position** — round history references them by index |
| `judges` | judges |
| `seasonRanks` | per-season rank rows |
| `D.history` | `{ person_id: [round, round, ...] }` — see below |
| `D.seasons` | array of season start years, e.g. `[2017, ..., 2025]` |
| `D.titles` | `[[code, label], ...]` |
| `D.params` | fitted rating parameters |
| `D.notes` | tooltip text keyed by metric |

### debater fields

`person_id name school elo peak_elo glicko2 glicko2_rd rounds wins win_pct
first_season last_season seasons divisions name_certain z_adj_mean avg ballots
rank percentile title region school_c milestone perf sos form`

`school_c` is the canonical school name (use it, not `school`). `region` is the
NPDL region code (`CA1`, `NY`, `OR`, …) and may be `''`. `title` is a code into
`TITLE_LABEL`. `form` is a signed recent-trend number. `sos` is the mean rating
of opposition faced.

### partnership (`teams`) fields

`person_a person_b team school team_elo pair_elo pair_peak rounds wins win_pct
seasons synergy`

`team_elo` is the mean of the two members; `pair_elo` is the pair rated as its
own competitor; `synergy` is `pair_elo - team_elo`.

### tournament fields

`tourn_id name season date state events matches debaters field_elo field_top`

### a round in `D.history[pid]`

A flat array. **These indices are the contract:**

| i | meaning |
|---|---|
| 0 | index into `tourns` (`-1` if unknown) |
| 1 | round label, e.g. `"Round 3"`, `"Semifinals"` |
| 2 | `1` if an elimination round |
| 3 | side: `0` government, `1` opposition |
| 4 | score in `0..1` — fractional on a split panel |
| 5 | array of opponent `person_id`s |
| 6 | this debater's rating **before** the round |
| 7 | rating delta from the round |
| 8 | number of ballots |
| 9 | array of judge ids (only judges that have their own page) |
| 10 | mean opponent rating **as it stood that day** |

Rating after a round is `r[6] + r[7]`. A win is `r[4] > 0.5`.
Every round appears once in each participant's history, so iterating all of
`D.history` sees each meeting twice — halve counts, or skip when
`pid > opponent`.

Partner ids are NOT in the shipped history; use `teams` for partnerships.

## Helpers you should reuse rather than rewrite

**Formatting** — `esc(s)` HTML-escape (use on every interpolated string),
`short(name)` strips the ` (School)` suffix, `num(v)`, `int0(v)`, `dec1(v)`.

**People** — `nameCell(d)` name with title and milestone marks, `badge(code)`
title mark, `mileBadge(code)` longevity mark.

**Opening things** — `openDebater(pid)`, `openSchool(name)`, `openTourn(tid)`,
`openJudge(jid)`. To make a row clickable, put `data-open="d:<pid>"` (or
`s:<school>`, `t:<tid>`, `j:<jid>`) on it and call `wireOpens()` after writing
the HTML.

**Tables** — `table(hostId, getRowsFn, cols, opts)` builds a full sortable,
filterable, virtualised table into an element. `smallTable(rows, cols, openFn)`
returns HTML for a compact one. `expandable(rows, n, renderFn)` renders the
first `n` with a "show all" toggle. Read their definitions in `app2.js` /
`app3.js` before using.

**Charts** — `histogram(bins, labels, w, h)`, `seriesChart(series, colour,
label, w, h)`, `ratingChart(rows, w, h)` all return SVG strings.

**Ranking** — `ranked(value, rank, total)` renders a number with its rank
beneath, which the site does for every competitive figure.

**Season state** — `SEASON` is `'all'` or a season year as a string.
`currentDebaters()` returns the season-filtered, memoised debater list.
`activeIn(d, season)`, `seasonRankOf(pid, season)`.

**Head to head** — `h2h` is a `Map` keyed `` `${min(a,b)}|${max(a,b)}` `` to
`[meetings, wins_by_the_lower_id]`. `netRecord(a, b)` returns
`{n, w, l}` from `a`'s point of view.

**Search** — `searchAll(q, limit, kind)` returns `[{kind, o, score}]` over the
prebuilt index. `autocomplete(inputEl, acEl, pickFn)` wires a debater picker.

**Tooltips** — `tip(text)` returns the little `ⓘ` markup used beside metric
names. Tooltips must stay inside the viewport.

## House style

- Colour comes from CSS custom properties so the shuffle button works:
  `--accent`, `--accent2`, `--good`, `--bad`, `--ink`, `--muted`, `--line`,
  `--surface`, `--raised`, `--paper`, and `--h` / `--alt` / `--sat` for raw hues.
  Never hard-code a hue for anything that encodes a *rating* or an accent.
  A fixed palette IS correct for categorical data (region, community) — colour
  must follow the entity, and shuffling must not change what a colour means.
- Both themes must work. `netDark()` tells you which is active.
- Numbers keep one decimal place consistently (`170` renders as `170.0`).
- Table columns are fixed-width and text wraps; nothing overflows its box.
- Statistics that need a sample size must be gated on rounds and say so.
- No filler prose. Labels and numbers, not sentences explaining them.
- Keep it simple and maintainable — this is a hobby database, not a framework.

---

## New debater fields (data pass, job 3)

Added to `debater_ratings` and shipped in the `debaters` table. Expanded by
`expand()` like everything else, so reach them by name off a debater object.

| field | meaning |
|---|---|
| `sos` | Mean rating of the opposition faced, taken at the rating each opponent **carried into the round**. Populated for everyone with a round. |
| `elo_se` | Split-half standard error of `elo`, in rating points. **Rises** with experience — see below. |
| `elo_rel` | Split-half reliability at that round count, 0..1. The share of the rating that is signal. |
| `prelim_w` / `prelim_l` | Preliminary-round record. |
| `elim_w` / `elim_l` | Elimination-round record. |
| `best_break` | Deepest elimination round reached, as text: `final`, `semis`, `quarters`, `octos`, `double octos`, `triple octos`. `null` if they never broke. |
| `avg_n` | Ballots behind `avg` — **not** `ballots`. Use this as the n beside a speaker average. |
| `z_n` | Ballots behind `z_adj_mean`. Same reason. |

`counts.matches_rated` and `elo_se_fit` are new top-level bundle keys.

### Things worth knowing before you display these

**Wins are ballot share, not match counts.** `prelim_w + elim_w == wins` and
`prelim_w + prelim_l + elim_w + elim_l == rounds`, exactly. A 2-1 decision is
0.67 of a win to one side and 0.33 to the other, which is the same convention
`wins` and `win_pct` already used. So a record renders as `18.3–7.7`, not
`18–8`; round it for display if you like, but do not recompute it as integers,
because then it will not match `win_pct`.

**`best_break` is derived from how many rooms the round ran**, because Tabroom
labels elimination rounds with bare ordinals. Partial breaks round up: a
3-room round is `quarters`, a 7-room round is `octos`.

**`elo_se` is in rating points and it RISES with experience.** That is not a
bug and it must not be "corrected" in the UI. Measured by three disjoint random
half-splits of the whole match record: ~75 points at three career rounds, ~100
at forty-plus. An experienced debater's rating ranges over a far wider band,
while a newcomer's is pinned near the base rating and barely moves — so the
veteran's number is less *precise* in points even though more of it is real.

**`elo_rel` improves with experience — but not monotonically, and this is the
part everyone gets wrong.** It PEAKS around twenty rounds and falls away on
both sides. Measured, by rounds per half:

| rounds/half | 1 | 3 | 7 | 11 | 17 | 25 | 37 | 55 | 91 |
|---|---|---|---|---|---|---|---|---|---|
| `elo_rel` | 0.32 | 0.50 | 0.55 | 0.61 | **0.62** | 0.57 | 0.52 | 0.43 | 0.53 |

Do not assume it keeps climbing. A 250-round career's rating is *not* better
established than a 40-round one's — it is slightly less so.

**Why, and what the site therefore has to say.** Elo is an exponentially
weighted filter, not an average. With `k_final` at 32 the rating reflects
roughly a trailing window of rounds, so rounds beyond that window do not
accumulate into precision, and across four years the two halves are sampling a
genuinely moving quantity. It does not converge because it is not estimating a
fixed thing. That is by design — responsiveness is worth more here than a
convergence property the rating was never meant to have — but it means **`elo`
is current form over a trailing window, not a verdict on a career**, and the
page should say so wherever the number is presented as an all-time standing.

(Tested, not assumed: dropping `season_carry` to 0.90 and `k_final` to 12 lifts
the tail from 0.43 to 0.48 but never straightens the curve. Carry contributes;
the filter is the cause.)

So: use `elo_se` for a +/- printed beside a rating ("this number is good to
about +/-90"), and `elo_rel` for anything that ranks or gates on trust ("how
much of this is signal"). Do not write copy claiming a smaller `elo_se` means a
better-established debater — the opposite is closer to true. `elo_se_fit.points`
carries the full measured table (`rho`, `se`, `se_pop_scale`, `sd_bucket`,
`debaters` per bucket) if you want to show the working.

One caveat if you surface the curve: reliability is measured *within* a rounds
bucket, and thin records occupy a narrower rating range, which attenuates their
correlation. Correcting for that would raise their reliability, so the gap shown
between thin and thick records is, if anything, generous.

**`sos` changed meaning.** It used to average each opponent's *final* rating,
which read the future — a schedule looked hard because the people on it got
good later. It is now causal, and on the real database the two differ by 35
points on average. Anything cached client-side against the old number is stale.

**`counts.matches` is not what the ratings are built on.** 52,651 matches are in
the database; 50,357 have an identified roster on both sides. Byes and rounds
Tabroom never published an entry for are in neither a rating nor a record.
Show `matches_rated` wherever the number is presented as "rounds we rated".

**Round history now comes from the engine.** `D.history[pid][i][6]` (rating
before) and `[7]` (delta) used to be produced by a simplified second copy of
the rating arithmetic and missed the published rating by 33 points at the
median. They are now the engine's own numbers, so `r[6] + r[7]` on a debater's
last round equals their published `elo` exactly. Index `[10]`, the mean
opponent rating that day, is from the same source. The index contract is
unchanged.

**Season ranks skip numbers.** `season_ranks` is filtered to `rounds >= 3` but
`rank` is that debater's rank among *everyone* who competed that season. So a
season table reads 1, 2, 4, 7 — that is correct, not a bug, but label it
"season rank" rather than numbering the rows.

**`judge_hist` end bins are catch-alls.** Twelve bins of half a point centred on
24, but bin 0 absorbs everything from 15 to 22.5 and bin 11 everything from 29.5
to 30.5. Label the ends `≤22.5` and `≥29.5`, not with a single value.

### `elo_lcb` — the conservative ranking

`elo_lcb = elo − C/√rounds`, with `C` calibrated by weighted least squares
against the split-half curve. `data_quality.elo_lcb_c` (and the same value in
`elo_se_fit`) carries `C`, whether it was calibrated or chosen, and the R² of
the `C/√n` form against what was actually measured.

**This column is close to useless as a ranking instrument, and `C` stays at the
calibrated 153.** `C/√rounds` has an R² of **-27** against the measured curve —
it describes the data worse than a horizontal line, because the measured error
does not have that shape at all. At the calibrated `C` the all-time top 25
barely moves (12 sub-80-round debaters becomes 11). Label it "discounted for
record length" if you show it at all, never "lower bound" and never with a %
confidence.

**Prefer `elo - elo_se` for anything uncertainty-shaped.** That is a bound that
follows the measurement, and both fields are already in the bundle.


---

## The page's own layer (`app8.js`, `page8.css`)

Loaded last, so everything above is already defined when it runs. It wraps
rather than edits: `showTab`, `openDebater`, `openSchool`, `openTourn` and
`openJudge` are replaced with versions that also update the address bar, so no
call site has to remember to.

**Numbers.** `mnote(key, extra)` composes a full explanation of a metric —
`D.notes[key]` says what it is, `METRIC_UNITS[key]` (or `EXTRA_NOTES[key]`)
adds the units, the period and the method. `mtip(key, extra)` is that wrapped
in `tip()`. Use these, not `tip(D.notes.x)`: a note without units is half a
note. Table columns take the text in `c.h` and render the ⓘ themselves.

**Uncertainty.** `eloSE(d)` is `elo_se`, falling back to `glicko2_rd`.
`withSE(v, d)` renders a rating with its ±. `rankBand(d)` returns
`{best, worst, n}` — the places a debater would hold if their rating were one
standard error either way. `rankCell(d)` and `ratingStat(v, d, rank, total)`
are the two ways the page shows a standing without claiming false precision.
Never print a bare ordinal for a rating-derived rank.

**Records.** `prelimRec(d)`, `elimRec(d)`, `bestBreak(d)` prefer the bundle's
fields and otherwise fold the round history up themselves, so they work on an
older bundle. Sorting needs a number, so `decorateDebaters()` writes `_prelimw`,
`_elimw` and `_break` onto the row objects once per season; the debaters table
reads through `debaterRows()`, which keeps that fresh.

**Round labels.** `roundName(r)` turns the bare ordinal Tabroom ships into
`Round 3` or, for an elimination round, `Quarters` — worked out from how many
debaters were in that round at that tournament. `roundCell(r)` is that plus the
`elim` tag on the ones it could not name. Do not print `r[1]` directly.

**Routing.** The hash is `#tab=…&season=…&open=d:12345`. `writeRoute(patch)`
sets keys (null deletes), `applyRoute()` puts the page back. Anything that
changes what is on screen should go through one of the wrapped functions rather
than writing the hash itself.

**Tables** persist sort, direction, filter text and numeric ranges under
`store` key `tbl.<host id>`; pass `opts.id` if one element hosts two tables.

**Feedback** lives behind `FEEDBACK_TARGET` at the top of `app8.js` — one
constant, with a comment on swapping the GitHub-issue URL for a POST endpoint.

**The trajectory chains within a season, not across one.** `r[6] + r[7]` is the
rating after that round, and the next round in the same season starts exactly
there. At a season boundary the between-season regression moves the rating
*outside any round*, so `r[6]` of the first round of a new season will not equal
the previous round's end. Draw the line from `r[6]` per round; do **not** build a
trajectory by summing `r[7]` from a starting rating. It drifts twice over: by the
accumulated carry (largest single boundary on the current data is 130 points),
and by display rounding — `r[6]` ships as a whole number and `r[7]` to one
decimal, so `r[6] + r[7]` can sit up to 1.1 away from the next round's `r[6]`
(84 of 184k consecutive rounds do), and summing compounds that.
`tools/verify_numbers.py` asserts the within-season chaining to exactly that
rounding budget and reports the largest boundary jump.
