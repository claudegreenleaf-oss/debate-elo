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

## Natural-language questions, and why no model ships

`npdl_elo/ask.py` answers questions like "best winrate in 2019 of a partnership",
"highest speaks from Tim Zhu" and "vesta thomas MLK round 3 opponents". It is a
slot-filling parser over a vocabulary **discovered from the schema** (`vocab.py`), so
"winrate", "win pct" and "record" all reach `win_pct` without being enumerated, and a
new column becomes askable the moment it exists. `plan.explain()` returns the
interpretation — show it, because a wrong filter looks exactly like a right one.

Measured on **782 questions / 3,175 labelled slots** (`data/question_suite.json`),
templates split so none appears in both train and test:

| slot | n | accuracy |
|---|---|---|
| intent | 760 | 99.7% |
| rounds threshold / season / division | 215 | 100% |
| metric | 724 | 98.2% |
| subject | 728 | 94.4% |
| limit | 102 | 92.2% |
| school | 61 | 91.8% |
| direction | 583 | 90.1% |
| **held-out test split** | **1,148** | **95.9%** |

### The embedding question is settled: no model ships

Five models were tested — MiniLM-L6, E5-large-v2, potion-base-8M, potion-retrieval-32M,
plus a distilled static lexicon. The decisive experiment tuned a confidence-margin
threshold on train and scored it on held-out test:

| parser state | metric accuracy | best embedding gain on TEST |
|---|---|---|
| before parser fixes | 69.5% | **+1.47 points** |
| after parser fixes | 98.2% | **−0.09 points** |

**The embedding's entire value was compensating for parser bugs.** Fixing them was worth
about +7 points; the model was worth +1.47; once fixed it is 7.6 MB of bundle for a net
loss. The bugs were: identity columns admitted as metrics (`team`, `school`), a subject
word stealing the metric slot ("speaker"), a comparator leaving "least" behind and
flipping the direction, multi-word metric names never matching ("strength of schedule"),
and `seasoned` stemming into the `seasons` column.

If it is ever revisited, **`potion-base-8M` is the model** — 7.6 MB int8, 256-dim, a
static token lookup with no transformer and no ONNX runtime, implementable in ~20 lines
of JS, and it scored higher standalone than MiniLM at a third of the size. Dense vectors
for entities remain wrong at any size: 38,355 short proper nouns have no semantics, and
384-dim int8 for all of them is 14.7 MB. FAISS and hnswlib solve a scale problem this
corpus does not have.

Two rules in the parser are load-bearing and measured, so do not "simplify" them:
- **One primary slot per span**, or a subject word fills the metric too (−8 points).
- **Except intent and direction**, which a superlative genuinely co-expresses; forcing a
  choice there costs 19 points of direction accuracy.

## The displayed rating is now the SIMPLIFIED Elo

The engine behind every `elo`, `peak_elo`, rank, title and season table changed. It
is now five parameters: a K schedule (56 → 32 over τ=90), a side term (−10) and a
season regression (1.0). A team is the mean of its two debaters, both partners move
by the same delta on their own K, a 2-1 counts as two-thirds of a win. That is the
whole model.

Gone from the displayed rating: the speaks fusion, the speaker-point margin, partner
weighting and mismatch damping, panel and field weighting, elimination weighting, the
home-league adjustment, the school prior, and the monotone-result clamp.

**This is a deliberate accuracy loss.** Simple Elo scores 0.6350 against the
elaborate 0.6244 — 0.0106 nats, about 7.6% of all the headroom between a coin flip
and the entropy floor. It was chosen because the elaborate version's leaderboards did
not survive inspection. Do not "improve" it by reaching for a richer number.

**The elaborate model still exists, for the head-to-head calculator only.** That is
the one surface allowed to use everything — speaker-point features, the gradient
boosting engine, the experience gate. Its parameters are `data/elo_params_predict.json`
and it measures 0.6188. Nothing else on the page should use it, and it must never be
presented as a debater's rating.

### What changed in the numbers you already display

