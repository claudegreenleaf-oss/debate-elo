# site — the liquid-glass front end, wired to the engine

The design lives at [claude.ai/design][p] and was exported as a handoff bundle.
`src/` is that export, unmodified. Everything else here turns it into a static
site that reads the engine's own output instead of a snapshot.

[p]: https://claude.ai/design/p/6b3f3582-ddc8-450f-b5fc-6673a87bd5f7

```bash
python -m npdl_elo site                # re-export the bundle from the live DB, then build
python site/build.py                   # build from whatever data/bundle.json holds now
python site/build.py --shell-only      # leave dist/data alone
node site/build_data.js data/bundle.json site/dist/data --verify
python3 -m http.server 8731 --directory site/dist
./site/deploy.sh                       # build here, deploy from the VPS to Cloudflare
```

`npdl_elo site` is the live path: it re-exports `data/bundle.json` from the
current database — the same first step `npdl_elo page` takes — and then builds,
so the site is what the engine holds now rather than a leftover file.

**It will build whatever the database is scoped to, so check the counts it
prints.** A scoped database gives the 12,388-debater NPDL site the design was
drawn against; an unscoped one gives 25,590 debaters, 1,191 tournaments and a
16.9 MB site, because it includes the 723 tournaments the NPDL rankings do not
count. `python -m npdl_elo scope --apply` is what restricts it, and it **drops
those tournaments from the database**, so it is a deliberate step and not part
of this build.

This is a second front end, not a replacement. `tools/page/` and
`tools/make_page.py` still build `reports/debate-elo.html`, and nothing here
touches them.

## How it runs

`src/index.dc.html` is a Claude Design document: one file holding a template and
the app, mounted by `src/support.js`, the design runtime. Neither is edited —
the design is the design. `build.py` only does what a design document needs to
become a site:

- **React is vendored.** `support.js` fetches React 18.3.1 UMD from unpkg with an
  SRI hash. `build.py` loads the same two files from `vendor/` before
  `support.js` runs, so `loadReactUmd` finds `window.React` already set. The
  vendored copies are checked against the runtime's own SRI hashes at build time
  and the build fails if they drift, so the swap is byte-identical.
- **Data moves to `data/`**, which `build_data.js` regenerates.
- **A title and description**, which a mock had no need of.
- **`search.js` is loaded**, beside React and for the same reason: the design's
  `find()` delegates to `window.NPDLSearch`, so it has to exist before the
  first render. It sits outside `src/` — `build.py` copies only
  `index.dc.html` and `support.js` out of the export, and a re-export must not
  be able to clobber the matcher. If the file 404s, `find()`'s original body
  still runs, so the palette degrades rather than empties
  (`tools/verify_search_wiring.py --no-search` is that path).

### How it loads

`build.py` moves the data `<script>`s out of the helmet and into `<head>`, for a
reason that was measured rather than assumed: the runtime's helmet manager
re-appends every helmet script to the head when the document mounts, so each
data file was parsed and evaluated TWICE (a counter appended to bundle-agg.js
reported 2). In the head they carry `async`, React, the matcher and the runtime
carry `defer`, and a plain HTML skeleton at the top of `<body>` paints first
(first paint on an emulated fast 4G went from 27.7 s to 0.3 s on the box, with
no compression on either side). The app polls for `window.B` and `window.AGG`
before it renders, and `bundle-history.js` is requested only once core has
landed: nothing on the first screen reads it, the three decoders answer empty
until it is there, and one more render fills the sparklines, panels and
predictor in. A file that fails to load turns the skeleton into an error state
with a Retry button. `window.__boot` is the whole contract between the two.

The stylesheet ends in a block headed "phones, contrast, reach". It is
additive, so a re-export of the design keeps it, and most of it carries
`!important` because the element it corrects sets the same property inline.
React serialises inline styles with a space after the colon, so attribute
selectors on `style` have to be written that way (`[style*="font-size: 9px"]`).

### The one trap

Do **not** vendor React through `window.__resources`, the runtime's own URL
override map. Setting it also suppresses this, in `boot()`:

```js
if (!window.__resources) fetch(location.href) ... runtime.updateHtml(rootName, raw.template)
```

That re-fetch is not a preview nicety. `parseDcDocument` reads the template out
of the *parsed* DOM, and the HTML parser hoists unknown elements out of
`<table>` — the runtime's `<x-for c in cells>` inside a `<tr>` does not survive
it. Re-parsing the raw response text restores the author's markup. Suppress it
and every table renders its rows with empty cells while the page still boots, so
it fails looking fine. It costs one extra (cached) fetch of `index.html`.

## The data

Six `window.*` files. The design shipped them as a hand-made extract of
`data/bundle.json` — real numbers, but frozen: nothing regenerated them when the
engine reran, so a `python -m npdl_elo publish` would have left the site showing
the August 2026 archive forever. `build_data.js` closes that loop.

| file | contents | regenerated |
|---|---|---|
| `bundle-core.js` | `window.B` — the bundle minus `history`, `search.codes` and `search.rounds` | **yes, byte-exact** |
| `bundle-history.js` | `window.H` — trajectories, last rounds, fixture graph | **yes, byte-exact** |
| `bundle-agg.js` | `window.AGG` — school rivalries, NPDL regions | **yes, byte-exact** |
| `bundle-riv.js` | `window.RIV` — rivalry boards, upsets, giant killers | **yes** — `build_riv.js`, wired in wave 2 |
| `bundle-circ.js` | `window.CIRC` — Louvain circuits, six degrees | **yes** — `build_circ.js`, written in wave 2 |
| `bundle-riv.js` | `window.RIV` — rivalry boards, upsets, giant killers | no — `build_riv.js` exists but is not wired; see job 3 |
| `bundle-circ.js` | `window.CIRC` — Louvain circuits, six degrees | no — copied from `src/` |
| `bundle-results.js` | `window.RES` — per-tournament results, one row per entry | **yes**, lazy: fetched when a tournament panel first opens |
| `bundle-points.js` | `window.NPDL_PTS` — NPDL team season points (roadmap 2.11) | **yes**, lazy: fetched when the points panel first opens |
| `bundle-planner.js` | `window.NPDL_PLANNER` — schedule planner (roadmap 2.12) | **yes**, lazy: fetched when the planner panel first opens |
| `bundle-topics.js` | `window.TOPICS` — the LD/PF/policy topic calendar and its side skew | **yes**, lazily loaded |

`bundle-topics.js` is the topic calendar and skew analysis for LD, PF and
policy. Parli has no nationally published resolution, because its motion is set
per round by the tournament, so its rows are always empty. Shape is
`{fields, rows, meta}` and each row is `[topic_id, season, topic_text, start,
end, n, aff_wins, observed, expected_aff, skew, ci_low, ci_high, prelim, elim,
by_month, positions, disclosed_n]`, sorted by `topic_id`.

- `expected_aff` is the mean of the engine's own pre-round win probability for
  side 1 over every round on that topic, recalibrated so the model's overall
  predicted rate for the format matches its overall observed rate. That
  recalibration is what caught LD's stale `side_adv`; `meta.calibration`
  reports the correction applied and why.
