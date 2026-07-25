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