**`peak_elo` moved and it was previously wrong.** It used to be the running maximum
of the instantaneous rating. A running maximum never comes back down, so it kept
every high draw of noise permanently. Measured overshoot (peak minus final rating):

| career rounds | 1-4 | 5-9 | 10-19 | 20-39 | 40-79 | 80+ |
|---|---|---|---|---|---|---|
| old online peak | 76 | 81 | 80 | 72 | 73 | 87 |
| smoothed reference | 0 | 0 | 0 | 1 | 1 | 1 |

Flat across experience, which is the signature of selection on noise rather than of
anyone peaking and declining — so it sat ~80 points high for everybody. It is now
computed over a trailing eight-round average (`EloParams.peak_window = 8`).

**Title cutoffs moved with it** — twice over, since the scale also changed with the
engine. They were re-derived to preserve the original populations exactly:

| title | old cut | new cut | holders |
|---|---|---|---|
| GM | 1840 | **1746.6** | 303 (+15 ATGM = 318) |
| IM | 1775 | **1698.5** | 217 |
| FM | 1700 | **1630.7** | 516 |
| CM | 1620 | **1559.7** | 955 |

Nobody loses a title to a measurement fix. **Anything cached client-side against old
`elo`, `peak_elo`, ranks or title codes is stale and must be recomputed.**

**`elo_se`, `elo_rel` and `elo_lcb` were fitted for the previous engine.** They are
still published and still computed the same way, but the split-half curve behind them
was measured on the elaborate rating. Treat their absolute values as provisional; the
guidance above about `elo_rel` peaking around twenty rounds still describes the shape.

### Fields that were built and are NOT in the bundle

A batch time-dynamic Bradley-Terry model was built for the leaderboards, with a real
posterior, a conformally calibrated lower bound (measured coverage 93.2–96.9% across
record-length buckets) and cross-era drift bands. It beat the online rating on a fair
test. Its lists were rejected on inspection.

So `peak_posterior`, `peak_sd`, `peak_date`, `peak_lcb`, `rank_stat` and `drift_band`
**exist as database columns and are NULL, and are not in the bundle**. Do not build
against them. If they are ever turned back on, this section is where to look first.

Two findings from that work are worth carrying into any UI decision about
uncertainty:

- **The elite ordering is barely reproducible in any model** — split-half rank
  correlation over the top 100 runs +0.02 to +0.25 against a possible 1.0. Be
  careful about presenting fine distinctions between, say, #14 and #19.
- **Ranking by an uncertainty-discounted rating becomes ranking by attendance.**
  Pushed far enough to make the order reproducible, it correlates +0.93 with round
  count while predictive accuracy collapses. This is why the shipped list has no
  uncertainty term in its ordering, and why `elo_lcb` still must not be labelled a
  confidence bound.

## `D.search` — better inputs for the search you already have

The matcher does not need replacing. It answers in 0.08–2.4 ms over 32,000 entities
on a corpus of 24,505 strings, and swapping in FlexSearch/MiniSearch/Orama would add
a dependency and a build step to fix a speed problem that does not exist. What was
wrong was the **data** it ran on. Measured against the previous inputs, holding the
algorithm fixed (`reports/search_eval.json`, resolved names only):

| query shape | recall@1 before → after | recall@5 before → after |
|---|---|---|
| `katie doran` (full) | 81.3% → **83.4%** | 95.0% → **97.5%** |
| `doran katie` (reversed) | 0.2% → **39.9%** | 0.2% → **44.0%** |
| `kate doran` (nickname) | 27.0% → **59.5%** | 32.5% → **70.0%** |
| `k doran` (initial) | 30.3% → **31.4%** | 53.2% → 52.4% |
| one character dropped | 78.3% → **79.7%** | 93.3% → **95.6%** |
| diacritics typed plainly | 0% → **100%** | 0% → **100%** |
| **all shapes** | **34.1% → 41.9%** | **46.0% → 54.2%** |