- `skew` is `observed` minus `expected_aff`, so it measures one-sidedness on
  top of who was stronger, not raw side imbalance.
- `ci_low` and `ci_high` are a 95% Wilson interval on `observed`.
- `prelim` and `elim` are each `[n, observed, expected, skew]`, or null.
- `by_month` buckets the topic's life by calendar month, or by ISO week for a
  one-month topic, as `[bucket, n, observed, expected, skew]`.
- `positions` is `[["<side>: <position>", count], ...]` from
  `data/caselist.sqlite` when it is present, else null. `disclosed_n` is how
  many of the topic's `n` matches had a matched caselist round at all. The
  caselist is a disclosure sample rather than the population, so that count is
  what separates "few positions were run" from "few teams disclosed".
- `meta.applicable` is false for parli, apda and npda; `meta.materialized` is
  false until `tools/topic_skew.py` has run against that database;
  `meta.date_resolution` counts how each match's date was resolved;
  `meta.multiple_comparison` says how many topics would look skewed by chance
  alone. See `npdl_elo/topics.py` and `tools/topic_skew.py`.

`--verify` rebuilds the first three in memory and diffs them against the shipped
snapshots. All three matched exactly on the vintage they were written against,
and that is the evidence that the rules recovered below are the rules the design
actually used.

**It cannot run against an unscoped database, and it now says so instead of
failing.** `site/src/*.js` is the scoped **12,388-debater / 399-tournament /
9-season** extract the design was drawn against; `data/npdl.sqlite` today is
unscoped at 19,256 / 1,186 / 14. Diffing those reports every row as different,
which reads as a rules failure and is nothing of the kind — no school or format
edit adds five seasons. The check compares vintages first and exits with a
message naming both. To actually run it, either `python -m npdl_elo scope
--apply` (which **deletes** the tournaments the NPDL rankings do not count, so it
is a deliberate step) and re-export, or re-export the handoff bundle from
claude.ai/design so the snapshot matches what is in the database now.

Rules worth not rediscovering, all recovered from the shipped files and the
app's own decoders:

- **A meeting is counted from the lower `person_id` only.** Every round sits in
  both participants' histories; counting both ends doubles every rivalry and
  every edge weight. This is the rule for `netEdges` *and* for `AGG.rivalries`.
- **`labels` is not sorted and is not first-seen over all rounds.** It is
  first-seen while scanning the last 8 rounds of each `netId` in ascending id
  order, which is why it starts `["4","5","1","2","3",...]`.
- **`trajIds` is everyone with ≥ 2 rounds**, not everyone — one round is not a
  line. `netIds` and `lastIds` are everyone with ≥ 15.
- **`AGG.rivalries` sorts on meetings with no tiebreaker**, top 40 of the 469
  pairs with 60+ meetings. Adding a tiebreaker changes the list.
- **Schools with no NPDL region carry `""`** and are shown as `—`. They are the
  second-largest group (435 schools); dropping them loses 2,131 debaters.

### Scouting, movers, curves, recap (Wave 2)

Engine-side data for four roadmap items: round-by-round scouting (2.3), the
rising-team tracker (2.14), development curves (2.5), and the "last weekend"
recap (2.2). All four ship in the existing bundle keys and files above - no
new lazy file was added.

**The win-probability formula**, for a head-to-head scouting card, computed
entirely client-side from `bundle.params` (already shipped - every EloParams
field, unchanged by this work):

```
team(ratings) =
    ratings[0]                                              if one debater
    alpha * max(r1, r2) + (1 - alpha) * min(r1, r2)          if a partnership
        # alpha = params.partner_alpha; "stronger partner carries more"

P(government wins) = 1 / (1 + 10 ^ ((team(opp) - team(gov) - params.side_adv) / 400))
```

This is `ratings.expected(ratings.team_strength(gov, alpha), ratings.team_strength(opp, alpha), side_adv)`
in the engine, i.e. the same forecast `run_elo` scores itself against, at the
current published ratings rather than the ratings a past round carried in.
`tests/test_scouting.py` reimplements this formula independently and checks it
against the engine's own functions on 1,000 random pairs to 1e-9. It
deliberately leaves out two shipped-but-currently-zero terms: `speak_a` (the
forecast would also fuse each debater's own speaker-point form) and
`home_league_adj` (a per-league home-field adjustment) - both are 0.0 in the
shipped parli params, so they contribute nothing today, but a scouting card
reading `bundle.params` directly rather than hardcoding this formula's
simplification will keep working if either is ever turned on.

**Per-debater scouting fields**, all in `debaters` (fields appended, never
reordered - see `notes` in `bundle.json` for the one-line explanation of each):

- `elo`, `glicko2`, `glicko2_rd` - already shipped, unchanged.
- `prelim_w`/`prelim_l`/`elim_w`/`elim_l` - already shipped: the round-type
  split of the same total `wins`/`rounds`.
- `gov_w`, `gov_l`, `opp_w`, `opp_l` - **new**: the same total split by side
  instead, so "how do they do on Government" is answerable without walking
  `history`.
- `curve_pct` - **new**: this debater's percentile against their development
  curve at their current round count (see below).
- This-season record: `season_ranks` now also carries `wins` (it already had
  `rounds` and `win_pct`); filter that table to the current season for a
  person to get their record so far this season.
- Last 10 results with opponent ids and dates: already fully answerable from
  `history` (unchanged) - row index 5 is the list of opponent person ids for
  that round, and index 0 is a tournament-table index whose `date` field gives
  the date. Nothing needed adding here; see "head-to-head" below for why.

**Per-partnership**: `teams` already ships `team_elo` (mean of the two
members' own ratings) and `pair_elo` (the partnership rated as its own
competitor - see `enrich.partnership_ratings`), with `synergy` as their
difference. Unchanged by this work; scouting reads it as-is.

**Head-to-head history / person ids on both sides**: `history[pid]` already
carries the opponent(s)' person ids for every round at index 5 (`opps`) -
`enrich.replay` has always tracked this, it just was not called out before.
`tests/test_recap.py::test_history_already_carries_person_ids_on_both_sides_of_a_match`
is the check the roadmap item asked for; it passed without any code change, so
none was made.

**`movers`** (roadmap 2.14, the rising-team tracker): top 100 risers and top
100 fallers, for the current season and the previous one, for debaters and for
partnerships separately.

```
movers.meta = {shrink_k, window_days: [30, 60, 90], top_n: 100, min_season_rounds: 3}
movers.debaters.fields =
    [season, kind, person_id, d30, n30, d60, n60, d90, n90, d_season, n_season, velocity]
movers.partnerships.fields =
    [season, kind, person_a, person_b, d30, n30, d60, n60, d90, n90, d_season, n_season, velocity]
```

`kind` is `"riser"` or `"faller"`. `velocity` is rating change so far this
season divided by (rounds this season + `shrink_k`) - shrinkage toward zero so
a three-round hot streak does not automatically outrank a real season-long
trend; `d30`/`d60`/`d90` are the same rating change restricted to the trailing
N days of the season (for a "recent form" read next to the season figure).
See `npdl_elo/movers.py`'s docstring for exactly how `shrink_k` and the choice
of the season-total window (rather than a shorter trailing one) were picked:
`tools/movers_validate.py` checked whether the top risers of a past season
went on to better results in the following two months than matched controls
(same season, similar pre-checkpoint rating and round count, not themselves a
riser or faller), pooled over seven recent seasons. They did: a 0.545 win rate
against 0.441 for matched controls, +0.105 margin, z = 8.15 over 307
riser-season observations - the best of every window and shrinkage constant
tried.

**`curves`** (roadmap 2.5, development curves): rating percentiles (10th,
25th, 50th, 75th, 90th) by round count, per debut-season cohort where the
cohort has enough careers, else pooled across every season.

```
curves.percentiles = [10, 25, 50, 75, 90]
curves.max_rounds = 300
curves.min_careers = 30
curves.pooled     = { "<r>": [p10, p25, p50, p75, p90], ... }
curves.by_season  = { "<season>": { "<r>": [...], ... }, ... }
```

A season is present in `by_season` only where it has at least one round count
with 30 or more careers reaching it; a client falls back to `curves.pooled`
for a season absent entirely, or for a round count absent from that season's
own object. `debaters.curve_pct` is where that debater's *current* rating
falls against the five points for their own debut season (or pooled) at their
current round count, read by linear interpolation between the named points
and clamped at the ends - a coarse read for a profile page ("about the 80th
percentile for this many rounds in"), not a precise percentile.

**`results[tid].recap`** (roadmap 2.2, the "last weekend" recap): computed at
publish time and shipped inside the same lazy `bundle-results.js` /
`window.RES` file as the per-tournament entry rows, under the key `"recap"`
rather than a new file - `"recap"` can never collide with a `tourn_id` key
because tournament ids are numeric strings.

```
RES.recap["<tourn_id>"] = {
  gains:  [[person_id, delta], ...]         # top 5 rating gains at this tournament
  losses: [[person_id, delta], ...]         # top 5 rating losses
  upsets: [[prob, match_id, date, [winner_ids], [loser_ids], is_elim], ...]  # top 5
  debuts: [[person_id, wins, losses], ...]  # debut debaters with a winning record here
  schools_elim: [[school, count], ...]      # entries from that school that made an elim round
  champions: [[division, entry_label, school, [person_ids]], ...]
}
```

`upsets`' `prob` is the engine's own pre-match forecast for the side that
*actually won* - the lower it is, the bigger the upset - read straight from
`enrich.replay`'s `preds` (the genuine out-of-sample `Pred` list `run_elo`
always produces), not recomputed. `champions` is one row per event with an
elimination bracket whose final had a clear winner (a final Tabroom recorded
as an exact split crowns nobody); a tournament with same-named divisions
across separate events (e.g. two "open" brackets) can have more than one
`champions` row for that division name, deliberately - it is one row per
bracket, not one per label.
### Lazy files added for judges, judge-adjusted speaks and motions

Three more lazy files, same shape as `bundle-results.js` (built every run,
never wired into `index.html` — fetch them yourself when that section of the
site opens). Not in the design's original five, so `--verify` skips them (no
snapshot to diff against). All three are regenerated **byte-exact** from
`data/bundle.json`; the underlying tables are built by `npdl_elo publish` (see
`npdl_elo/judges.py`, `npdl_elo/speaks.py`'s `tournament_awards`, and
`npdl_elo/motions.py`).

