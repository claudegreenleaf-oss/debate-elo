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
| `elo_se` | Standard error of `elo`, measured by split-half. Rating units. |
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

**`elo_se` does not shrink the way you expect.** Measured over three random
half-splits of the whole match record, it runs ~80 rating points for a debater
with one round, dips to ~68 around ten, and climbs back to ~95 for the heaviest
competitors. Elo is an exponentially weighted filter rather than an average, so
a rating does not converge; a newcomer's number is noisy because it is mostly
speaker-point fusion, and a veteran's is noisy because eight seasons of carry
have amplified every disagreement. Do **not** present it as "confidence grows
with rounds". `elo_se_fit` carries the measured curve (`points`) and the fitted
formula, so a tooltip can show the working.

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

**Read the R² before you label this column.** On the current database the
calibrated `C` is 153 and its R² is **−27** — a `C/√rounds` curve fits the
measured error worse than a horizontal line, because the measured error does
not fall with rounds (see `elo_se` above). So `elo_lcb` is a *preference for a
proven record*, not a confidence bound, and the UI should say something like
"discounted for record length" rather than "lower bound" or "95% confident".

For scale: at `C=153` the all-time top 25 goes from 12 sub-80-round debaters to
11. At `C=700` it goes to 8, which is a discount of roughly five measured
standard errors. `C` is a single argument to `publish()`, so the level is a
product decision — just do not present whichever is chosen as uncertainty.

If you want a bound that does follow the measurement, `elo − elo_se` is
computable from fields already in the bundle.