`D.search` is 0.267 MB, 1.5% of the bundle. It carries **only what the page cannot
derive** — everything else was cut, because a first version shipped the whole folded
corpus at 4.32 MB (19.8%) for no benefit.

| key | what |
|---|---|
| `D.search.prom` | `{kind: {ref: [...], prom: [...]}}` — two parallel arrays per kind. Prominence 0–332. |
| `D.search.nicknames` | `{"alexander": ["alex","xander","sasha"], …}` — 64 entries. |
| `D.search.fold.punct` | `{"2019": "'", "00B4": "'", …}` — the punctuation map, by hex code point. |
| `D.search.prom_shape` | the weights behind `prom`, for display or re-derivation. |

### Four things to do with it

**1. Fold both sides, with the same function.** Replace `lc()` for search purposes:

```js
const PUNCT = new Map(Object.entries(D.search.fold.punct)
  .map(([hex, to]) => [String.fromCodePoint(parseInt(hex, 16)), to]));
function sfold(s) {
  return String(s ?? '').replace(/./gu, c => PUNCT.get(c) ?? c)
    .normalize('NFKD').replace(/\p{M}/gu, '')
    .toLowerCase().replace(/[^a-z0-9'\- ]+/g, ' ')
    .replace(/\s+/g, ' ').trim();
}
```

A fold applied to only one side is **worse than none** — it silently stops exact
matches working. Fold the query and the indexed name through the identical function.
This is what makes `Zoë Katz` findable as "zoe katz" and `Nathan O´Connor` (stored
with U+00B4 ACUTE as its apostrophe) findable at all.

**2. Strip the school before indexing a name.** `debater_ratings.name` is
`"Rhea Jain (Aisha)"`. Keep using `short()`; the school belongs in the *extra* field.
Folding the whole label makes it `"rhea jain aisha"`, so a school scores as part of a
person's name — that mistake cost 30 points of recall@1 when it shipped here.

**3. Index the derivable aliases yourself.** For a folded `"katherine doran"`, add
`doran`, `doran katherine`, `k doran`, plus the nickname swaps in **both** directions
from `D.search.nicknames`. These are pure functions of the folded name, which is why
they are not in the bundle. Note the alias forms are multi-word — if you store them
in one string, **do not join with spaces**, or they cannot be split apart again.

**4. Use `prom` as the kind bonus.** It replaces the flat `300/120/80/40/0`. The
per-kind floors are unchanged (debater 300 → judge 20) so "debaters first" still
holds, and within a kind it adds up to 12 points from rounds, rating and recency —
enough to order forty debaters named Chen by who is likely meant.

**`prom` is a tiebreaker and must stay one.** A substring score spans ~100 points and
steps 4 per character of match position. The first version of this used spans of
140–360, which made prominence the entire ranking and cut exact-name recall@1 from
84.3% to 56.2%. If a prominent entity ever outranks a better string match, the span
is too large.

**Context must not carry the kind bonus.** If you match against school/season/partner
text, score those hits *without* it. With it, debaters whose school is Palo Alto
scored 322 on the query "palo alto" while the school itself scored 186 — a
high-bonus kind hijacks a query aimed at a low-bonus one.

### Typo tolerance: build a SymSpell deletion index at load

The evaluation's `typo` row read 0% for both variants and measured **nothing** — a
substituted character defeats substring and subsequence matching by construction, and
the harness never modelled the phonetic tier. Measured properly, with a deletion
index:

| edit in the query | recall@1 without → with | recall@5 |
|---|---|---|
| substitution (`chatwih`) | 0.0% → **72.1%** | 0.0% → **80.2%** |
| deletion (`chatwn`) | 65.7% → **71.9%** | 76.9% → **80.2%** |
| transposition (`chatwni`) | 2.7% → **72.2%** | 2.9% → **80.2%** |