| file | global | contents |
|---|---|---|
| `bundle-judges.js` | `window.JUDGES` | Judge profiles (roadmap 2.4) |
| `bundle-speaks-awards.js` | `window.SPEAKS_AWARDS` | Judge-adjusted speaker awards, per tournament (2.17) |
| `bundle-motions.js` | `window.MOTIONS` | The motion archive (2.6) |

**`window.JUDGES`** — `{fields, rows}`, one row per named judge with 1+
ballot on record, fields in this order:

```
judge_id, name, rounds, seasons, schools_top5, gov_actual, gov_expected,
gov_lean, panel_n, panel_agreement, speaks_scale, speaks_mean, speaks_sd,
speaks_generosity, speaks_n, elim_share
```

Below `judges.MIN_ROUNDS` (15), only `judge_id`/`name`/`rounds`/`seasons` are
non-null — "below that, counts only" per the roadmap. `seasons` is an array of
ints. `schools_top5` is `[[school, count], ...]`, up to 5, sorted by count.
`gov_lean` is `gov_actual - gov_expected`: positive means this judge's rounds
skewed gov *beyond what the debaters' own ratings already predicted* — see the
module docstring for why raw `gov_actual` alone is the wrong number to show. A
`panel_agreement` needs 6+ non-tied ballots on a panel of 3+ or it is null.
`speaks_generosity` is in the judge's own `speaks_scale` points, not z-scores —
this judge's mean minus every judge's mean at the same tournament-event.

**`window.SPEAKS_AWARDS`** — `{"<tourn_id>": [[event_id, division, rank,
person_id, name, school, adjusted_points, raw_points, ballots], ...], ...}`,
best `adjusted_points` first within each tournament-event. `adjusted_points`
removes the judge's own fitted generosity/harshness (see `speaks.py`'s
`points_z = judge_effect + debater_effect` model) before averaging, so a
speaker award here does not just reward whoever drew the generous panel.
Also on the `debaters` table (in `bundle-core.js`, not lazy): a new
**`speaks_adj`** field, appended at the end of the row — the same
judge-correction applied to a debater's whole career, in points. Its
`debater_speaks` source column is `adjusted_mean`; see `enrich.RATING_NOTES`
for the reader-facing wording. A held-out check (`speaks.validate_adjustment`)
found this predicts a debater's *next* tournament raw z better than raw z
predicts itself — 49,196 debater-tournament transitions in the current
database, mean absolute error 0.4694 (raw) vs 0.4532 (adjusted), R² -0.036 vs
+0.034. Re-run it after any republish; the numbers move with the data.

**`window.MOTIONS`** — `{fields, rows}`, one row per DISTINCT motion text:

```
motion_id, text, date, tourn_id, round, n, gov_wins, expected_gov, categories
```

Read `npdl_elo/motions.py`'s module docstring before touching this — **Tabroom
itself carries no motion or resolution text anywhere**, verified across the
whole cache; this is built entirely from a captured export of the NPDL's own
public Airtable sheet ("NPDL Round Recordings Database"), sitting in
`data/cache/npdl_resolutions.<date>.csv`. Nothing re-fetches that file
automatically — it is a one-time interactive capture (the shared view has no
CSV-download for an anonymous viewer, so it was read out of the grid's own
DOM), and `publish` just uses whichever dated file is newest, or ships an
empty archive if none exists yet.