The trick (Garbe's SymSpell): precompute the **deletions** of every indexed term. A
substitution, transposition *or* insertion in the query shares a deletion with the
correct term, so a delete-only index catches all four edit types — about 1,870× faster
than a BK-tree at distance 3. Build it once at load over the folded names and their
tokens; do not ship it, it is 1.6M postings.

```js
function deletes1(t) {                    // distance-1 deletions
  const out = new Set([t]);
  for (let i = 0; i < t.length; i++) out.add(t.slice(0, i) + t.slice(i + 1));
  return out;
}
```

**Verify candidates with Damerau distance, not plain Levenshtein.** A transposition is
one Damerau edit and *two* plain ones, so a plain-Levenshtein check rejects every
transposed query the index correctly surfaced — that mistake made transposition recall
read 3.4% with the index against 3.4% without it, and the index looked useless when the
checker was discarding the answers. Optimal string alignment is enough:

```js
if (i > 1 && j > 1 && a[i-1] === b[j-2] && a[i-2] === b[j-1])
  cur[j] = Math.min(cur[j], prev2[j-2] + 1);
```

**Do not use a phonetic algorithm here.** Beider-Morse is the better matcher in general
but its rules are Russian, Polish, German, Hebrew, French and Spanish, and this corpus
is heavily South and East Asian (Javangula, Sukumar, Zheng, Kankanala, Mahalingam).
European pronunciation codes would be guessing at most of these names. Edit distance is
language-agnostic and measures better.

### `D.search.rounds` — elimination rounds are searchable entities

4,239 rows of `[match_id, tourn_id, bracket, gov[], opp[]]`, where `bracket` indexes
`D.search.rounds.bracket_names` (`finals`, `semifinals`, …) and `gov`/`opp` are person
id arrays. Render the label yourself from `tourns`, the bracket name and `byId` — that
is why only ids ship; the text form cost 1.25 MB and repeated the same words four times.

Tabroom labels elimination rounds with a **bare ordinal** (`"6"`, `"9"`), so the bracket
name is derived from how many rooms the round ran, exactly as `roundName()` does, with
partial breaks rounding **up**. Search it for "cal parli octofinals" or "berkeley
finals".

**Prelims are deliberately excluded.** 52,651 rated matches, only 4,239 elimination
rounds; the other 48,000 are "Round 3 at a local", which nobody searches for by name
and which would cost roughly twelve times the bundle. A prelim is still reachable
through either debater's round history.

Prominence sits below tournaments and above judges, so a round can never outrank the
people in it.

### `D.search.codes` — Tabroom entry codes for teams

8,551 rows of `[person_a, person_b, "code|code"]`. These are what a **pairing sheet**
calls a team — `"dalton gl"`, `"ae kwong goldman"` — so they are what somebody reading
one types, and they exist nowhere else in the bundle. Index them as team aliases.

Joined on **person ids**, not on the team label: `partnerships.team` is built from full
names ("Ethan Park & Taylor Luna") while `entries.name` is surnames ("Park & Luna"), so
a string join silently matches nothing. Only the forms that add something beyond school
plus surnames are shipped — the rest duplicated data already in the bundle and cost
0.6 MB.

### What is not fixed

- **Typo recall tops out at ~72% / 80%,** not 100%. At edit distance 1 a name one
  character from another real name is genuinely ambiguous, and the corpus has many
  (Chen/Chan/Shen). Distance 2 would raise recall and cost precision; it was not
  measured.
- **Surname-only queries got marginally worse** (15.0% → 14.4% recall@1). That is
  mostly a metric artefact: prominence promotes the *prominent* Chen while the
  harness target is a *random* Chen. For a real user this is the desired behaviour,
  but it is not a measured win and should not be claimed as one.
- **969 debaters have no resolved forename**, so their "full name" is a bare surname
  shared with dozens of people and no engine can rank one first. They are excluded
  from the resolved-only table above. `name_certain` is now 0 for all of them
  (previously 189 surname-only names were wrongly marked certain), so the page can
  render them as provisional.
- **Teams have no `prom` row.** Their key is the team name, 9,877 long strings and a
  quarter of the payload, for the least useful class to rank — order them by
  `pair_elo` and `rounds`, which you already have.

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