`n` is the pooled ballot count behind `gov_wins` across every occurrence of
that exact text (repeated motions are far more common than you'd guess — one
tournament re-runs its own motion across quarters, semis and finals). `date`/
`tourn_id`/`round` describe the *earliest* occurrence only, for display.
`expected_gov` is the rating-expected gov score for the occurrences that could
be matched down to both entries — **that match rate is low** (23 of 447 sheet
rows in the current database; most of the gap is genuine roster gaps between
the NPDL's recording sheet and what Tabroom published, not a matching bug —
see the tool's own diagnostic run in the wave-2 report). A motion is "skewed"
when `gov_wins/n` sits far from `expected_gov`, and `expected_gov` is null far
more often than it is not, so **check for null before reading a skew off
this** — with the current match rate, no motion reaches both `n >= 8` and a
non-null `expected_gov`, so a "most skewed" view has nothing to show yet
without either a better sheet export or a better entry matcher.
`categories` is a JSON array of tags from `motions.CATEGORIES` (multi-label,
`["uncategorised"]` when nothing matched) - rule-based keyword classification,
not a model call.
#### `B.params.predictor`: the prediction model

The Elo is the rating and the ranking. `B.params.predictor` is a separate model
for forecasting one round, and it is what the head-to-head, scouting and
simulator screens should use. It is **absent** until `tools/fit_predictor.py
--final` has been run, so consumers fall back to the plain Elo expectation when
it is missing rather than failing.

- The object is `{features, columns, mean, scale, coef, intercept, gate_edges,
  gate, partner_alpha, side_adv, version, trained_through,
  measured_test_log_loss, rolling_gate}`, plus `conformal` when the intervals
  have been calibrated.
- **The model uses ten of the thirty-nine features**, and `columns` says which.
  `assemble` still returns all thirty-nine and `score` picks; a caller never
  selects anything itself.
- **The speaker-point fields in a snapshot row are causally standardised**
  (`npdl_elo.predictor.load_causal_speaks`), which is not the same scale as the
  engine's `load_speaks`. A snapshot built from the wrong one will still
  evaluate and will quietly be wrong, so take the rows from the predictor's own
  walk rather than assembling them from anything else.
- `site/predict.js` evaluates it. `Predict.makePredictor(B.params.predictor)`
  returns `{predict, score, assemble, gateWeight, blend}`;
  `predict(govStates, oppStates, ctx)` gives P(Government wins).
- A debater is supplied as an object with the fields in
  `Predict.SNAPSHOT_FIELDS` (the same order `npdl_elo.predictor.PersonState`
  emits), and `Predict.fromRow(row)` builds one from an array. The round's
  context is `{day, is_elim, n_ballots, field_size, round_seq, division,
  school_gov, school_opp, school_elo_gov, school_elo_opp}` where `day` is days
  since 2000-01-01.
- **The per-debater snapshot rows are not in the bundle yet.** They are written
  to `.cache/predictor_snapshot.json` by the fit, and at roughly 20,000 rows of
  eighteen numbers they belong in their own lazily loaded file
  (`bundle-predict.js`, `window.PRED`) rather than in `bundle-core.js`. Wiring
  that file is not done.
- The formula, the measured accuracy and the conformal intervals are in
  `docs/MODELING.md`. `tools/predict_conformance.py` checks that this JavaScript
  and `npdl_elo/predictor.py` agree to 1e-9 on 1,000 real matchups.
### NPDL points and the schedule planner (roadmap 2.11 / 2.12)

`window.NPDL_PTS` (`bundle-points.js`): `{fields, rows}` from `npdl_season_points`
(`npdl_elo/npdl_points_db.py`). Row: `[season, person_a, person_b, school, total,
rank, breakdown]`. `person_a`/`person_b` are person ids (either may be `null` if
that partner was never identified); `breakdown` is a list of
`{tourn_id, tournament, points, rule}`, best result first. `rule` is one of
`invitational`, `toc`, `chssa_league`, `qualifier`. There is no per-tournament
eligibility-reason table shipped to the site yet — that lives only in the
database's `npdl_points` table (`tourn_id, event_id, entry_id, season,
tournament, school, person_a, person_b, points, rule, eligible, reason,
counts_toward_toc`); ask for it as a new bundle key if a future UI needs to
show *why* a result scored zero.

**`window.B.npdl_points_verified` (boolean, in `bundle-core.js`) gates whether
these numbers are trustworthy enough to rank anyone by.** As of the 2026-09-17
reconciliation against the NPDL's own published rank sheets, this engine's
team totals matched far fewer than the 85% team-match / 85% exact-agreement
bar the project set for shipping an individual number (see
`npdl_points_db.VERIFIED_AGAINST_NPDL_SHEETS` for the exact figures and
`tools/verify_npdl_points.py` for the diagnosis). Any UI built on `NPDL_PTS`
should show it labelled "unverified — for a rough sense only" while this flag
is `false`, and should NOT present a season total or rank as an authoritative
NPDL number until it flips to `true`.

`window.B.debaters` also gains an `npdl_rank` column (see `enrich.RATING_NOTES`):
the debater's individual rank (XXI.8.A) in the *current* season's NPDL points
only. **It is `null` for every debater while `npdl_points_verified` is
`false`** - bundle.py does not compute it at all until the bar above is met,
rather than shipping a number nobody has checked. This one is NOT lazy - it
rides in `bundle-core.js` because it is one extra number per debater, not a
new dataset.

`window.NPDL_PLANNER` (`bundle-planner.js`): `{fields, rows}` from
`npdl_elo/npdl_planner.py`. Row: `[name, date, webname, editions_used,
expected_open_field, expected_break_pct, expected_prelims, rating_bands, note]`.
`rating_bands` is a list of `[band_low, band_high, n_teams, mean_points,
min_points, max_points]`, one row per 50-point team-peak-Elo band with at
least one historical result in it. `note` is the same plain-language caveat on
every row ("historical average, not a promise") — show it, do not paraphrase
it away. Covers whichever season's calendar tab this project's cache last
fetched (see the module docstring); a tournament with no matchable past
edition in the database is simply absent from the table, not zeroed.

### What is not regenerated yet
### Opt-out (wave 2: new)

`data/optout.txt` is a removal-request blocklist, one Tabroom person id or
exact display name per line plus a reason, honoured by `npdl_elo.optout` at
`publish` time (see that module's docstring for exactly what "honoured"
means - the short version: their own rating/season/partnership rows and their
`bundle.json` listing disappear; their MATCHES do not, because deleting a
round would silently change an opponent's Elo, so wherever a round involving
them still has to render - an opponent's history, a results panel, a
six-degrees chain - the identity shows as the constant string "Withdrawn
debater" instead). Nothing here needed a code change to consume: `debaters`,
`history`, `results` and `search.codes`/`search.rounds` all already treat an
opted-out id the same way they treat any other id the bundle does not have a
row for. Add a request with `PYTHONPATH=. python -m tools.optout add
<id-or-"Exact Name"> "<reason>"`; the request path (who to email) is
documented as a placeholder inside `data/optout.txt` itself, for the site
owner to fill in.

### School program view (wave 2: `school_series` extended)

`window.B.school_series[school]` (in `bundle-core.js`) is a dict keyed by
canonical school name, each value a list with one row per season the
programme was active, sorted ascending by season. It predates wave 2 as
`[season, count, meanElo]`; those three positions are read positionally by
index.dc.html's "Entries by season" chart and are **never reordered or
removed**. Wave 2 appends eight more:

```
[season, count, meanElo, rounds, maxElo, elimApps, novices,
 noviceRetained, noviceConverted, bestTeam, bestTeamElo]
```

| # | field | meaning |
|---|---|---|
| 0 | `season` | |
| 1 | `count` | rated debaters (3+ rounds) that season |
| 2 | `meanElo` | mean current rating among them |
| 3 | `rounds` | total rounds they debated that season |
| 4 | `maxElo` | highest current rating on the roster that season |
| 5 | `elimApps` | elimination-round appearances (one per debate) |
| 6 | `novices` | of `count`, how many were novice-division that season |
| 7 | `noviceRetained` | of `novices`, how many are rated for this SAME school next season, any division |
| 8 | `noviceConverted` | of `novices`, how many reached open division for this same school next season (subset of 7) |
| 9 | `bestTeam` | strongest partnership active that season, by name, or `""` |
| 10 | `bestTeamElo` | that partnership's rating, or `null` |

Notes worth not rediscovering:

- **Every figure is attributed to a person's overall canonical school**
  (the same `school_key` map the original three fields already used), never
  to `season_ratings.school`, which is only that season's snapshot and can
  differ from a debater's overall school after a transfer. Retention and
  conversion are keyed the same way: a novice who transfers schools and
  reaches varsity elsewhere counts toward neither, on purpose - this is a
  measure of one programme's own pipeline, not of a debater's career.
- **`bestTeam`/`bestTeamElo` are all-time, not per-season.** No per-season
  partnership rating is materialised anywhere in the engine, so this is "the
  best team this programme has fielded, among the teams active that
  season", not "how good that team was AT that point in the season". `""`/
  `null` when nobody on the roster shared both a canonical school and a
  partnership that season.
- **A school with only one season in its list is filtered by the existing
  chart** (`if(ser.length>1)`), unchanged by wave 2.
- Notes for a future UI to key its tooltips on are in
  `npdl_elo/enrich.py`'s `RATING_NOTES`, prefixed `school_series_*`
  (`school_series_rounds`, `school_series_max_elo`, `school_series_elim_apps`,
  `school_series_novices`, `school_series_novice_retained`,
  `school_series_novice_converted`, `school_series_best_team`) - there is no
  existing UI reading these eight fields yet, so the key names are this
  wave's best guess at what a school-program view would want to look up
  rather than a contract already in force.

### Middle-school tournaments (wave 2: new, `ms` key)

Every tournament now carries a `level` column - `'hs'`, `'ms'` (every rated
event is middle-school) or `'mixed'` (a middle-school event alongside a real
high-school one, e.g. a large invitational that runs one novice-adjacent
middle-school bracket beside its real events) - computed by
`npdl_elo.publish.classify_tournament_levels` and stored on `tournaments`,
not recomputed by every reader. Detection is two-signal, in
`publish.tournament_level`: the tournament's own NAME (most middle-school
leagues say so plainly and their EVENTS usually don't - "NYCUDL Middle School
State Championship" has events just called "Novice"/"Open"), and each
event's `division` (which catches the opposite failure - a large
high-school tournament running one embedded middle-school event the
tournament's name says nothing about). A name mentioning BOTH levels
("CSU Fullerton High School Middle School Invitational") is `mixed`, not
`ms`, regardless of what its events say.

**A tournament named after a school it merely rents a building from reads
identically to one that school's students actually compete in**, and this
cannot tell the two apart - e.g. "District 9 State Tournament, Shikellamy
Middle School" is very likely a high-school qualifier hosted in a
middle school's building, not a middle-school competition, and is
misclassified `ms` by this rule. Known, not silently patched around; noted
here and in `docs/ROADMAP.md` 1.27 rather than hidden.

**`ms`-only tournaments are excluded from the main rated pool** -
`ratings.load_matches`'s `ms_filter="exclude"` - and rated in an entirely
separate pass, `publish.publish_ms`, into `ms_debater_ratings` and
`ms_tournaments`. A `mixed` tournament keeps its real, non-middle events in
the main pool; only its middle-division event's matches move. A career that
spans both levels is split cleanly: the main pool only ever sees that
person's high-school rounds, the middle-school pass only ever sees their
middle-school ones, and neither carries the other's rounds into its Elo
state - so nobody is rated twice and nobody's high-school record is diluted
by rounds against 12-year-olds.

Shipped as `window.MS` in its own lazily-loaded `bundle-ms.js`
(`{debaters: {fields, rows}, tournaments: {fields, rows}}`, same
fields/rows convention as everywhere else) - **no UI fetches it yet**. A
Middle School tab needs an on-demand `<script>` fetch like the tournament
panel's `window.RES` (`ensureResults()` in `index.dc.html` is the pattern to
copy) and its own nav entry; this wave is the data-side half only.

Measured against the current 1,076-tournament cleaned database: 33
tournaments are `ms`-only (1,753 matches), 32 more are `mixed`. Excluding
them dropped `matches_rated` by exactly 2,426 - the same 2,426 matches
`publish_ms` then rated separately (`ms_matches`), confirming nothing was
double-counted or dropped outright. 806 debaters whose entire career was
middle-school-only left the main `debaters` table. The all-time top 10 by
peak rating changed by two people (one dropped out, one entered); everyone
else's peak moved by at most a few tenths of a point.

**The "78 tournaments / 4,773 matches" figure from an earlier review could
not be reproduced exactly** and is flagged rather than matched by adjusting
the rule until the numbers agreed. The closest readings this wave found: 66
`ms`-only tournaments / 1,816 matches against the PRE-clean database (before
wave 1's college/camp/duplicate/weakly-attached removals, several of which
also happen to catch a middle-school tournament); 131 tournaments / 3,044
matches counting `ms` and `mixed` together and including a mixed
tournament's non-middle matches too. None of the three readings this wave
tried land on 78/4,773; the gap is most likely a different match-counting
scope (whether a mixed tournament's untouched events count) or a different
snapshot vintage (this branch and the reviewer's were not necessarily built
from the same cache), not a wrong rule - but that is inference, not a
verified explanation, and is reported as such.

### RIV and CIRC (wave 2: both now regenerated)

Both are built from the live bundle on every `site/build_data.js` run — no more
carrying a frozen `src/` snapshot, and no more staleness guard, since they are
generated FROM `J` and can never describe different people than the rest of the
site.

**`bundle-riv.js`** (`site/build_riv.js`, already written before wave 2 — this
wave only wired it in). 197 KB / ~1.2s at the current 16,638-debater scope,
comfortably under the 300 KB boot budget, so it stays an eager `<script>` tag.
Field layouts, all checked against the shipped snapshot before this wave:
`pairs[i]` is `[a_pid, b_pid, wins_by_a, meetings, first_season, last_season,
tourn_name, meetings_there]`; `sp[i]` is `[i, j, n, w, net, z]`; `mx[i]` is
`[i, j, n, w, net]`; `killers[i]` is `[pid, rounds, chances, kills]`; `ups[i]`
is `[date, tourn, round, is_elim, winner_ids, beaten_ids, mine, theirs, gap,
delta]`. `sn`/`sr` are the top `MAX_SCHOOLS` schools by rounds, aligned; note
RIV keys schools by `school_c` (canonical), not `school` — `AGG.rivalries`
uses `school` — because the two are not interchangeable (881 raw spellings
against 708 canonical names) and each builder wants its own.

The known gaps in RIV's numbers are unchanged from before this wave and are
still in the code's own comments rather than fixed: school-pair rounds run
~5% light because a round whose sides cannot be reconstructed is skipped
rather than guessed, and several boards truncate (`BOARD_KEEP`, the top-120
conversion board, `MAX_SCHOOLS`). See `site/build_riv.js`'s own header and
`site/README.md`'s job 3 history below for the reasoning; none of it changed
in wave 2, which only wired the file in.

**`bundle-circ.js`** (`site/build_circ.js`, new in wave 2). Louvain community
detection, six-degrees adjacency, bridge people (sampled Brandes betweenness)
and small-world measures over the whole career who-met-whom graph, all time —
ported from the browser-side original, `tools/page/app4.js` `buildCircuits()`
and its helpers, with the same fixed seeds (`0x9E3779B9` for Louvain,
`0x5BD1E995` for the Brandes source sample) so a rerun on an unchanged bundle
reproduces the same file. Per the note already in this README, Louvain is
order-dependent in general, so *communities matching the old snapshot's
labels* was never the bar; a fixed seed and node order making **this build's
own output stable** is. Measured on the current 16,638-node / 278,014-edge
graph: 18 communities, modularity 0.658 (the old snapshot's 12,388-node graph
was 0.6007 — both comfortably "a real split" by the app's own read of that
number).

Encoding, reverse-engineered from the shipped decoder rather than guessed
(`circ()`, a class method in `site/src/index.dc.html`, not `_app.js` — that
name was wrong before this wave): VLQ base64, alphabet `A-Za-z0-9+/`, 5 data
bits per character low group first, bit 32 (`0x20`) means "more follows".
`ids` is delta-encoded ascending (node index 0..n-1 is person id order,
ascending — **not** "first touched while scanning", which is what the live
in-browser original uses and which the delta encoding cannot round-trip if
node index is not monotonic in id). `deg` is each node's forward degree
(edges to higher-numbered neighbours only), one plain value per node, same
order as `ids`. `adj` is one gap per forward edge, resetting to the node's own
index before its first neighbour. `meet` is three base64 characters per
forward edge (a flat 18-bit value, 6 bits per character, not VLQ), packing
`(tournIndex<<7)|(roundNum<<3)|(elim<<2)|res` — `res` is `round(score*2)` from
the LOWER node's own point of view (0 lost, 1 split, 2 won), `roundNum` is the
first run of digits in the round label clamped to 0-15 (an elim bracket's
exact round number is decorative once the `elim` bit is set). `comm` is one
base64 CHARACTER per node: the community's SIZE-RANKED slot (0 = biggest),
matching `groups[i].slot` — not the raw Louvain label, which is
arbitrary. `groups[i]` is `{slot, size, elo, first, last, region, regionShare,
declared, best}`, `best` being up to 4 `{id, name, elo, title}` members with
20+ rounds (falling back to whoever exists if nobody clears that floor).
`agree` is `{ari, nmi, na, nb}`, adjusted Rand index and normalised mutual
information between the detected communities and the declared NPDL regions,
over debaters who declare one. `rival` is `{found, region, cohort, cohorts}`,
the modularity of three ways of cutting the same (region-declaring) subgraph.
`split` is regions that dominate more than one circuit (50+ members),
`{reg, n, spans, lastSpread}`. `bridges` is the top 40 by estimated
betweenness share, `{rank, id, share}`. `small` is
`{meanPath, p50, p90, far, clust, triangles, largest, outside, pockets,
sources}`. `hist` is the sampled shortest-path-length histogram, trimmed to
the farthest distance seen. `pairs` is the total sampled-pair count `hist`
and `small` are fractions of.

**Not solved, carried over from before this wave and worth a follow-up**:
`bundle-circ.js` is 1.32 MB at the current scope (849 KB at the design's
12,388-debater one) — over the 300 KB boot budget in both cases, and it is
still loaded eagerly (`site/build_data.js` prints the same warning
`bundle-riv.js` would print if it ever crossed the line). Fixing this needs an
on-demand fetch like the tournament panel's `window.RES` PLUS un-gating
`liveTabs()`'s `!window.CIRC` check, which currently hides the Circuits tab
entirely until the file has loaded — a UI-side change to `index.dc.html`
outside this package's ownership; see the wave-2 report.

## site/sim.js — tournament simulator and partner optimizer (roadmap 2.7 / 2.13)

A dependency-free `<script>`, loaded the same way `search.js` is: before the
app boots, attaching `window.NPDLSim`. It needs no bundle changes — everything
it runs on is already shipped: `B.params` (the engine's `EloParams`, exported
whole) and each debater's current `elo` from the `debaters` table. It computes
everything else itself, on the client, per call.

`npdl_elo/sim.py` and `npdl_elo/partner.py` are the Python twins these are
ported from line for line, with the same mulberry32 PRNG in both (see
`sim.py`'s module docstring for why every random draw only ever uses +, -, *,
/ and comparisons — the two engines are expected to agree byte for byte on a
shared seed, not just statistically, and `tools/sim_conformance.js` /
`tests/test_sim.py::test_js_and_python_simulators_agree_exactly` check that on
every push). Read `sim.py`'s docstring before touching the pairing logic in
either file: it is a deliberately SIMPLIFIED cousin of `npdl_elo/tabsim.py`,
not a port of it, and the docstring says exactly which of tabsim's rules
carried over and which were dropped, and why.

- **`NPDLSim.simulate(field, ratings, numPrelims, breakSize, params, nSims, seed)`**
  — `field` is `[{id, rating} | {id, persons:[pid,pid2]}, ...]`; `ratings` is
  `{person_id: elo}` (only needed if any team uses `persons`); `params` is
  `B.params` (only `side_adv` and `partner_alpha` are read — this predicts
  outcomes, it never updates a rating). Returns `{teams, break_prob,
  expected_prelim_wins, elim_depth_dist, meet_prob, elim_rounds, ...}`, every
  array aligned to `teams`. **Measured on the box:** 2,000 sims of a 60-team,
  5-prelim, break-of-16 tournament run in **208ms median** (`tools/sim_perf.py`,
  headless Chromium, budget was 3,000ms) — cheap enough to run live on a click,
  not something to precompute into the bundle.
  **Validated against reality** (`tools/sim_validate.py`) on the 19 most
  recent tournaments with one clean single-elim bracket (many events hold
  *two* concurrent brackets under one `event_id` — a varsity and a novice/JV
  out-round sharing a round sequence — which the validator now detects and
  skips rather than silently scoring against a merged ground truth it was
  never modelling): Brier score **0.194** over 417 team-tournament pairs,
  against **0.273** for a "top-N prelim seeds break" baseline and **0.180**
  for a naive per-tournament base-rate baseline. That last comparison is the
  honest caveat: the simulator has real rank-discriminating power (it beats
  the seed-only baseline by a wide margin) but is **measurably overconfident
  at the extremes** — teams it puts at 90%+ broke 69% of the time, teams it
  puts under 10% broke 13% of the time — on a sample of only 19 tournaments,
  mostly small fields (7–73 teams). A caller showing this number should treat
  it as a rank/relative signal more than a calibrated probability until it is
  re-measured on a larger sample.
- **`NPDLSim.optimalPairing(rosterIds, weightFn)`** / **`topKPairings(rosterIds,
  weightFn, k)`** — exact maximum-weight matching over a roster (every pair is
  a legal candidate, so this is a plain bitmask DP, not Blossom; `topKPairings`
  ranks the true top-k via Murty's algorithm on top of it, not a greedy
  approximation). `weightFn(a, b)` is normally
  `NPDLSim.predictPairRating(ratingA, ratingB, partnerAlpha, synergy)`.
  **Leave `synergy` at 0** (its default): `tools/partner_synergy_check.py`
  measured whether a pair's own historical over/under-performance predicts
  their NEXT season's results and found r = 0.040, 95% CI [-0.065, 0.139] —
  noise. `npdl_elo/partner.pair_synergy` is still worth calling to SHOW an
  existing pair their own over/under-performance (`enrich.RATING_NOTES
  ["partner_synergy"]` has the wording for that); it should not steer which
  pairing gets recommended.
- **Playstyles (roadmap 2.10): dropped.** `tools/playstyle_holdout.py` re-ran
  the README's mElo2k protocol (forward-chained, test era the last 15% of
  matches) on this worktree's data: K=1/2/4 cyclic dimensions all landed
  within 0.0000 log loss of plain Bradley-Terry (gain -0.00000001 against a
  0.003 bar to ship), confirming the README's own finding. No
  `bundle-styles.js`, no style-matchup function — there is nothing there to
  export.

## Next three jobs

In the order they are worth doing. Each has been scoped but not started.

### 1. Schools are dirty, and the site shows it — **done**

Fixed in the engine, as this said it should be. See
`docs/site-audit-findings.md` §§2–5, 7–8 for the working; in summary:

- **Junk labels** — the bare two-letter codes are quarantined
  (`publish._quarantine_school_codes`), and so is the same fault one character
  longer: `entries.school` arrives as the entry code minus its last surname, so
  code `"AK Hoang & Chen"` became a school called `"AK Hoang &"`. **0 remain**
  of either shape, against roughly 600 debaters before.
- **Unmerged variants** — `_collapse_school_variants` now unions punctuation
  folding with the NPDL directory through a union-find, so the two rules compose
  instead of competing. Evergreen Valley, Crystal Springs Uplands and Canyon
  Crest Academy are merged; distinct values went 1,642 → 1,381.
- **`school` values with no schools-table row** — measured and explained rather
  than fixed: 1,381 against 1,190, and the gap is exactly the open-division
  filter `bundle.build` already applies. A school whose every rated career was
  spent in novice or JV has no row because it has no listed debater.

Two pairs deliberately stay apart, and they are the rule rather than the
exception: bare "Cleveland" (98) beside "Cleveland HS (OR)" (45), and bare
"St Mary's" (65) beside "St. Mary's (CA)" (4). The directory holds two of each —
Cleveland (CA)/(OR) and St. Mary's (CA)/(OR) — so a bare spelling names two real
schools and `canonicalise` returns `None` for it. Merging them would file
Oregonians under a Californian school. See finding §4.

While fixing this, the schools table turned out to be keyed on a different
string than the roster the panel renders beneath it: **171 of 1,156 school
panels printed a headcount their own list contradicted**, 13 of them a non-zero
count above an empty body. `bundle._check_school_contract` now fails the build
if the two ever diverge again.

### 2. The advanced search is shipped but not wired — **done**

`site/search.js` is the matcher and `find()` (`src/index.dc.html:2329`) is a
thin delegate to it — the one sanctioned edit to the design export. Measured
paired against the shipped scan on 7,591 generated queries
(`reports/search_eval_js.json`, rebuild the query set with
`tools/search_eval_queries.py`), recall@1:

| shape | n | the scan | now |
|---|---:|---:|---:|
| full | 1,343 | 77.4% | **79.2%** |
| surname | 1,133 | 24.4% | **24.9%** |
| reversed | 1,172 | 0.0% | **48.7%** |
| initial | 1,172 | 2.6% | **43.3%** |
| nickname | 119 | 0.8% | **73.1%** |
| typo | 1,326 | 0.0% | **47.6%** |
| drop | 1,326 | 0.2% | **69.5%** |
| **all** | **7,591** | **17.8%** | **53.5%** |

**It is not a speed change and must not be sold as one.** Keystroke to rendered
options is 179.4 ms against the scan's 178.9 ms — flat — because a
one-character query that returns from `find()` before doing anything already
costs 179 ms. That is the palette's own paint. `find()` itself went 0.8 ms →
1.0 ms median, 3.7 ms → 8.5 ms worst, and the index build (272 ms in Chromium,
36,076 entities, 1.38 M bigram postings, 140,243 alias forms) runs on
`requestIdleCallback`, armed by the first render's own `find('')`, so the first
painted row does not move. `reports/search_latency_after.json`.

Three things worth knowing before touching it:

- **The measured engine is two files, and `site/README`'s earlier advice to
  reuse `tools/page/app.js`'s `searchAll` was wrong on the scoring half.**
  `reports/search_eval.json` measured *data* from `npdl_elo/search.py` under
  the *scorer* in `tools/search_eval.py:46-93` — `100 − 4·pos − 0.15·len`,
  subsequence capped at 40, context a flat 12.0. `app.js` scores on a
  ~300–1000 scale with context at −260 and a `BONUS` that adds the kind base a
  second time. What was copied from `app.js` is the machinery — the packed
  bigram index, the 28-bit character mask, metaphone, the CAP/floor trim — and
  the arithmetic is `search_eval.py`'s.
- **Two rank tiers were added, and they are new.** The measured scale is
  internally inconsistent across kinds: the string score spans ~100 while
  `BASE` spans 288, so a bare subsequence hit collected a debater's 300-point
  kind bonus and beat a real substring hit in another kind — "menlo" answered
  with "Malena Bloom", and "mlk" never reached the tournament whose initialism
  it is. A contiguous substring now outranks a context hit, which outranks
  letters that merely appear in order; *within* a tier the ordering is exactly
  the measured one. Paired, that is better on every shape except `initial`
  recall@1 (43.9% → 43.3%). See `docs/HANDOFF.md` §3.
- **Teams and rounds are not indexed**, because `find()`'s contract has four
  kinds and the palette renders anything else as a judge row. `B.search.codes`
  and `B.search.rounds` — 1.17 MB of the 1.79 MB `B.search` — have nothing to
  land on here, and judges' context (the tournaments they sat at) is the one
  field the bundle cannot rebuild.

Load-bearing constants, all in `docs/HANDOFF.md` §3: `SPAN=12` (prominence is a
tiebreaker — 140–360 cut exact-name recall@1 from 84.3% to 56.2%), alias
separator `|` never a space, fold both sides with the identical function, and
context hits score *without* the kind bonus.

### 3. RIV and CIRC regenerated from the live bundle — **done, wave 2**

`site/build_riv.js` generates `window.RIV` from `bundle.json` and is now wired
into `site/build_data.js`, so the Rivalries board renders real, current
pairings on every build. It was **deliberately left unwired for a while**
after an earlier review found it quietly wrong in ways a reader could not see,
on the reasoning that a section 5% off is worse than one that is empty; wave 2
wired it in anyway, on the call that the measured gaps below are known,
documented, and small enough to ship against being blank rather than the
review's original "quietly wrong" concern about the gaps being invisible.
`site/build_circ.js` (new) generates `window.CIRC` the same way — see "The
data" above for the encoding and the one gap left (boot size).

The blocker this README used to record — round identity — is solved. `D.history`
stores a round per PERSON, so a partner is not in their own row, but the round's
identity is recoverable: two people on the same side share a tournament, a round
label and an opponent set. Rounds where that key is held by three or more people
are ambiguous and get skipped and counted (6,072 of them) rather than guessed.

What is left, all of it measured rather than suspected:

- **School-pair rounds run ~5% light** — 366 for Los Altos vs Nueva against 386
  from SQL. Two causes: the skipped ambiguous rounds, and school identity being
  known only for open-division debaters, so a mixed entry is dropped rather than
  attributed.
- **The board keeps 400 pairings**, which makes the 3+ and 4+ gate settings
  unreachable and distorts the "most lopsided" view, since those gates need the
  long tail the truncation removed.
- **The conversion board takes the top 120 by absolute kills**, so debaters with
  a high conversion RATE on fewer kills can never appear even though the view
  sorts on rate.
- **An upset is pushed once per qualifying partner**, so a round can appear
  twice on the board.
- `MAX_SCHOOLS = 300` silently truncates the by-top-five-rating pool, and is the
  only thing keeping `i*1024+j` in range.

The aim that was wrong, and worth not repeating: the original goal was to
*reproduce the snapshot* — `sn` at exactly 192 schools, `sp` at 936 pairs. That
is unreachable and pointless, because the snapshot describes a smaller,
differently-scoped archive. What has to carry over is the RULES, and the app
prints them in its own footer: 150-point upsets, a 40-round gate, 12 chances
before a conversion rate is shown.

**CIRC is now built** by `site/build_circ.js`. Its Louvain pass is
order-dependent by nature, so it gives *valid* communities rather than the old
snapshot's exact ones (18 at 0.658 modularity on the current, larger graph,
against the snapshot's 12 at 0.6007) — "The data" above has the full writeup
and the one thing still open, boot size.

## Hosting

The site is fully static — no server, no API, no build step at request time.

| | raw | gzip |
|---|---:|---:|
| `index.html` | 468 KB | 118 KB |
| `support.js` + React | 212 KB | 66 KB |
| `search.js` | 32 KB | 12 KB |
| `bundle-core.js` | 5.09 MB | 1.65 MB |
| `bundle-history.js` | 2.15 MB | 656 KB |
| `bundle-circ.js` | 849 KB | 412 KB |
| `bundle-riv.js` + `bundle-agg.js` | 123 KB | 45 KB |
| **total** | **8.5 MB** | **2.81 MB** |

Those are the **scoped** build the design was drawn against; an unscoped one is
about twice the size, and the shape of the table is what matters here rather
than the absolute numbers.

**1.17 MB of that was `search.codes` and `search.rounds`, which nothing on this
site reads** — team codes and the round table, for kinds `find()` has no
contract for and `search.js` never indexes. `build_data.js` now drops them from
`bundle-core.js` (they stay in `data/bundle.json`). Measured on the unscoped
build: raw **11,108 KB → 9,928 KB**, gzip **3,395 KB → 2,999 KB**, i.e. **396 KB
off the first load** of the one file the first paint waits on. That is worth
more than either transfer-layer change tried below, both of which measured flat.

**GitHub Pages fits comfortably.** The limits are 1 GB published, 100 MB per
file and a soft 100 GB/month of bandwidth; the site is 8.5 MB, the largest file
is 5.09 MB, and 100 GB is about 35,000 full first loads a month. Pages serves
gzip but not brotli (checked against a live Pages response), so 2.80 MB is the
real first-load number — brotli would be 2.11 MB.

`deploy.sh` builds locally and force-pushes to an orphan `gh-pages` branch. The
build cannot run in CI: it reads `data/bundle.json`, which is 16.8 MB, gitignored
and reproducible only by running the engine. The orphan branch keeps exactly one
commit, so republishing does not accumulate 8.5 MB of history in the monorepo,
and nothing generated lands on `main`.

### Speed, measured

Time to the first painted table row, Chromium, throttled, gzip on, median of 5–7
loads:

| | 20 Mbps | 5 Mbps |
|---|---:|---:|
| as built | 1.69 s | 5.48 s |

**The page is download-bound, not scheduling-bound.** `bundle-core.js` is 1.65 MB
gzipped and lands at 1.23 s / 4.65 s; everything after it — parse, first render —
is about 450 ms. Two transfer-layer changes were tried and both measured flat, so
neither shipped:

- **`<link rel=preload>` on the data files.** Looks obviously right and does
  nothing. The data `<script>`s are literal tags in the raw HTML inside
  `<helmet>`, so Chrome's preload scanner already starts all five at ~60 ms; the
  preload only pushed React behind them and was slightly *worse* at 5 Mbps.
- **`fetchpriority="low"`** on `bundle-riv.js` and `bundle-circ.js`, to let the
  three files the first paint waits on win the bandwidth. `bundle-core` finished
  at 4.67 s against 4.65 s — no effect.

What did ship is emitting the data as `JSON.parse("…")` rather than an object
literal: **110 ms → 79 ms (1.40×)** on `bundle-core.js` in V8, for +14 KB
gzipped, because V8 has a dedicated JSON parser and the JS parser is slower on
the same bytes. Small against a 1.7 s load, and it scales with CPU rather than
bandwidth, so it is worth more on a phone than on this laptop.

**The real lever needs an app change.** 31% of the transfer is not needed to
paint at all:

| not needed for first paint | gzip |
|---|---:|
| `season_ranks` + `judges` + `judge_hist` + `school_series` in `bundle-core.js` | 436 KB |
| `bundle-circ.js` + `bundle-riv.js` | 446 KB |
| **total** | **882 KB of 2.80 MB** |

The app gates its first render on `window.B && window.H && window.AGG`, and the
sections that read the deferred data — Judges, Eras, Circuits, Rivalries — are
all behind the command palette. Splitting them out would cut roughly a third off
first paint. It was **not** done here because it needs a guard on the app side:
`B.judges` and `B.season_ranks` are read without a presence check, so a reader
who opens Eras before the second file lands would hit `undefined` rather than an
empty state. That is an edit to the design's own JS, which everything else here
deliberately avoids.

Alternatives, if it matters later: **Cloudflare Pages** and **Netlify** are the
same free static hosting with brotli (2.11 MB) and a better CDN. The **VPS**
needs no free domain for this — `claudegreenleaf-oss.github.io` is already free
and HTTPS. Use the VPS only if a custom domain matters; a domain is the cost
either way, and `js.org` is the free-subdomain route if not.
