# Tabroom pairing, seeding and bracketing — reverse-engineered specification

What Tabroom actually does when it pairs a round, computes seeds, breaks a
field, builds an elimination bracket and assigns judges — written from the
source rather than from folklore, so that it can be reimplemented and checked.

**Source.** `github.com/speechanddebate/tabroom`, commit `e3f3cd9cd2297d7a671926465e4affd8076d7a49`
(2026-07-24). Every claim below cites `file:line` in that tree. The repo is
actively maintained, so citations are only meaningful against that hash.

**Other repositories, assessed.**
`neelr/tabroom-private-api` is a 2019 Vercel search proxy - nothing about
pairing. `BrandonE/tabroom-docs` is Mashery I/O Docs; its `tabroom-v2.json`
describes three tournament-search endpoints and nothing about seeding.
`speechanddebate/mason-docker` is the Apache/mod_perl/Mason runtime image, with
neither the code nor a database - but it is the route to running Tabroom's own
seeding against synthetic data, which would give exact ground truth instead of
values inferred from published result sets. See section 13.

**Why the legacy repo.** `speechanddebate/indexcards` is a partial rewrite: it
carries `api/helpers/pairing.js` and a thin `api/services/tab/`, but the tab
logic has not moved. Legacy is authoritative.
`neelr/tabroom-private-api` is a 2019 Vercel search proxy with nothing
relevant to pairing.

**Scope.** Two-team debate (`event.type = 'debate'`, which covers parli, LD,
PF and Policy — they share one code path). Congress (`pair_congress.mas`) and
WUDC/BP (`pair_wudc.mas`) are separate engines and are out of scope.

---

## 1. Dispatch: which engine runs

`web/panel/round/panel_master.mhtml:900-990` selects the engine from
`event.type` first, then `round.type`:

| condition | engine |
|---|---|
| `event.type = 'congress'` | `pair_congress.mas` — out of scope |
| `event.type = 'wudc'` | `pair_wudc.mas` — out of scope |
| tourn setting `nsda_district` and `round.name < 3` | `pair_preset.mas` |
| tourn setting `nsda_nats` and elim/final/runoff | `nsda/auto_debate.mas` |
| `round.type = 'prelim'` | `pair_preset.mas` |
| **everything else — INCLUDING `highlow` and `highhigh`** | **`pair_debate.mas`** |

**Read that last row carefully.** The `else` branch at `:982-989` is not just elims:
it catches `highlow` and `highhigh`, i.e. **every powermatched prelim**. Only
`round.type = 'prelim'` (preset rounds) goes to `pair_preset.mas`. Describing the
fall-through as "elim, final, runoff" is the single most expensive error in the
history of this document — it sent the port at `pair_powered.mas` for hours.

`pair_powered.mas` is **disaster-mode only**. Its primary call site in
`pair_debate.mas:14-20` is commented out under a condition named
`nobody_today_still_does_not_work`, and it is otherwise reached from three failure
paths (`:171`, `:363`, `:732`). Do not port against it — see section 5.

Note also that the two NSDA rows are **tournament settings**, absent from public
dumps (882/882 debate events carry `settings: null`), so which engine ran is not
always recoverable. 1070 rounds in the corpus are rounds 1-2 typed highlow/highhigh,
exactly the region `nsda_district` reroutes; goal 1 measured its predicted signature
(first powermatched round 16.4% against 41.4% for later rounds) and capped the
exposure at about 4.8% of rooms.
The same dispatch is reachable unattended through the auto-pair queue at
`web/api/auto_queue.mhtml:300-370`.

`round.type` is the single most important field for prediction, and it is
public. Observed values across the 806-tournament corpus:

| `round.type` | count | meaning |
|---|---|---|
| `highlow` | 5,205 | powermatched, top of bracket meets bottom |
| `prelim` | 4,858 | preset — not powermatched |
| `highhigh` | 2,141 | powermatched, top of bracket meets top |
| `elim` | 1,455 | elimination bracket |
| `final` | 326 | final round |
| `runoff` | 10 | runoff |

`preset` and `snaked_prelim` also exist as types and are collapsed to `prelim`
for tiebreak purposes (`web/funclib/tiebreak_types.mas:43-49`).

---

## 2. What is publicly recoverable

Everything below is driven by `download_data.mhtml`, which is **open with no
login** — verified live, HTTP 200:

```
https://www.tabroom.com/api/download_data.mhtml?tourn_id=<id>
```

`web/api/download_data.mhtml:47` sets `$public = 1` unconditionally and only
`undef`s it for `owner`/`tabber` permissions (`:149-151`) or internal backup
calls (`:55`). **A logged-in competitor gets exactly what an anonymous caller
gets** — your own session buys nothing.

`event_id` / `round_id` / `category_id` scoping exists but only on the
authenticated path. On the anonymous path (`:165-168`) only `$tourn` is
populated, so `?event_id=` fails the `(not defined $event)` guard at `:186`
and returns *"No such event was found"*. **Anonymous callers must fetch the
whole tournament.** At NPDL parli scale that is acceptable — across 806 cached
dumps: median 0.69 MB, p90 6.3 MB, max 26 MB.

| input the engine needs | public? | where |
|---|---|---|
| entry list, IDs, codes, school | yes | `schools[].entries[]` |
| pairing method per round | yes | `round.type` |
| prior results, sides, speaks | yes | `rounds[].sections[].ballots[]` (`side`, `scores[]`) |
| tiebreak set and priority order | yes | `result_sets[tag=seed].result_keys[]` |
| tournament start (drives the coinflip) | yes | `start` |
| **round / event settings** | **no** | `round.settings` is `null` — stripped |
| **break size** | **no** | event setting; inferable from count of pre-created elim rounds |

The stripped settings are the central risk. Everything in §5.4 marked
*(setting)* has to be inferred from observed behaviour rather than read.

---

## 3. Seeding and tiebreaks

The seeding engine is `web/tabbing/results/order_entries.mas` (4,071 lines).
It returns entries bucketed by place, plus per-entry tiebreak values.

Tiebreaks are rows in the `tiebreak` table (`web/lib/Tab/Tiebreak.pm` — an ORM
stub; all logic lives in `order_entries.mas`) belonging to a `protocol`. Each
has `priority`, `count` (`all` / `previous` / `specific` / a round type),
`multiplier`, and high-low drop controls (`highlow`, `highlow_count`,
`highlow_threshold`, `highlow_target`). `child` chains one protocol into
another for composite tiebreaks; composites of composites are refused
(`order_entries.mas:57-75`), as are composites on `opp_seed`, which would be
self-referential (`:77-90`).

A tiebreak only applies to a round if its `count` matches the round type, or
is `all`/`previous`, or is `specific` with `count_round` equal to the round
name (`tiebreak_types.mas:110-125`).

Published tags decode as a name plus a scope suffix — `Pm` is prelims
(`order_entries.mas:1475`). So the Stanford set
`WinPm → PtsPm -1HL → PtsPm -2HL → PtsPm → OSdPm → RandPm → Ballots` reads as:
wins, then speaker points dropping one high-low pair, then dropping two, then
raw points, then opponent seed, then the coinflip, then ballot count.

Values are summed as `tier_total += total × multiplier`
(`order_entries.mas:3629`) and displayed at `digits` decimal places, which is
a per-set maximum — hence the same underlying integer appearing as `6.68` in
one tournament and `519.96` in another. Ordering uses the raw integer.

### 3.0 ORDERING USES THE RAW INTEGER — and what that costs if you forget

**This is the single most expensive line in this document to misread.** State
it operationally, because as a bare sentence it is a fact nobody acts on:

> **NEVER ROUND INSIDE THE ENGINE. ROUND AT COMPARISON TIME ONLY.**

The sequence in the source is:

1. `tier_string()` (`:4057-4069`) builds the sort key from
   `Math::Round::nearest(1, tbs) / 100` — `tbs` is in centipoints, so this is
   the **raw integer** at full precision;
2. places are assigned by comparing consecutive `tier_string`s (`:3983-3993`);
3. **only then**, at `:3997-4007` and inside the same loop iteration, does
   `tbs` get divided by 100 and passed through
   `Math::Round::nearest(1/10**tb_digits)`, in place.

So the number the engine ORDERS on and the number Tabroom PUBLISHES are
different objects, and the second is a lossy function of the first.

**The worked example, measured.** An agent rounded inside `points_total` to
make `PtsPm` agree with published values. `PtsPm` went to 100.0% — and
`OSdPm` **collapsed from 71.4% to 12.6%**, because rounding manufactured ties
the ordering does not have, and every opponent seed referencing an entry in a
manufactured tie block moved. A dependent metric caught what the target metric
rewarded. Keep `OSdPm` in view whenever you touch points.

**TRUNCATE-VERSUS-ROUND ON THE PUBLISHED SIDE IS OPEN, NOT SETTLED, AND NO
CURRENT INSTRUMENT CAN ANSWER IT.** This paragraph previously asserted, on my
authority, that truncation was old-generation behaviour and rounding current.
**That was withdrawn by the agent who supplied the evidence, and I am recording
the withdrawal rather than the claim.** Two reasons, both worth keeping:

1. The supporting samples were **hand-picked**. Characterised in full, the 651
   unexplained points / `opp_seed` / `opp_wins` values are **81.9% large and
   two-sided** — 352 above +0.05, 181 below −0.05, only 83 at the +0.01 a
   truncation rule predicts. Real `POSd` cases run from −6.8 to +7.6. A
   one-hundredth formatting rule cannot produce that.
2. **The rig structurally cannot see the quantity in question.** `_probe.mas`
   reads `$entries{"tbs"}` after `order_entries.mas` returns, which is *after*
   the `nearest()` at `:4002-4005`. Truncating an already-rounded value is a
   no-op, so "published truncates" scored 0 in all three tag generations — not
   because it is false but because the instrument is blind to it. Answering it
   needs a hook before `:3999`, i.e. patching `order_entries.mas` and giving up
   the verbatim guarantee.

What IS established from source, and is enough to work with: the reduction that
matters happens **upstream**, at `Math::Round::nearest(1/10**tb_digits)`
(`:4002-4005`), and `generate_results.mhtml:339-340` then merely
`sprintf("%.2f", …)` the already-reduced value. So **a comparator should model
the published number as ROUNDED TO `tb_digits`, and apply that at comparison
time only.** Applying a truncation at the wrong stage manufactures ties.

The `9.1887 → 9.18` example this section used to cite is **unexplained** under
the current reading and should be treated as an open observation rather than as
the statement of a rule.

### 3.1 The coinflip tiebreak is not random — verified

`order_entries.mas:2927-2936`, internal name `coinflip`, published tag `Rand`
(`:1329`):

```perl
# This is only semi random; product of the date epoch and
# the random entry ID's last four digits.  But it will be
# the same every time this function is run and random
# enough in that it cannot be pre-guessed easily.
my $random_seed = $entry * $seed;
$total = substr($random_seed, -8, -3);
```

with `my $seed = $tourn->start->epoch;` (`:34`). Therefore:

```python
coinflip(entry_id) = int(str(entry_id * tourn_start_epoch_utc)[-8:-3])
```

`tourn_start_epoch_utc` is the dump's `start` field read as **naive UTC**, with
no timezone conversion — solved by brute-forcing the offset over ±36 h at 1 s
resolution and finding exactly one candidate, at offset 0.

**Verified: 72,978 of 72,992 published values across 266 tournaments —
99.981% exact.** All 14 misses fall in a single tournament (Jack Howe, id
33098) whose other 907 values matched, consistent with a few entries edited
after the seed was published.

Both inputs are public. The source comment asserting it "cannot be pre-guessed
easily" is wrong. This matters more than the pairing shuffles in §5.6, because
this is the *final* tiebreak — it decides seeds, and therefore breaks and
bracket positions, whenever entries tie through every prior level.

---

## 4. `make_pairing_hash.mas` — the shared state builder

`web/funclib/make_pairing_hash.mas` (460 lines) builds the two structures every
pairing engine consumes: `%entries` (per-entry state) and `%precluded`
(who may not meet whom). Given `round_id`:

**Seeding round** (`:37-47`) — the highest-numbered round below this one that
exists. Absent one, the round is unseeded and pairing is preset.

**Side lock** (`:22-33`) — `round.setting('sidelock_against')` names a round to
lock against. With no setting, the default is
`$side_locked++ unless ($round->name % 2)`: **even-numbered rounds are
side-locked** against the previous round, odd ones are free. `no_side_constraints`
(event setting) disables it entirely.

**School identity** (`:105-120`) — normally `entry.school`, but overridden by the
school setting `pairing_school` (co-ops), replaced by `school.region` when
`ncfl` or `region_constrain` is set, and replaced by the entry's own id when
`school_debates_self` is set, which makes every entry its own school and so
disables the constraint.

**Per-entry fields** — `wins`, `seed`, `seed_nowins`, `opp_wins`, `opp_ballots`,
`opp_seed`, `next_tb`, `aff_count`, `neg_count`, `last_side`, `sidedue`,
`pullup`, `pulled_up`, `got_pullup`, `placement`, plus
`oppseed = tot_opp_seed / n_opp` and `SOP = oppseed + seed` (`:373-378`).

`sidedue` is computed only against the side-lock round (`:349-360`) as
`($side % 2) + 1` — 1 becomes 2, 2 becomes 1 — and is `0` when not side-locked.

**Pullup bookkeeping** (`:328-346`), only for `highlow`/`highhigh` rounds:
`pulled_up++` when your record was below your opponent's, `got_pullup++` when
above.

**Preclusions** (`%precluded`):
- met before — `precluded{entry}{opponent} = 1` (`:307`)
- already had a bye — `precluded{entry}{-1} = 1` (`:303-305`)
- same school — every pair within a school id (`:384-412`), skipped entirely
  when `school_debates_self` is set
- hybrid strikes are folded into the school group unless `hybrids_can_hit`
  (`:394-404`)

---

## 5. Powermatched prelims — `pair_debate.mas`

> **This section was previously written against `pair_powered.mas`. That was wrong.**
> `pair_powered.mas` is a disaster-mode fallback. Its primary call site in
> `pair_debate.mas:14-20` is commented out under a condition literally named
> `nobody_today_still_does_not_work`, and it is otherwise reached only from three
> failure paths (`:171`, `:363`, `:732`), the last firing only when some entry ends
> with `opponent == 0` or `-999` (`:696`). The engine that pairs real highlow and
> highhigh rounds is **`pair_debate.mas`** (1878 lines). The text below describes
> that engine and is verified against an oracle built by extracting its ten pairing
> subs verbatim.

### 5.1 It is a CONSTRAINT engine, not a scoring engine

`pair_debate.mas` contains **zero** numeric literals of 9+ digits and **zero**
occurrences of the string `penalty`. There is no opponent-score matrix and no
weighting. `hasconflict` (`:1654-1668`) is a plain binary lookup into `%precluded`
returning 0 or 1. Same school and prior meetings are HARD constraints, not costs.

(Anyone porting from `pair_powered.mas` will bring across 1e18-scale penalty
arithmetic and an IV/NV precision problem that does not exist here.)

### 5.2 The defaults trap — `:45-57`

Omit these three lines and `pairbracket` fails **100%** of the time:

```perl
$pullup_method     = "sop" unless $pullup_method;
$powermatch_method = "sop" unless $powermatch_method;
$powermatch_method = "highhigh" if $round->type eq "highhigh";
```

Note the third: `round->type` and `powermatch_method` are **not independent inputs**.
`setbracket` tests `$round->type` (`:774`) while the bracket-walk start tests
`$powermatch_method` (`:388`), and `:55-57` is what ties them together. Applying the
defaults takes the clean-pair rate from 0% to 95%.

### 5.3 The bracket walk and the escalation ladder — `:390-405`, `:410-574`

Walk win-brackets from `hibracket` down to 0 — or start at 0 for highhigh (`:388`),
because `setbracket:774-783` dumps every entry into one bracket in that mode. Per
bracket the source documents a five-step ladder:

1. `setbracket` fills the bracket: everyone with `wins >= $winbracket` who is still
   unpaired (`:799`, note `>=` not `==`), then pulls up until the bracket is even.
2. `pairbracket` tries a clean high-low pairing honouring every constraint. On
   success the bracket is done.
3. On failure, `justmakeitwork` — up to 20 attempts (`:469-473`) — keeps the right
   teams in the right bracket but allows skew inside it.
4. Still failing, pull up a **different** team via `pullup` and retry the whole
   bracket.
5. If even that fails, `setbracket` collapses the bracket with the next one down.

**How `pairbracket` actually pairs inside a bracket:** a literal HIGH-LOW. Walk the
bracket by SOP ascending and give each team the worst still-available legal opponent
(SOP descending). It is bracket geometry, not a weighted matching — there is no score
being minimised anywhere in this engine. School, rematch and side are hard constraints
that remove candidates from the walk, not costs that bias it.

And the step that is easy to miss: at the BOTTOM bracket there is nothing below, so
`:550-567` collapses **UPWARD** — it unpairs every entry with `wins <= $collapse_up`
and re-pairs bracket 0. That is the opposite direction from every other collapse.

### 5.4 How often each step is actually needed

Measured on 1200 synthetic fields / 4525 brackets:

| stratum | clean | reached jmiw | jmiw rescued | pullup retry | upward collapse |
|---|---|---|---|---|---|
| even, clean | 100% | 0% | – | 0% | 0% |
| odd (BYE) | 99% | 1% | 100% | 0% | 0% |
| highhigh | 99% | 1% | 100% | 0% | 0% |
| **side-locked** | **69%** | **37%** | **9%** | **17%** | **9%** |
| pullup-heavy | 100% | 3% | 100% | 0% | 0% |
| tight schools | 99% | 4% | 100% | 0% | 0% |
| rematch-saturated | 97% | 7% | 31% | 2% | 0% |
| ALL | **95%** | 9% | 25% | 2% | 1% |

`pairbracket` alone is 95% of the engine. **Side-locked rounds are the entire
difficulty** — and side constraints apply on even-numbered rounds, so roughly HALF of
real rounds are in that column. Plan against the side-locked row, not the average.

The `pullup_nobody` branch (`:522-528`) never fired once across 1200 fields.

### 5.5 `justmakeitwork` gates its own escape hatch — `:1769-1784`

The reason it rescues 100% of brackets everywhere except side-locked rounds, where it
rescues 9%:

```perl
if ( $side_locked and $bracket{$key}{'side'} == $bracket{$oppkey}{'side'} ) {
    push @same_sides, $oppkey;      # remember it as a fallback
    next OPP;                       # but refuse it for now
}
...
if (scalar @same_sides && $pullup_minimize && ...) {
    my $oppkey = shift @same_sides; # ONLY reachable if pullup_minimize is set
```

It builds a pool of same-side candidates to fall back on and then **discards that pool
unless `$pullup_minimize` is true** — a setting nominally about minimising PULLUPS,
with no relationship to sides. With the default (unset) it fails holding its own answer.
Measured: jmiw rescue 5% with the setting off, 70% with it on.

`bracket_pair:1622-1629` has the twin of this relaxation but gates it on
`not defined ...{'opponent'}`, and `:459` initialises every bracket member's opponent
to `0` — defined. **That branch appears to be dead code.**

### 5.6 The BYE pseudo-entry — `:272-306`

Inserted when `$entry_count % 2`, where `$entry_count` is recomputed at `:167` AFTER
the `autobye_nojudge` deletions, so autobye can flip parity and create or remove it.
The bye is entry **-1** (an integer, not the string `"BYE"` — that is pair_powered),
with `wins = 0`, `bracket = 0`, `SOP = entry_count * 2`, and `oppseed = 1`,
`opp_wins = entry_count + 1` purely to stop it being pulled up. `sidedue` is set only
under side lock: 2 by default, 1 when `aff < neg`.

Under **highlow** its seed becomes `top_ofer_seed - 1` (`:301-304`) — the BEST seed.
**But that does not mean the bye goes to the lowest-ranked team.** Because it also
carries `wins = 0` it sits in the BOTTOM win bracket and can only meet entries there;
best-seeded within that bracket, the fold hands it that bracket's worst seed, which is
**mid-field overall**. Measured over 300 odd fields: under highlow the recipient is
mid-field (mean 54th percentile, worst-seeded in only 18/300); under highhigh, where
every entry is in one bracket, it really is the worst seed (296/300).

> Reading an assignment tells you the value; it does not tell you the **reachable set**.

#### The MECHANISM above is confirmed. The CONSEQUENCE is corrected on real data.

The `mid-field overall / 54th percentile` figure was measured on **synthetic**
fields. Re-measured against real Perl on **real rig-seeded fields** — 157 odd
cases, the recipient read directly out of the engine's own output:

| | real fields | synthetic (the figures above) |
|---|---|---|
| **highlow**, recipient's mean seed percentile | **94.3%** (n=147) | 54% |
| **highlow**, recipient is worst-seeded | **96/147** | 18/300 |
| **highhigh**, mean percentile | 99.3% (n=11) | ~99% |

**The mechanism is exactly as described** and is confirmed, not overturned:
146/157 recipients carry `wins = 0`, i.e. they sit in the bottom win bracket,
and within that bracket the recipient sits at the **83.9th percentile** — the
fold does hand the bye that bracket's worst-ish seed, precisely as the paragraph
above says.

**What changes is the step from there to "mid-field overall".** On real data
seed and win count are strongly correlated, so the bottom win bracket *is* the
tail of the field, and "worst within the bottom bracket" comes out near-worst
**overall**. The synthetic generator decorrelated seed from wins, which spread
the bottom bracket across the whole seed range and produced the 54%.

> **This is the "a number can be correct and its EXPLANATION wrong" trap in its
> synthetic-versus-real form.** Both measurements are correct about their own
> population. The synthetic one is not wrong arithmetic — it is a correct
> measurement of a field structure that does not occur. Any claim of the form
> "the fold hands the bye to X" has to name the population, because the fold
> consumes the seed/wins correlation and a generator that does not reproduce
> that correlation cannot answer the question.

For the product this is the user-visible form: **on real data the bye goes to
approximately the worst-seeded eligible team, not to a mid-field one.**

#### Verified against real Perl — the bye is not asserted, it is diffed

157 comparable odd cases, configuration equality asserted, sentinel rule live:

| | |
|---|---|
| bye RECIPIENT matches real Perl | **155/157 = 98.73%** |
| fold with the bye pair excluded | **10320/10368 = 99.54%**, 149/157 cases exact |
| side-locked highlow, recipient | **71/71** |

Two independent transcriptions of `:272-328` — the port's and the oracle's —
agree attribute for attribute on `wins`, `bracket`, `SOP`, `oppseed`,
`opp_wins`, the `top_ofer_seed - 1` / `entry_count + 1` split on round type, and
the `sidedue` census that excludes `-1` from counting itself.

**The preclusion set is a separate question from the fold, and it is worth
measuring separately.** Removing `precluded{entry}{-1}` entirely and changing
nothing else moves the bye recipient in **29/156 = 18.6%** of odd cases (and
2.76% of all pairings). So *which* entries are recorded as having had a bye is
worth up to 18.6% of recipients on its own — a derivation problem, upstream of
and independent from the fold that consumes it.


An entry that has already had a bye is precluded from it (`make_pairing_hash:305-306`),
verified respected 300/300. If every entry is bye-precluded the field is unpairable —
`min_possible_opponents == 0` and `:360-366` bails to disaster mode (verified 120/120).

---

### 5.6b RETRACTED — "why randomness barely matters"

> The section that stood here argued that randomness enters the powermatched engine
> only marginally and can be ignored. **That claim is wrong and is withdrawn.** It was
> written against `pair_powered.mas`, which is not the engine, and it understated the
> problem even there. The real engine draws an unseeded `int(rand(1000))+1` per entry
> and sorts on it, and resolves two further ties through Perl hash order — one of them
> in the MAIN path, not a fallback. Measured, randomness alone costs 1.6 points of
> rooms-exact and 9.8 points of whole-round-exact on real data.
>
> **Superseded by section 5b**, which measures it rather than arguing about it. The
> text is retracted rather than deleted so that a reader who remembers the old claim
> knows it was withdrawn, not lost.

### 5.7 Sides in powermatched rounds are deterministic

`pair_powered.mas:773-792`. After matching, sides are walked in **seed order**:

```perl
foreach my $entry (sort {$entry_seed{$a} <=> $entry_seed{$b}} keys %debates) {
    unless ($side_due{$entry}) {
        $side_due{$entry} = ($side_due{$opponent} % 2) + 1;
        $side_due{$entry} = ($sides++ % 2) + 1 unless $side_due{$entry};
    }
    unless ($side_due{$opponent}) {
        $side_due{$opponent} = ($side_due{$entry} % 2) + 1;
    }
}
```

An entry with a side obligation keeps it; its opponent takes the complement;
a pair with no obligation on either side falls to the **alternating counter**
`$sides++ % 2`, not a coin flip. The comment explains why: *"we snake the sides
so the good teams don't all end up aff and thus wreak havoc on the next round's
bracket."*

So gov/opp in a powermatched round is fully determined by the pairing plus seed
order. No randomness. (Contrast preset rounds, §6, where sides genuinely are
coin-flipped, and elims, §7.5, where they are flipped only when the teams have
not met.)

### 5.8 Attacking the shuffle: the computation is broken, the observation is not

An earlier draft of this document claimed the shuffle "cannot be cracked" on
the strength of a bias test. That was the wrong test — an LCG-driven
Fisher-Yates shuffle is unbiased *and* invertible — and the conclusion was
drawn too early. The corrected position is below.

#### 5.8.0 The PRNG is drand48, and it is broken

Verified against a real perl (5.34.1, List::Util 1.55), not assumed:

- **`rand` is drand48.** `srand(42)` then three draws gives
  `0.744525000061007, 0.342701478718908, 0.111085282444161`, reproduced exactly
  by the 48-bit LCG `x' = (0x5DEECE66D·x + 0xB) mod 2⁴⁸` seeded as
  `(42 << 16) | 0x330E`.
- **`List::Util::shuffle` draws from the same stream.** A single `rand()` call
  before it changes the permutation.

The state is therefore only **48 bits**, while a shuffle of `n` elements leaks
`log2(n!)` bits — 107 bits at n = 30. The state is massively over-determined by
a single observation, which makes this a textbook truncated-LCG recovery
problem, solvable by lattice reduction.

`tools/drand48_recover.py` implements it: invert the permutation to its swap
indices, express `s_k = A^{k-1}s_1 + C(A^{k-2}+…+1)`, and solve the resulting
simultaneous Diophantine approximation as a CVP via LLL + Babai. Measured:

| shuffle size | states recovered | time |
|---|---|---|
| 16 | 0/12 | — (`log2(16!)` = 44 bits, under-determined) |
| 20 | 7/12 | 0.12 s |
| **27** | **12/12** | 0.28 s |
| 40 | 12/12 | 0.46 s |

The median powermatched bracket in the corpus is **27**. Real Tabroom shuffles
are exactly at the size where recovery becomes reliable. **Given one observed
permutation, the stream is fully owned in under a second.**

#### 5.8.1 What is still missing: an observation

Nothing published exposes a raw permutation.

- **Section letters do not leak it.** Panels are created iterating
  `sort {$a <=> $b} keys %{$final_panref}` (`pair_preset.mas:1829`) — sorted
  key order, not post-shuffle processing order. This was the most promising
  channel and it is closed.
- **The pairing itself is lossy.** The observed rooms are the output of
  constraint filtering, greedy matching and a swap-improvement phase applied to
  the shuffled order — a many-to-one function of the draws.

Recovering a permutation from a published pairing is therefore an inversion
problem over the pairing algorithm itself: search the shuffle orders consistent
with the observed rooms. It is not obviously infeasible — only 26 draws need
pinning — but it requires the full port first and the search space is
unquantified.

#### 5.8.2 And a second barrier behind it: draw accounting

Even with the state recovered at time T, predicting a pairing at time T'
requires the number of intervening draws, which needs two facts about
deployment.

**Fact 1 — the stream is quiet inside a request.** A census of every `rand` /
`shuffle` / `srand` call site in the tree finds essentially all of them in tab
operations: pairing, judge assignment, breaks, congress/speech ordering,
fake-data generators. There is no `srand` anywhere, so Perl's internal drand48
(48-bit LCG, `x' = (0x5DEECE66D·x + 0xB) mod 2⁴⁸`) is auto-seeded once per
process by `Perl_seed()`.

**Fact 2 — the stream is violently noisy between requests.** The exceptions to
Fact 1 are ordinary web traffic. `web/funclib/generate_randomstring.mas`
consumes **one draw per character**, and is called on every login page render
(`user/login/login.mhtml:34`, `login_block.mas:6`, default `length => 8`), every
profile and console view at `length => 64`
(`user/login/profile.mhtml:14`, `console.mhtml:15`), plus password resets,
account creation and API key generation. Ballot printing shuffles
(`panel/report/ballot/debate.mas:43`) and the competitor flip tool consumes two
shuffles per flip (`api/flip_monitor.mhtml:137,150`).

Now the argument:

- **Intra-request recovery is possible but worthless.** `panel_master.mhtml`
  pairs many events and rounds in a single request, so their draws form one
  continuous quiet stream. State recovered from event A would constrain event
  B — but A and B are *published simultaneously*. Anything that constrains the
  state is released no earlier than the thing it would predict.
- **Cross-request recovery is not possible.** Between pairing round N and
  round N+1, the Apache child serving the pairing also serves logins (8 draws),
  profile views (64 draws) and flips. The number of intervening draws is
  unbounded and unobservable. Jumping an LCG forward by an unknown amount is
  cheap, but *testing* a candidate state requires observable output emitted
  before the target pairing, and there is none.

The obstruction is therefore informational, not cryptographic. The limiting
resource is observations, not computation — and the computation side is now
demonstrably free.

One deployment detail sharpens this and was nearly missed: **pairing runs from
cron, not from a user's browser.** `doc/conf/crontab:27` hits
`https://www.tabroom.com:8765/api/auto_queue.mhtml` every minute, alongside
`flip_monitor.mhtml` (`:26`) and `strike_card_process.mhtml` (`:25`) — both of
which also consume the RNG. Port 8765 is a separate listener whose vhost is not
in this repo (it lives in the deployment config). If it is a *separate* Apache
instance, its stream is advanced only by cron jobs, all of whose outputs are
eventually published — which would make draw accounting a bounded search rather
than an impossibility. If it shares the main prefork pool
(`doc/conf/mpm_prefork.conf`: `StartServers 5`, `MaxRequestsPerChild 10000`),
login salts drown it. **This is the single unresolved fact that decides whether
forward prediction is reachable**, and it can only be settled by observation
against production.

#### 5.8.3 Routes still open

Ranked by promise:

1. **`flip_monitor` as a live oracle.** It performs `List::Util::shuffle(1,2)`
   twice per auto-flipped panel (`api/flip_monitor.mhtml:137,150`) and records
   `side_auto_chosen` with a `side_chosen_at` timestamp. That is a published,
   timestamped bitstream from the same RNG that pairs rounds — 1 bit per flip,
   so ~48 clean consecutive flips would pin the state without needing to invert
   any pairing. Requires same-process locality; testable live.
2. **`pair_debate.mas:1296`** — `int(rand(1000))+1` per entry, used as the final
   sort key at `:1737`. Leaks ~10 bits per entry into observable ordering, but
   only where every prior tiebreak ties.
3. **Inverting a preset pairing** to its post-shuffle order (§5.8.1). Highest
   information content, highest effort, needs the port.

#### 5.8.4 Is it worth it?

Worth stating plainly: every other quantity in this document is already
deterministic — seeds (§3.1), sides in powermatch (§5.7), breaks and brackets
(§7), elim sides where teams have met (§7.5). A complete break of the RNG buys
only the **tie cases** in the powermatch score, plus preset rounds. Until the
tie rate is measured (§5.6), the value of pursuing routes 1–3 is unknown, and
that measurement is much cheaper than any of them. **Measure the tie rate
first.**

### 5.9a The ENTRY coinflip is CLOSED — verified against real Perl, and it is load-bearing

Distinct from the speaker-award coinflip below, which remains open. This one is
the `coinflip` tiebreak that feeds SEEDING, and therefore pairing.

`order_entries.mas:34` and `:2927-2936`:

```perl
my $seed = $tourn->start->epoch;
...
my $random_seed = $entry * $seed;
$total = substr($random_seed, -8, -3);
```

Both inputs are **public**: `start` is a top-level field in every dump and entry
ids are in `schools[].entries[]`. Note `substr` with a negative length means
"start 8 from the end, leave 3 off the end" — five characters, not eight.

**Verified, not fitted.** Published value `== floor(rig_tbs) / 100` on
**1157/1157** values, across both tag generations (`PRand` 72/72, `RandPm`
1085/1085). Four rival scalings were scored on the same values and reached
50.99%, 51.34%, 51.34% and 0.00%. A hypothesis that fits every value while its
nearest competitors fit half is a proof of the epoch, not a curve fit.

**It decides more than half the field at the round-1 boundary.** Entries tied on
every tier ABOVE the coinflip, by the boundary the seeding is taken at:

| seeding as of round | tied on all higher tiers | rate | separated by the coinflip |
|---|---|---|---|
| **1** | **797/1431** | **55.70%** | 797 (all) |
| 2 | 175/1411 | 12.40% | 175 (all) |
| 3 | 11/1405 | 0.78% | 11 |
| 4 | 6/1402 | 0.43% | 6 |
| 5 | 2/1284 | 0.16% | 2 |
| 6 | 0/868 | 0.00% | – |
| ALL | 991/7801 | 12.70% | **991/991** |

So the seed order feeding **round-2 pairing** is over half coinflip-determined,
and the coinflip resolves every tie it touches with nothing left over. By round
3 it is inert.

> **COMPUTE IT; DO NOT READ THE PUBLISHED COLUMN.** The published value is
> `floor(x)/100`, a lossy projection that discards the fractional part. It
> retains 94.0% of the resolution and 11/18 events have FEWER distinct published
> values than the engine actually had — it manufactures ties the ordering does
> not have. The ordering consumed the raw integer (`tier_string`, `:3975`,
> before the normalisation at `:3999-4008`).

**A control failure worth keeping, because it is 12a-i turned on the person
running the instrument.** Sixteen rig events reproduced the published prelim
order with **zero discordant pairs**, and that result says *nothing whatever*
about the coinflip: at the LAST prelim boundary **0 of 1364 entries** are tied on
every higher tier, so the branch never executed once. A clean pass over a
branch that cannot run is indistinguishable from a correct one. Only counting
branch executions separated them, and the table above is the measurement that
actually tests the tier.

### 5.9 Open lead: the speaker-award coinflip

`web/tabbing/results/order_speakers.mas:927` applies the same trick as §3.1 to
speaker awards, with `$seed = $tourn->start->epoch` (`:17`):

```perl
my $random_seed = $student * $entry * $seed;
$total = substr($random_seed, -8, -3);
```

`$entry` is `$student_data{"entry"}{$student}` (`:414`). **This does not
verify** — 0.02% against 4,000 published values, and a sweep over the obvious
variants (`student×E`, `entry×E`, alternate substring offsets) tops out at
2.76%. The published tags are `Rand` and `Rand -1HL`; the high-low modifier
implies aggregation across rounds, so the values likely come from a different
code path than the constant above. Unresolved. Speaker awards do not feed
pairing, so this is not on the critical path — but the entry-level formula in
§3.1 was found the same way and is worth 99.98%, so the lead is worth closing
eventually.

---

---

## 5b. The engine is NONDETERMINISTIC — and the measured ceiling

**The rest of this spec implies the engine is a deterministic function of its inputs.
It is not.** A perfect port cannot reach 100% against a specific observed round.

### 5b.1 The four sources, all verified at source, all live in production

| site | what it does |
|---|---|
| `count_possible_opponents:1296` | `$entry_by_id{$key}{'random'} = int(rand(1000))+1` — **unseeded**, regenerated on every call |
| `justmakeitwork:1737` | sorts candidates by `possible_opponents`, then **by that random value** |
| `justmakeitwork:1748` | the inner opponent search sorts by `possible_opponents` with **no secondary key**, so ties fall straight through to `keys(%bracket)` hash order |
| `setbracket:881`, `:896` | "school with the most teams in this bracket" via strict `>` over unsorted `keys %affschool` / `%negschool`; ties resolve by hash order. **This is the MAIN path, not the fallback** — the only nondeterminism outside `justmakeitwork`, worth 0.6% on real data |

Proof that these are the causes and not something else: pinning `srand` **and**
`PERL_HASH_SEED`/`PERL_PERTURB_KEYS` takes repeat-run agreement from 85% to **100%**.
Either one alone is insufficient.

### 5b.2 The measured ceilings — real data, 220 rounds, 8 runs each

Identical inputs, varying only the randomness:

| | rooms-exact | whole-round exact |
|---|---|---|
| **overall ceiling** | **98.4%** | **90.2%** |
| fallback fired | 95.7% | 72.2% |
| fallback did NOT fire | 99.4% | 97.0% |

The fallback fires at least once in **27.3%** of real rounds.

**No port can exceed these against a specific observed round.** Synthetic fields give
96.5% / 93.2%; real data is HIGHER on rooms and LOWER on whole-round. Both figures are
recorded so nobody re-derives one, finds a discrepancy, and thinks something is broken.

### 5b.3 Predicting when the engine goes random — all features observable BEFORE pairing

| feature | bucket | n | fired |
|---|---|---|---|
| preclusion density | **>= 0.35** | 16 | **75.0%** |
| | 0.20-0.35 | 56 | 30.4% |
| | 0.10-0.20 | 100 | 16.0% |
| largest-school share | **>= 0.30** | 31 | **61.3%** |
| | 0.10-0.20 | 72 | 12.5% |
| field size | 8-16 | 49 | 40.8% |
| | 36+ | 60 | 18.3% |
| side-locked | yes | 122 | **36.1%** |
| | no | 94 | 16.0% |

A crude gate that works: **preclusion density >= 0.35, OR largest-school share >= 0.30,
OR a small side-locked field.** Firing is driven by the bracket being hard to pair
cleanly, which is what the code predicts.

### 5b.4 THE GATE RULE: gate WHOLE-ROUND claims, not rooms

Rooms agreement is **96-99% in every bucket, including the worst**. Whole-round modal
frequency collapses from **97.0% to 72.2%** when the fallback fires.

So suppress **whole-round** predictions on high-preclusion, high-school-concentration
or small side-locked fields, and leave **room-level** predictions on almost everywhere.
Anyone reading the flat 98.4% figure alone would build the wrong gate.

### 5b.5 A counter trap — do not recompute the firing rate naively

`$st{jmiw_entered}` counts **entries** to the fallback, and the bracket retry ladder
re-enters it several times per `pairbracket` call. Dividing the two counters gives a
spurious "60.5% of brackets". They do not divide. The sound figure is at event level:
the fallback fires at least once in **27.3%** of real rounds (59/216), against 25% of
synthetic (30/120) — i.e. it did **not** move between synthetic and real.

The sanity check that catches it: 772 firings spread over 59 events is 13 per event,
against roughly 6 brackets per event. Impossible, therefore the ratio is wrong.

## 6. Preset prelims — `pair_preset.mas`

Rounds typed `prelim` are *not* powermatched. `pair_preset.mas` (2,144 lines)
is a randomised multi-pass heuristic, and it is far less predictable than §5.

**Structure.** Up to six passes (`:721` `foreach my $pass (1 .. 6)`). Each pass
reshuffles (`:725`), sorts by school size descending so the most constrained
schools place first (`:727-731`), assigns side obligations, greedily matches,
and then runs a pairwise **swap-improvement phase** over the built panels
(`:1370-1420`) that tries exchanging entries between two panels whenever it
lowers a cached clash score. A pass that satisfies every constraint ends the
search; otherwise the next pass starts from a fresh shuffle.

**`seed_presets` modes** *(event setting)*, which control how known seeds are
distributed:

| mode | behaviour |
|---|---|
| *(unset)* | ignore seeds; avoid school and repeat only |
| `balance` | renumber seeds 1..n, then equalise the summed opponent seed each entry faces |
| `all` | every seed level must be met |
| `inverse` | seeds paired against their inverse; swaps only permitted between panels with identical seed pairs (`:1388-1398`) |
| `protect` | protect top seeds from each other; same swap restriction |

Under `balance`/`all` the code builds a `need_seed` map — which seed levels an
entry still has to face — and matching proceeds by satisfying mutual needs
first, then one-way needs, then "any old neg" (`:1120-1185`). The comments are
explicit that a failed pass is expected: *"If this is just because
randomization doomed us, the swapper later will help."*

**Side assignment** (`:835-905`) sorts entries into `due_aff`, `due_neg` and
`due_whatever` by comparing their running `affs` and `negs` counts. Entries
balanced on both are assigned by an actual coin flip, `my $flip = rand(100) % 2`
(`:841`), suppressed if anyone already has a hard obligation. A second flip at
`:566` breaks the symmetric case where both teams have identical aff/neg
counts.

**Side lock** (`:334-360`) — odd-numbered presets look *forward* to the next
prelim; even-numbered presets lock against the previous round.
`sidelock_against` values `NONE` and `RANDOM` both disable side constraints
(`:52-54`).

**NSDA districts** — presets are permitted only for rounds 1–2 when not
running a round robin; a preset attempt on round 3+ is force-converted to
`highlow` and the user is redirected (`:30-38`).

**Prediction consequence.** With a fresh shuffle per pass, coin-flipped sides,
and a swap phase whose result depends on hash iteration order, preset rounds
carry very little signal beyond the hard constraints (no same school, no
rematch, side balance, bye eligibility). Under the agreed acceptance rule,
**preset rounds are expected to fail gating and be suppressed.** That is the
correct outcome, not a defect.

---

## 7. Breaks and elimination brackets — `break_debate.mhtml`

`web/tabbing/break/break_debate.mhtml` (823 lines) both selects the field and
builds the bracket. It takes a `start` and `end` seed (`:85-86`), so the break
size is an operator decision, not a derived one.

### 7.1 Seeding into the first elim

Entries are ordered by `order_entries.mas` (§3) and taken by place from
`start` to `end`. Each gets a `Tab::Result` row in a result set tagged
`bracket` with `rank = place = seed` (`:362-368`).

**Do not read the break field off the published `bracket` set.** It is not the
field that was broken, for two independent reasons:

- it **accumulates rows across every elim round**, because elim-to-elim
  advancement inherits `panel.bracket` (§7.3) and writes a fresh row — the same
  entry recurs at different ranks;
- it is **missing rows outright**. Event 87132 has 8 teams in its first elim and
  its `bracket` set never mentions seed 1 or seed 3 at all.

Deduplicating it yields a field that is too small in 754 of 830 events (6 where
the truth is 8, 13 where it is 16, 5 where it is 8).

**Use the distinct entries appearing in the first elim round**, byes included —
they sit in one-ballot sections. This is a hard observable and is not subject to
the provenance ceiling above. It was validated against the power-of-two
invariant in §7.2: with `B` the next power of two ≥ `N`, the first elim holds
exactly `N − B/2` two-team rooms and `B − N` byes, i.e. `B/2` sections. That
holds for **1169 of 1201 events (97.3%)**.

The alternative "union of all elim rounds" is wrong: on the 64 events where the
two definitions disagree, first-elim satisfies the invariant 64/64 and the union
only 10/64, because the union absorbs consolation and double-elim brackets.

**The 32 events (2.8%) that fail the invariant have correct fields anyway.** The
failure is bracket *shape*, not field *membership*: their fields span published
seeds `1..N` contiguously and include the 1 seed in all 32 cases. What differs is
that they ran the round without power-of-two byes — a 10-team field as 5 rooms
rather than 2 rooms plus 6 byes. They are also small and easy, scoring 99.7% of
teams and 96.9% of fields against 95.2% / 85.3% elsewhere, so including them
*flatters* an aggregate by roughly +0.1 points on teams and +0.3 on fields. The
ground truth is sound; only the invariant is narrower than reality.

### 7.2 Bracket construction

The bracket size is rounded **up** to the next power of two (`:810-821`):

```perl
sub bracket {
    my $number = shift; my $counter = 1;
    return unless $number > 1;
    while ($counter < $number) { $counter = $counter * 2; }
    return $counter;
}
```

Then with `master_seed = target_bracket + 1` (`:353-354`):

```
opponent(seed) = master_seed − seed
panel.bracket  = min(seed, opponent_seed)
```

So a 16-bracket gives 1v16, 2v15, 3v14 … exactly as expected. When the field
is not a power of two, the seeds whose partner does not exist receive **byes**
(`:385-390`) — the top seeds, since their complements are the missing low
seeds. `panel.bracket` is the lower of the two seeds and is the field that
makes the next round computable.

### 7.3 Elim to elim

> *"Seeding elim to elim is determined by the bracket position from the last
> elim. If you defeat the 1 seed you become the 1 seed"* — `:244-245`

Winners inherit the `panel.bracket` of the debate they won (`:247-271`), and
the same `master_seed − seed` rule is applied to the inherited positions.
Tabroom refuses to advance if any elim panel lacks a bracket number (`:262-268`).

### 7.4 Double elimination

With `double_elimination` *(event setting)* (`:277-305`): entries with zero
losses go to the winners bracket; entries with exactly one loss go to a losers
bracket, reseeded as `losers_seed = (num_winners × 2 + 1) − seed` when
`seed ≤ num_winners`. Once `num_advancers == 2`, everything collapses to a
final with seeds 1 and 2 (`:320-336`).

### 7.5 Elim sides — `round_elim_dueaff.mas`

`web/funclib/round_elim_dueaff.mas` decides who is aff, and only for
`elim`/`final`/`runoff` in `debate`/`wsdc` events:

1. `no_side_constraints` or `no_elim_sidelocks` *(settings)* → **no lock**;
   sides are the teams' to decide (a flip).
2. `sidelock_elims` *(setting)* → sides stay as already recorded on the panel.
3. **Default** → look at every prior meeting between these two teams; whoever
   was **neg more often** gets aff. If the counts tie — including the common
   case of never having met — the function returns undef and the side is
   again a flip.

This is the familiar "if you've hit them before you flip sides, otherwise you
flip a coin" rule, and it is *fully predictable exactly when the two teams met
in prelims*. Otherwise it is a genuine coin flip and must be reported as 50/50.

---

## 8. Judge assignment — `debate_judge_assign.mhtml`

2,120 lines. Same architecture as pairing: build a score for every
(judge, panel) pair, then search. Assignment does not change *who debates
whom*, so it does not affect §5–§7 — with one exception, `autobye_nojudge`
(§5.3), where judge supply creates byes and therefore does change the pairing.

### 8.1 Hard exclusions

Built before scoring: school conflicts (`:481`), region and diocesan-region
conflicts (`:488-498`), and the `strike` table (`:514-549`) covering types
`conflict`, `entry`, school-, region- and dioregion-wide strikes, and
event-level `no_event` bars. Repeat judging is **disallowed by default** —
`allow_repeat_judging` *(setting)* opts back in (`:1014`), with related knobs
`allow_repeat_elims` (`:995`), `disallow_repeat_drop` (`:1005`) and
`allow_repeat_prelim_side` (`:1016`).

### 8.2 The score (`:1185-1352`)

Lower is better. Accumulated per entry in the panel, then per judge:

| term | weight | condition |
|---|---|---|
| entry strike | `1e8` | `entry_strike{judge}{entry}` |
| judge barred from event | `1e8` | `no_event` |
| region constrain | `5e6` | `region_constrain` *(setting)*, judge region == entry region |
| NCFL dioregion | `5e6` | `ncfl` |
| pref above `max_pref` | `5e5` | MJP rating exceeds cap |
| "avoid" with ordinal prefs | `5e5` | `prefs eq 'ordinals'` |
| "avoid" entry | `5e4` | always |
| region avoid | `100` / `10` | `region_avoid` *(setting)*, region / area |
| MJP rating | `rating × preference` | preference weight *(category setting)* |
| **mutuality** | `abs(rating_a − rating_b) × mutuality × caring_quota` | the two teams' ratings for this judge |
| online/in-person mismatch | `mjp_meatspace` | `online_hybrid` *(setting)* |
| judge's round count so far | `× 0.1` | load balancing |
| tab ratings | `± rating × preference` | `tab_ratings`, optionally inverted |

**Mutuality is the difference between the two teams' preference ratings for
the same judge** — the core of MJP. `preference` weights *how good* the judge
is for both; `mutuality` weights *how equally* they rate them.

`bracket_score` and `seed_score` multiply the whole score for high-bracket and
high-seed panels (`:1345-1352`), which is how good judges are steered to the
top of the bracket. Conversely, `bracket_dont_cannot_clear` marks panels that
cannot break; those get `caring_quota = 0.01` and MJP weight `× 0.1`
(`:1192-1196`, `:1315-1321`) — prefs are near-ignored for teams who are
mathematically eliminated. This is disabled in round 1 (`:1195`).

### 8.3 The search (`:1358-1996`)

Thirty iterations (three if prefs are off, `:1356-1361`). Each builds a full
assignment and then performs swaps to improve it; the attempt with the lowest
total is kept (`:1994-1995`). Multi-judge panels and multi-flight rounds are
linked so a judge's flight is consistent.

Because the search is iterative with a randomised component and keeps only a
best-of-30, **judge assignment is materially less reproducible than
powermatched pairing.** It should be gated separately and, on current
evidence, is unlikely to clear an exact-match bar.

---

## 9. Rooms

Room assignment (`web/panel/round/rooms.mhtml`, `web/funclib/clean_rooms.mas`,
`web/panel/room/assign.mhtml`) has **not been traced** for this document. It
does not affect who debates whom or who judges, so it is out of the critical
path for all three simulation goals. Recorded here as a known gap rather than
silently omitted.

---

## 10. What is predictable, and what is not

| output | determinism | notes |
|---|---|---|
| seeds from results | **exact** | §3, including the coinflip at 99.981% |
| break field given a break size | **exact** | seeds `start`..`end` |
| break size itself | inferable | count of pre-created elim rounds; verify live |
| elim bracket from seeds | **exact** | `master_seed − seed`, §7.2 |
| elim advancement | **exact** | inherits `panel.bracket`, §7.3 |
| elim sides | exact **iff** the teams met before | otherwise a true flip, §7.5 |
| powermatched pairing | high, ties aside | §5; tie rate still to be measured |
| powermatched sides | **exact** | §5.7, alternating counter in seed order |
| preset pairing | low | §6; expected to fail gating |
| judge assignment | low | §8; best-of-30 iterative search |

The headline: **goals 2 and 3 (seeding, breaks, brackets) are essentially
deterministic and exactly reproducible.** Goal 1 (next-round pairings) is
deterministic for powermatched rounds up to exact ties, and genuinely
uncertain for presets. This is a much better position than the folklore
suggests, and it is entirely because the pairing score — not the shuffle — is
what decides the room.

---

## 11. Implementation and validation notes

**Two unknowns that must be inferred**, because the public dump strips
settings: every item marked *(setting)* above, and the break size. The
practical approach is to fit them per tournament from observed history — for
example, `pullup_method` and `powermatch` are identifiable from which pullups
actually occurred in past rounds of the same event — and to fall back to
Tabroom's defaults (`pullup_method = SOP`, `powermatch = SOP`) which the source
itself assumes when unset (`pair_debate.mas:47-52`).

**Port order.** `order_entries.mas` (seeding) first — everything depends on
`entry_position`. Then `make_pairing_hash.mas`, then the `pair_powered.mas`
scorer. Breaks and brackets are small once seeding is right.

**Reproduce the greedy order exactly.** §5.5 is first-fit with no backtracking
and can strand a late entry. A global minimum-weight matching would be
"better" and would be wrong.

**Quantise like Perl does.** The position sorts compare `int(100 × value)`
(`pair_powered.mas:296-312`); comparing floats will produce different tie
structure and therefore different pairings.

**Validation corpus.** 806 cached tournament dumps, 2,780 debate events,
137,177 real pairings, 112,363 of them in-bracket.

## 11b. Tag grammar and scope, confirmed from source

A published `ResultKey.tag` is assembled at `order_entries.mas:1246-1550` and
copied verbatim into the result set. The grammar is:

```
base + result + count + highlow + child + multiplier
```

- **base** — from the `when(name)` block: `Win` winloss, `Pts` points,
  `OSd` opp_seed, `OpW` opp_wins, `OPt` opp_points, `OpB` opp_ballots,
  `Bal` ballots, `Rk` ranks, `Rnds` rounds, `Rand` coinflip, `Z1` judgevar,
  `Z2` judgevar2, `H2H` headtohead, `Sd` seed, `Loss` losses,
  `Spoke` num_ballots. **`Rk` is ranks, not rounds.**
- **count (scope)** — `Fn` final, `Em` elim, `Pm` prelim, `Lst` previous,
  `R<n>` specific, and **no suffix at all for `all`**. So a bare `Win` or `Pts`
  scopes to every round up to the current one, elims included.
- **multiplier** — ` x<M>` when the tiebreak multiplier is not 1, which is where
  `OpW x5` comes from.
- A tier holding several tiebreaks joins them with `+`, and the special case at
  `:1547` rewrites `Sd+OSd` wholesale to `SOP`.

### `P`-prefixed tags are PRELIM SCOPE — settled, was previously wrong here

This section used to say `P`-prefixed tags were "not produced by this codebase
at all" and that the prelim-scope reading was an unconfirmed inference. **That
was wrong, and it had a cost**: the ground-truth rig refused every `P`-prefixed
tag on this section's authority, which blocked it from precisely the events most
in need of value-level truth.

The `description` published beside each tag settles it. Verbatim from the corpus:

| tag | published description |
|---|---|
| `PPts` | ` Points dropping 1 best & worst in Prelim rounds` / ` Points in Prelim rounds` |
| `PWin` | `Wins in Prelim rounds` |
| `POSd` | `Opponents' average seed in Prelim rounds` |
| `PRand` | `Random in Prelim rounds` |
| `PZ1` | `ZScore1: Judge Points Variance in Prelim rounds` |
| `PBal` | `Ballot Total in Prelim rounds` |
| `PH2H` | `Head to Head Ballots in Prelim rounds` |
| `PRk` | `Ranks dropping 1 best & worst in Prelim rounds` |

Every one reads "in Prelim rounds". Not one says chair or Parliamentarian. And
`order_entries.mas` contains **no chair-points tiebreak at all** — the only chair
variants anywhere in the file are `chair_ranks` and `non_chair_ranks`, so
`PPts` cannot be a chair variant, because nothing exists that could emit it.

So these are ordinary prelim-scoped tiebreaks: same computation as the unscoped
base, restricted to prelim rounds. Load and compute them as such.

> **RULE: resolve a tag by its DESCRIPTION, never by its prefix or spelling.**
> Tag strings are ambiguous; descriptions are not.

**The `PRk` collision is why the rule is needed, and it would fool anyone
reading letters.** `order_entries.mas:1337-1340` genuinely *can* emit `PRk` —
for `chair_ranks`, with the long description "Parliamentarian rank". So the
string is authentically ambiguous. But **every observed `PRk` in this corpus is
the other generator**, described "Ranks ... in Prelim rounds". Two distinct code
paths produce one tag string, and the one the spelling suggests is not the one
that occurs. The same trap caught `Rd`, which spells like "rounds" and is
published as `Random in Prelims`.

A consumer that refuses unrecognised tags should therefore assert on the
**description**, not the prefix — so a genuine chair-variant `PRk`, if one ever
appears, still hard-stops instead of being silently computed as prelim ranks.

**The port's behaviour was already right for the wrong reason.** `tabsim.py`
mapped these onto the unscoped computation while a comment asserted they were
chair-only variants. Because the port replays prelims and nothing else, the
mapping is correct for prelim scope, so no metric moves and **nothing should be
"fixed" to match the corrected comment.** The comment has been corrected; the
code has not been touched.

### THREE description generations — and the tag is wrong about scope in two of them

| generation | tag | published description | what the TAG alone says |
|---|---|---|---|
| current | `WinPm` | `Wins in Prelims` | prelim — correct |
| legacy A | `PWin` | `Wins in Prelim rounds` | unrecognised base |
| legacy B | `Win` | `Wins in Prelims` | **scope = all — WRONG** |

Legacy B carries **no scope suffix in the tag at all**; the scope exists only in
the description. **872 of 1260 loadable events have at least one tag whose
spelling disagrees with its own description about scope.** That is inert while
only prelim rounds are replayed — prelim scope and all scope then select the
same rounds — but it is why resolution must never use the suffix, and it is the
concrete justification for the rule above.

Legacy B also supplies four bases the current source does not emit, each
confirmed against its published description, never its spelling:

| tag | n | resolves to | description |
|---|---|---|---|
| `W` | 12 | `winloss` | `Wins in Prelims` |
| `OW` | 12 | `opp_wins` | `Opponent Wins in Prelims` |
| `Rd` | 11 | `coinflip` | `Random in Prelims` — spells like "rounds" |
| `PtsPm -1L` | 11 | `points`, `highlow = 4` | `dropping 1 worst` — drop the WORST ONLY, not the high-low pair |

`PtsPm -1L` is the one that bites a parser: a regex anchored on `HL$` refuses it.

The **result** suffix sits BETWEEN base and count (`:1447-1455`), not after it,
so `OpWLPm` parses as opp_wins + result=`loss` + prelim and `OpWSPm` as
result=`split`. A parser that strips the count suffix first will not find its
base.

**Independent confirmation of the P-prefix reading, from the engine rather than
from the descriptions.** Hand `order_entries.mas` a protocol with
`count = 'prelim'` recovered from an event that published
`PWin, PPts -1HL, PPts, POSd, PRand`, and its own regenerated
`tier_description` comes back as **`WinPm, PtsPm -1HL, PtsPm, OSdPm, RandPm`**.
The engine states the equivalence itself, which is stronger than any reading of
the published text.

### `Ballots` is NOT a tiebreak — drop it from the protocol

`web/tabbing/publish/generate_results.mhtml:359-367` creates a ResultKey with
`tag => "Ballots"`, `description => "Unadjusted Raw Scores"`, **`no_sort => 1`**,
written at `priority => 999`, holding a JSON blob of raw per-round scores:

```
" \n R1: W 30 29 \n R2: W 29.5 29.5 \n R3: W 28 28 \n R4: W 29 28 \n R5: W 30 30"
```

It sits on **1260 of 1260** seed result sets in this corpus, always last in id
order. A consumer that treats every `result_key` on the `seed` set as a tiebreak
tier therefore carries a phantom `ballots` tier on **every** event. The dump
exports `no_sort`, so drop on that field — and hard-stop on any *other*
`no_sort` key, so a new phantom cannot enter silently.

The blast radius is bounded but not zero. The phantom sits last, and on
1010/1260 protocols it sits behind a coinflip and is inert — but **250/1260 =
19.8% of protocols contain no coinflip tier at all**, and there it can break
ties the real protocol leaves to the next stage.

That same blob is also the only surviving source of per-round W/L and speaker
points on events whose `score` rows were withheld — see §12c.

### The opponent family ignores round scope entirely

`opp_wins`, `opp_ballots`, `opp_points`, `opp_ranks`, `opp_seed`, `headtohead`
and `seed` never reference the tiebreak's `@rounds`. They walk
`$entries{"panels"}{$entry}` filtered only by `roundname <= $this_round_name`.
**So `OSd` and `OSdPm` compute identical values.** For those seven, `count` acts
only as an on/off switch via the empty-`round_ids` guard at `:1615`.

### Why an opponent can vanish from the denominator

`$panels{$panel}{"entries"}` is appended to only at `:399-404`, and only when the
row has a **non-null `score.id`** — `score` is LEFT JOINed, so a ballot with zero
score rows never puts its entry in the list. The guard is also keyed
`{entry}{ROUND}`, not `{entry}{panel}`, so an entry occupying two panels in one
round appears only in the first. Nothing ever removes an entry from this list:
dropped, DQ'd and non-advancing opponents all still count, though their
`$entries{"seed"}` may be undef and so contribute 0 to the numerator while still
incrementing the denominator.

That last point is arithmetically confirmed by the failing case: a published
`OSd` of exactly **24.50** with integer seeds requires an even denominator, so
the count cannot be 5. It is 4.

**Implementing the score-row rule directly made things worse** (79.6% -> 64.4%),
because the public dump's `scores` array carries only `winloss` and `point`,
whereas the DB rows include `rfd`, `comments` and others — and `:340-350`
explicitly *bypasses* the tag filter for forfeit and bye ballots. "No scores in
the dump" is therefore not equivalent to "no score rows in the database", and the
rule is not reconstructible from public data.

## 12a. Ground truth: running Tabroom's own engine

`order_entries.mas` now runs outside Apache against a controlled database, so
rules can be OBSERVED rather than inferred. Five obstacles, each solved:

1. the autohandler needs Apache's `$r` - disabled via `autohandler_name => ''`;
2. `Tab::*` ORM classes are not autoloaded - glob-loaded as `handler.pl` does;
3. `Tab::DBI` builds its DSN from `$Tab::dbname` **at load time**, so
   `Tab::General` must be loaded FIRST;
4. the bundled schema is ~960 columns behind the code - reconciled by parsing
   every `->columns(All|Essential|Others|TEMP => qw/.../)` declaration;
5. `Math::Round`, `POSIX`, `DateTime` etc. must be preloaded.

**A NULL `multiplier` zeroes every tiebreak**, since `$tier_total += $total *
$multiplier`. Any tournament with an unset multiplier produces all-zero seeds.

### What ground truth settled

Sweeping `highlow` on a 5-round LD record totalling 195:

| setting | value | dropped |
|---|---|---|
| `highlow=3` best only | 166 | 29 |
| `highlow=4` worst only | 168 | 27 |
| `highlow=1` or `2` | 139 | 56 = 29 + 27 |

`-1HL` drops both. And a dropped value of 29 against a ~39 round average proves
**the pool is per-JUDGE, not per-round** - settling a question the corpus race
had answered wrongly, because a compensating bug (missing maverick inflation on
the per-judge candidates) made round totals look better.

Two defects found and fixed this way:
- **`Rand` publishes at /100** (`digits=2`): 1615 -> 16.15. Ordering is
  scale-invariant so it never surfaced in any metric, but it was wrong.
- **Maverick imputation must inflate the per-judge drop candidates too**
  (`:2367-2371`), not just the round total.

After both, the port reproduces Tabroom **exactly - 0 of 20 values differ**
across all five tiebreaks and all four entries, with identical final places.

### Validated on a hard case

Repeated on a 39-entry parliamentary event: **7 rounds, 4 byes, 133 multi-judge
sections, two speakers per team** - everything the LD case could not exercise.

**0 of 195 values differ. 39 of 39 places exact.**

`WinPm`, `PtsPm`, `PtsPm -1HL`, `OSdPm` and `RandPm` all reproduce Tabroom
bit-for-bit, including bye imputation, multi-judge drop pools and opponent
seeds. The first run of this case showed 3 wins errors and all 39 opp-seeds
wrong; both were a fault in the LOADER (it hardcoded `panel.bye = 0` instead of
carrying the dump's flag), not in the port - Tabroom was being fed different
data than the port was reading. Worth recording as a caution: a ground-truth rig
is only as good as the fidelity of its data transfer.

### Settings sweep: which settings actually matter

With the rig, a setting's influence can be measured instead of assumed. Sweeping
the 39-entry parli event and hashing the resulting tier values:

| setting | effect on output |
|---|---|
| `mavericks` = double / own_average / average / nothing | **none - byte-identical to baseline** |
| `max_entry` = 1 / 2 / 3 | **none** |
| `team_points` = 1 | changes values |

`mavericks` and `max_entry` are inert here because the maverick block only fires
when an entry is short-handed for a round (`round_count < max_score_count`,
`:2350`), and this event has none. Across the corpus only **46 of 295** fitted
events contain a short-handed entry - so on the other 85% the fitter was
choosing a maverick mode from pure noise. It is now pinned to `None` unless a
short-handed entry exists.

`team_points` is implemented and fitted (it wins on 7 of 295 events) but rescales
by a near-constant factor, and ordering is scale-invariant, so it moves no
seeds. A clean negative worth recording rather than re-testing.

Fitted settings across 295 events: `(None, total)` 243, `(double, total)` 32,
`(None, whole)` 13, `(None, total, team_points)` 7.

### What this proves, and what it does not

The seeding algorithm as implemented here is **correct**. Every remaining error
in the corpus measurement is therefore one of two things, neither of which is an
algorithm defect:

1. **settings inference** - the public dump strips `mavericks`, `highlow*`,
   `chair`, `multiplier` and the rest, so they are fitted rather than read;
2. **withheld data** - the 17.2% of rounds whose scores never reach a public
   download at all.

That reframes the corpus figure. 82.1% is not "the algorithm is 82% right"; it
is "the algorithm is right, and the inputs are recoverable 82% of the time".
The corpus moved 81.6% -> 82.1%, and complete-export events 86.1% -> 86.7%.

**Caveat worth keeping:** the corpus metric conflates algorithm correctness with
per-event settings inference. Ground truth separates them. A change can be
provably correct and still move the corpus number down, which is exactly what
happened before the maverick-inflation fix landed.

### 12a-i. Validating a CONDITIONAL: count branch executions, not outcomes

**Rule: any rig validation of a conditional MUST instrument and report how many
times the risky branch actually executed. A validation whose guarded path never
ran is vacuous, and its output is indistinguishable from a passing test.**

"The guard held" and "the guard never triggered" both produce zero violations.
Only an execution count separates them.

Worked example (GOAL 1B, the `pair_preset.mas` side-obligation rule). The claim
under test was that the cross-side swaps at `:1450` and `:1504` cannot move a
side-CONSTRAINED entry off its due side. The first rig run reported **0
violations across 7,840 slots** — which looked like a clean pass and was not.
Instrumenting the branch showed **0 gate passes**: the guarded path had never
executed once. The cause was in the harness, not the engine. The synthetic
fixture left `@due_aff` shorter than `@due_neg`, so `:1054` pushed *every*
`@due_whatever` entry into `@due_aff` (measured `waff=1424, wneg=0`), and the
gate `unless ($due{$aff1}==1 || $due{$neg2}==2)` requires unconstrained entries
on BOTH ends to be satisfiable. It never could be.

After rebalancing the fixture so unconstrained entries reach both lists
(`waff=1208, wneg=1208`) and thickening prior history so the swap phase had
work to do: gate `:1450` passes 19x, `:1504` 9x, a cross-swap is APPLIED 18x —
and violations are still 0. Same conclusion, now actually tested.

Checklist for a conditional validation:
1. Emit a counter for each guarded branch entered, and for each time the guarded
   action is applied.
2. Report those counts alongside the violation count. A report without them is
   not evidence.
3. If a count is zero, the fixture is wrong — fix the fixture, do not report
   the pass.
4. Ask specifically: *what property of my fixture could make this branch
   unreachable?* Degenerate list lengths, uniform inputs, and all-constrained
   populations are the usual culprits.

This is the same failure mode as a bias test that cannot detect the effect it
is cited against — the null result is real but uninformative. It has now cost
this project time twice.

### 12a-ii. Improving a metric by shrinking what it measures

**Rule: any change that alters WHICH cases are scored must report the
denominator alongside the rate, and must be checked size-matched (or matched on
whatever covariate drives difficulty) before the improvement is believed.**

This project has now hit the same bug three times in three disguises:

1. `goals.py` scored `hit/len(pairs)`, so any change leaving entries UNPAIRED
   shrank its own denominator and inflated the percentage.
2. The same shape again via `len(ents)//2`.
3. A proposed EXCLUSION rule (the `nsda_district` same-result detector). It
   selected rounds by a statistic confounded with FIELD SIZE — flag rate 19.4%
   at 8-15 entries falling monotonically to 2.6% at 40-47. Excluding on it would
   have removed the SMALLEST rounds, which are the hardest for any model, so
   rooms-exact would have RISEN through pure selection and read as a real gain.

Cases 1 and 2 shrink the denominator directly. Case 3 shrinks it by composition
— subtler, because the code looks like principled filtering rather than a
counting error. All three make the number go up without the model improving.

Diagnostics that catch it:
- Report `numerator/denominator`, never a bare rate. A moving denominator is
  visible immediately and invisible otherwise.
- Before accepting any filter, compare the kept and dropped populations on the
  covariates that drive difficulty. Here: field size (median 17 dropped vs 24
  kept) was decisive.
- Re-run the comparison MATCHED on that covariate. The `nsda_district` gap of
  12.88% vs 41.36% collapsed under size-matching and REVERSED SIGN in the 16-23
  band (47.50% flagged vs 24.75% unflagged), which no engine-difference story
  can explain.
- Be most suspicious when a filter improves the headline. A correct filter
  usually costs accuracy, because it removes cases the model was getting right
  by luck as well as cases it was getting wrong.

The same confound also invalidates CAUSAL claims, not just filters: the
round-3+ preset stratum was initially attributed to side obligations going live
(`:861-869`), but size-matched, round 2 and round 3+ are indistinguishable
(11.65% vs 11.17% at 16-31 entries; 5.58% vs 7.64% at 32-63). The driver is
field size. Match before attributing.

**Two figures from goal 1's instance, for the record.** The `len(ents)//2` variant was
subtle because `ents = [x for x in actual if x in st.entries]` and `st.entries` is
*also* engine output, so engine changes moved the denominator and the `len(ents) < 6`
guard could drop a WHOLE ROUND. The identical numerator printed as **116712, 116653 and
the true 116753** depending on engine state. The fix: compute the denominator BEFORE the
engine state exists, so it cannot depend on it even by accident. Corrected figure
**48115 / 116753 = 41.2%** — and note the headline barely moved, which is the point. A
good measurement fix removes a way of being wrong without changing the story.


**Two further instances, both landing after the section above was written.**

4. **goal 1's own unmatched firing-strata split.** They reported likely-firing brackets
   at 49.50% against 39.86% for the rest, with a mechanism attached. Then 503 of 1042
   LIKELY rounds turned out to sit in a single field-size band: the effect was
   composition. Size-matched, it largely vanishes. Recorded because they walked into it
   ONE MESSAGE AFTER naming the failure mode — which is the strongest available argument
   that this rule is needed rather than obvious.
5. **goal 2's opponent-pool restriction.** Restricting opponents to those carrying a
   score row leaves some entries with NO opponents. Scored on its own restricted 42,549
   it reads 71.4%; on the correct fixed 44,027 it reads 69.1%. They took 69.1%. Per
   `order_entries.mas:3549`, `$count == 0` leaves `$total` at 0, so those entries score
   0 rather than vanishing. Without that guard the reported gain would have been ~6
   points instead of the real 3.7.

Five instances now, two of them caught before publication.

### 12a-iii. A hypothesis rejected by measurement is only as good as the INSTRUMENT that rejected it

The worked example is a note that sat in this document as settled. "Restricting opponents
to those with score rows" was recorded as tested and rejected at -15 points
(79.6% -> 64.4%), and put on the do-not-redo list.

**That measurement was confounded.** The opponent pool it ran against included dropped
entries, while `order_entries` ranks only `entry.active = 1`. A dropped opponent has no
seed — undef, summing as 0 — while `$count++` still fires at `:3536-3546`. Fixing only
the HARNESS, with no engine change at all, moved OSdPm from an apparent 49.0% to 58.4%.
Under the corrected pool the restriction **wins**: 69.1% against 65.4%, and it is worth
+899 GOAL 1 rooms and +1.57 valseed2.

> **RULE.** Every "tested and rejected" note in this document must carry the INSTRUMENT
> and DATE it was rejected under, so a stale negative can be told from a sound one. A
> negative result is a claim about your measuring apparatus as much as about the
> hypothesis, and apparatus improves.

Note the shape: this is the mirror image of 12a-ii. There, a bad instrument made a
change look GOOD. Here it made a good change look BAD. Both are instrument failures and
neither is visible from the number alone.

#### Reading a rejected hypothesis: state the instrument

**Two instruments in this port are known to have been broken while in use.** Both
silently *understated* accuracy, so both produced false negatives:

| instrument bug | what it did | affects |
|---|---|---|
| **the opponent pool** | seeded over every entry ever seen in a prelim; `order_entries.mas` ranks only `entry.active = 1`, so a dropped opponent has no seed — undef, summing as 0 — while `$count++` still fires (`:3536-3546`) | `OSd`, `OpW`, `OpB`, `OPt`, `SOP`, anything scored through them |
| **full-precision comparison** | published values are **truncated, not rounded**, and `digits` is a per-tier *maximum*, so one tiebreak publishes at 2 decimals in one event and 0 in another; comparing at full precision scores CORRECT values wrong | every published-value check |

So an instrument note names two settings: `pool` = `all-entries` (broken) or
`active` (correct — filtered to the published `seed` result set), and
`opponents` = `all` (broken) or `score-row` (correct, per `:399-404`).

**The audit.** Every rejected hypothesis carrying a figure was triaged after both
bugs were fixed, asking only whether either bug *could* have produced that
result, and the survivors re-run:

| rejected hypothesis | instrument | outcome |
|---|---|---|
| opponents restricted to those with a score row | `pool=all-entries` | **FLIPPED — now accepted**, 69.1% vs 65.4% |
| `OSd` seed basis (3 candidates) | `pool=all-entries`, `opponents=all` | re-audited, **confirmed**, margin widened 4.0 → 15.7 pts |
| seed vector ranking style (3 candidates) | `pool=all-entries`, `opponents=all` | re-audited, **confirmed**, every alternative lost by more |
| bye credit cancelled by a winning ballot in the panel | `pool=active`, pre-opponent-fix | re-audited, **confirmed**, 968 vs 977 break fields |
| `ignore_results` / early result-set cutoff | win counts — touches neither bug | sound by triage, not re-run |
| `highlow_threshold`, chair-only filtering, `mavericks` on events with no short-handed entry | points/wins, and a live-rig proof | sound by triage, not re-run |

Four re-tested, one flipped — **and the one that flipped was the only one whose
SUBJECT was the opponent set.** The blast radius of an instrument bug is the set
of hypotheses about the thing the instrument got wrong, not everything it ever
measured. That is why triage is the right procedure and "re-run every negative"
is not.

### 12a-iv. Rewriting a section requires a line-level deletion audit

A rewrite of section 5 in this document was reported as "old text discarded, not
preserved". That was a claim about content the author had not enumerated — and it
silently destroyed 303 non-blank lines including section 5.8, the drand48 lattice work
and the `flip_monitor` observation channel, which is the only known observation channel
onto the RNG and the single most valuable open lead in the document.

> **RULE.** Any section rewrite reports a LINE-LEVEL DELETION AUDIT before it is
> promoted: for every source copy, how many non-blank lines are absent from the result,
> grouped by the section they came from, with each group explicitly attributed to a
> deliberate supersession. Zero unaccounted lines, or it does not ship.

Three hand-merges lost work in a single session. Unlike code, a document has no test
that fails — the loss is silent and permanent. Two further traps found while doing it:
a classifier whose categories did not sum to the raw total (report numerator AND
denominator — 12a-ii applies to audits too), and a write that printed success without
landing (re-read from disk and assert on markers before claiming a file changed).


## 12b. Ground truth from a live schema

`doc/sql/current-schema.sql` loads cleanly into MariaDB 11 (108 tables), and it
settles several things that were previously inference:

- **`tiebreak`** carries exactly the fields this document assumes:
  `chair enum('all','chair','nonchair')`, `highlow`, `highlow_count`,
  `highlow_threshold`, `highlow_target`, `multiplier`,
  `result enum('win','loss','split')`, `count`, `count_round`, `child`,
  `priority`.
- **`round.post_primary` and `round.post_secondary`** exist exactly as
  `download_data.mhtml:1694-1733` uses them, confirming the export-withholding
  mechanism as the cause of the incomplete-export events.
- **`ballot.chair` is `tinyint(1) NOT NULL DEFAULT 0`** - never null in the
  database. Its absence from a dump means 0, not unknown, so chair filtering is
  fully reconstructible after all.
- **`score.tag varchar(15)`** with no enum constraint, consistent with the
  `rfd`/`comments`/`strike` rows that never reach a public download.

Status: MariaDB with this schema is running (container `tabdb`, port 3399, on
the a6000 box, which has Docker 29.1.3 and Perl 5.38). The remaining work to
reach exact ground truth is to build the mason-docker image, point it at the
legacy checkout with a `General.pm`, insert synthetic tournaments, and diff
`order_entries.mas` output against this port. That is the one approach that
could close the reachable gap without further inference.

## 12c. What a public dump cannot support — measured

A dump can carry a complete, published `seed` result set while the data the
engine needs to reproduce it is absent. **In every case below the engine
succeeds and returns well-formed output for every entry. Nothing errors.**

Denominator throughout: **1260** debate events with >= 4 prelim rounds carrying
sections and a published `seed` result set. Computed from the dump alone, before
any engine ran, so it cannot move with a result (§12a-ii).

| absent from the dump | events | rate | consequence |
|---|---|---|---|
| any `score` row in prelims | 45 | 3.6% | wins AND points are 0 for everyone |
| `point` score rows | **153** | **12.1%** | every points tier is identically 0 |
| `schools[].entries[]` roster | 109 | 8.7% | nothing to rank |
| event settings (all of them) | 1260 | 100% | see `point_increments` below |

Measured independently on the parli corpus by round rather than by event, the
same phenomenon is stable across seasons: **2023 through 2026, about 24% of
rounds are stripped every year.** Two measurements of one mechanism —
`download_data.mhtml:1694-1733` withholding on `round.post_primary` /
`round.post_secondary` (§12b).

| year | parli events (>=3 prelims) | events with >=1 stripped round | rounds stripped |
|---|---|---|---|
| 2019 | 49 | 10.2% | 9.5% |
| 2021 | 101 | 27.7% | 25.0% |
| 2023 | 135 | 27.4% | 23.9% |
| 2024 | 131 | 26.7% | 23.0% |
| 2025 | 142 | 26.8% | 24.0% |
| 2026 | 60 | 28.3% | 24.2% |
| non-parli, all years | | | 17.7% |

**This is a live product constraint, not a 2017-19 curiosity.** It is flat since
2020. (The NPDL-2017-19 concentration is where the `P`-PREFIXED TAGS cluster,
which is a different thing and must not be conflated with this.)

### 12c-i. What stripping costs SEEDING, and what is therefore reachable

**Every tiebreak family is ~99% correct where the export is intact and near-zero
where it is not.** Per (event, key, entry) with a published value:

| family | export intact | export stripped | share of that family's error that is stripping |
|---|---|---|---|
| wins | 59202/59812 = **98.98%** | 424/3128 = 13.55% | 82% |
| points | 135666/139321 = **97.4%** | 76/10579 = 0.7% | 74% |

Points broken out further, 149,900 values, 14,158 errors:

| stratum | correct/total | errors | share |
|---|---|---|---|
| full score complement | 118507/120907 = 98.0% | 2,400 | 17% |
| entry genuinely missing a round | 17159/18414 = 93.2% | 1,255 | 9% |
| **export stripped** | **76/10579 = 0.7%** | **10,503** | **74%** |

The wins residual is signed the way an information limit is signed and not the
way a rule error is: `ours − published` runs −1 (699), −2 (709), −3 (745),
−4 (545), −5 (197). **We undercount by roughly the number of rounds whose
winloss the export removed.** A rule error does not produce that shape.

**Therefore the reachable seeding ceiling is not the nominal one.** Per-family
ablation — substitute Tabroom's own published values for one family, leave every
other tag computed, identical 64,802-entry denominator in every arm. `*` marks
the arm that withholds substitution on export-stripped events, i.e. the part a
code change can actually reach:

| arm | valseed2 | Δ |
|---|---|---|
| control | 87.39% | — |
| all tags | 97.93% | +10.54 |
| **all tags\*** | **92.12%** | **+4.73 — THE REACHABLE CEILING** |
| `win` / `win*` | 90.00% / 89.46% | +2.61 / **+2.07** |
| `pts` / `pts*` | 88.76% / 87.85% | +1.37 / **+0.46** |
| `osd` | 88.35% | +0.96 (not independent — its inputs are wins and points) |
| `opp` | 87.70% | +0.31 |
| `bal` | 87.49% | +0.10 |
| `rand` | 87.39% | **−0.00 — a live negative control** |

`rand` substitutes the coinflip into 1,020 events and moves **zero** entries,
which is what a sound harness looks like. **No ablation number should ever be
quoted without its intact-only twin.**

**Wins is the lever, not points** — and the amplification is measurable: wins is
98.98% correct on intact data, yet its 610 value errors cost ~1,342 seed
positions, a ratio of **2.2**. That is what being the first tier does.

**On the product slice the numbers are better.** Recent parli — 250 events,
9,467 entries, tournament year >= 2023, slice defined from the dump alone:

| arm | entries correct | events perfect |
|---|---|---|
| control | 8290/9467 = 87.57% | 163/250 |
| all tags | 9392/9467 = 99.21% | 243/250 |
| **all tags, export-intact only** | **8963/9467 = 94.68%** | 217/250 |

**+7.11 reachable on recent parli against +4.73 corpus-wide**, and control is
the same in both (87.57% vs 87.49%) — so parli is not easier, MORE OF ITS GAP
IS REACHABLE. Split by export status: intact 7,975 entries at **90.81%**,
stripped 1,492 at **70.24%**. Perfect values take the intact entries to
**99.25%**, so on the 84% of entries whose export is complete there are **~8.4
points of engine-addressable headroom**. That is the slice the extension runs
on and the only slice whose numbers should reach a user.

### 12c-ii. One thing that is unreachable even where the export is intact

`entry_wins.mas:105-107` adds `and winner.chair = 1` when the tiebreak is
chair-filtered, and `order_entries.mas:1457-1483` emits **nothing** in the tag
or the description to say so. With no ballot flagged chair — 87 of 81,658
corpus-wide — the count is 0 for every entry and the whole win tier goes inert.
Tabroom seeded on that.

Measured: **10 event-keys of 1,199 publish a win column that is `0.00` for every
entry** while their ballots carry ordinary wins. All `PWin`, all described
"Wins in Prelim rounds", all with zero chair-flagged ballots. They carry **186
of the 610 reachable wins errors, 30%.**

The only dump-visible detector is `all win tags start with P` AND `no ballot
carries chair`. Tested honestly — applied everywhere it fires, not only where
the answer is known:

| | valseed2 | detector |
|---|---|---|
| control | 56630/64802 = 87.39% | fires on 93 events |
| detector applied | **53221/64802 = 82.13%** | **10 of 93 correct** |

**−5.26 valseed2, precision 10/93.** Per §12a-i the guarded action fired 93
times, so this is a real negative and not a vacuous pass. **The inert win tier
is not reconstructible from public data.** It drops reachable wins from +2.07 to
roughly +1.4, and the total reachable seeding prize to about **2.8 of the 7.6
pairing points, roughly half of it wins.**

The product consequence is a per-event GATE with a visible reason, not silent
degradation: the conditions above are all detectable from the dump *as
conditions*, even where the missing values are not recoverable.

### The worked example, because this is the shape that gets through

tourn_10635 JV Parli runs clean: 55 entries, 55 distinct places, well-formed
JSON, no error anywhere — and disagrees with the published order on **54.48% of
pairs**, which is essentially random. Tiers 1-4 (`PWin`, `PPts -1HL`, `PPts`,
`POSd`) return **0 for all 55 entries** and the ordering falls entirely through
to the coinflip.

> **A guard that asks "is any value non-zero" does NOT catch this, because the
> coinflip tier is always non-zero.** The guard has to ask whether every
> SUBSTANTIVE tier is dead.
>
> **And it must not ask whether ANY tier is dead.** A `-1HL` tier is
> legitimately zero at round 1 — it drops the best and worst of a single score —
> and `-2HL` stays zero until round 5. Refusing on one dead tier discards real
> early-round boundaries, which is §12a-ii in reverse: shrinking what is
> measured to make it look clean.

### `point_increments` — a stripped setting that silently rounds points to integers

`order_entries.mas:1265-1277` sets the points tier's display precision from the
event setting: `tenths`/`half` -> 1 digit, `fourths` -> 2, **default 0**.
`:3997-4007` then applies `Math::Round::nearest(1/10**digits)`. With the setting
stripped, **every points value is rounded to a whole number** — measured, 171.0
against a published 170.76.

**This cannot move the ordering.** `tier_string` (`:3975`) ranks on the raw 100x
integer and the normalisation runs afterwards. It is a value-comparison artifact
only. But any comparison of computed values against published ones must get it
right: supplying `fourths` took three points tiers of one event from ~27% to
**72/72 = 100.00%** each, and corpus-wide the `points` name from 34.96%.

Across all points values, 90.3% are exact under `fourths` (digits = 2) and 4.9%
need digits = 1 — and which one an event used is recoverable from the precision
of its own published column, so the setting is inferable even though it is
stripped.

> A consumer that wants ORDERING truth should read
> `$entries{"tiebreak"}{$key}{$entry}`, which `:4009-4013` rounds to `.01`
> **unconditionally**, rather than `$entries{"tbs"}`, whose precision depends on
> a setting no dump carries.

### Provenance is MEASURABLE PER EVENT by sweeping the round boundary

The provenance ceiling is usually stated as an irreducible gap. Part of it is
not: a published `seed` set is generated at some moment, and which round that
was can often be recovered.

Win-count agreement against published is **bimodal, not gradual**. Across 37
events: **28/37 are exact on every entry (1690/1690 = 100.00%)** and the other 9
average 107/353 = 30.31%. Almost nothing in between, so a pooled 87.96% is
meaningless.

The diagnostic case is tourn_21287 Parliamentary: it matches **41/42 at the
round-5 boundary and 22/42 at round 6.** Its published `seed` set was generated
as of round 5 while the dump carries 6 prelims. Sweeping the boundary and taking
the best-matching round identifies when a set was really generated, instead of
assuming the last one — which converts part of the provenance ceiling from an
unknown into a measurement.

## 12. Current state of the port

`npdl_elo/tabsim.py`. Measured, not projected.

**Seeding**, validated against the seed result sets Tabroom itself published —
the only ground truth available for the intermediate rounds pairing needs
(612 events, 30,406 entries):

| metric | result |
|---|---|
| entries placed in the correct seed slot | 82.1% |
| events seeded perfectly end to end | 61.4% |
| top seed correct | 93.6% |
| adjacent-pair inversions | 6.2% |

**The single most important number in this document:** split by whether the
public export actually contains the data Tabroom seeded on —

| export status | entries correct | events perfect |
|---|---|---|
| **complete** (1,130 events) | **86.7%** | **65.8%** |
| incomplete (180 events) | 46.2% | 33.9% |

`web/api/download_data.mhtml:1686-1733` strips score rows from public downloads
on four separate conditions. Two of them are severe:

```perl
# Public downloads get zero results that aren't published
if ($json_tourn->{"public"} && $round_primary < 3) { next; }
# Public downloads for win/loss only get only that.
if ($json_tourn->{"public"} && $round_secondary < 3 && $score_tag ne "winloss") { next; }
```

A round below publication level 3 exports **no scores at all**; a round below
*secondary* level 3 exports **winloss only, with speaker points stripped**.
Measured across the corpus: of 3,480 prelim rounds, **301 are winloss-only and
298 have no scores at all — 17.2% incomplete**, affecting 21% of debate events.

For those events the port imputes an average for a round whose real points
Tabroom used. That is not a defect that can be fixed: the numbers that decided
those seeds are not in the data at any level of effort. 46.2% on them is close
to the information limit, and it drags the headline figure down by roughly five
points.

(Measured over 1,310 events / 64,802 entries — every debate event with a
published seed set and at least six placed entries. An earlier, narrower
612-event slice reads 79.6%; the difference is the event set, not a regression.)

Now implemented: `winloss`, `points` with `-1HL`/`-2HL` drops, `opp_seed`,
`opp_wins`, `opp_ballots`, `opp_points`, `ballots`, `coinflip`, `judgevar`,
`judgevar2`, `seed`, `rounds`, `losses`, `num_ballots`, `headtohead`, and the
`P`-prefixed aliases. Events using an H2H tag score 84.3% of entries.

By format: policy 85.4%, public forum 82.5%, LD 81.2%, parli 78.6%. Parli
restricted to tiebreak sets using only implemented tags: **86.9% of entries,
65.3% of events perfect**.

**Per-value accuracy** matters more than the per-entry figure, because one
wrong value shifts every seed after it. Measured truncation-aware (Tabroom
truncates published values to `digits` decimals, so a tolerance comparison
mis-scores them):

| tiebreak | value accuracy |
|---|---|
| `RandPm` / `Rand` | **100%** |
| `WinPm` | 96.6% |
| `PtsPm` | 96.0% |
| `PtsPm -2HL` | 95.9% |
| `PtsPm -1HL` | 95.5% |
| `OSd` (mean of opponents' seeds) | 73.5% |

`OSd` is the outlier, but it is not structurally broken: solving for the
denominator that reproduces each published value shows **88% are a plain mean
over exactly the opponent count this port computes**. Its error is inherited
and amplified - the inner ranking it depends on needs every prior value right.

By format: public forum 78.0%, policy 76.7%, parli 75.1%, LD 74.3%. Parli
restricted to tiebreak sets using only implemented tags: **86.1% of entries,
61.3% of events perfect** (248 events).

**The ceiling is known.** Ordering Tabroom's *own published values* under this
code's priority and direction logic scores **95.5% of entries and 81.5% of
events perfect** (449 events). So the ordering layer is essentially right, and
the entire gap to that ceiling is bad *values*.

**The ordering layer is now confirmed against the source, not inferred:**

- *Sort* (`:3704-3712`): tiers are walked in **reverse** priority order with
  stable sorts, which is mathematically identical to a lexicographic sort by
  ascending priority. Matches this port.
- *Tiers*: `%tb_tiers` is keyed by `$tb->priority` and `push`es, so several
  tiebreaks *can* share a tier and be summed. Checked across 480 published seed
  sets: **this never happens** - every tiebreak has its own priority.
- *Directions* (`:1198-1243`): an explicit table. `winloss`, `points`,
  `ballots`, `opp_wins` are high-better; `opp_seed`, `coinflip`, `ranks`,
  `losses` are low-better. All six directions used here match it.
- *Places* (`:3983-3993`): competition ranking with gaps - 1, 1, 3, 4, 4, 4, 7.
  Ordering compares raw `tbs`; place assignment compares
  `nearest(1, tbs) / 100`, which is why published ties (`-T`) exist at all
  despite a unique-per-entry coinflip being in almost every set. Real ties are
  rare: 123 `-T` in 21,034 places.
- *Accumulation* (`:1625`, `:3629`): `$total` resets per tiebreak;
  `$tier_total += $total * multiplier` sums within a tier. Each tiebreak
  carries its own round scope via `round_ids`.

Per-tiebreak, measured as *does my ordering match the published ordering for
this event*:

| tiebreak | agreement | status |
|---|---|---|
| `RandPm` (coinflip) | **100.0%** | exact, §3.1 |
| `WinPm` | 97.8% | good |
| `OpWPm` | 60.3% | mean not sum; residual unexplained |
| `PtsPm` | 52.3% | ~~unresolved — the blocking defect~~ **RETRACTED, see below** |
| `PtsPm -1HL` | 38.8% | ~~inherits the `PtsPm` defect~~ **RETRACTED** |
| `OSdPm` | 4.3% | ~~**wrong** — definition and/or direction~~ **RETRACTED** |

> **THE THREE STRUCK ROWS WERE PRODUCED BY BROKEN INSTRUMENTS, NOT BY THE
> ENGINE.** Do not restate them. Two separate defects, both of the §12a-iii
> shape, both of which made a working component look broken:
>
> 1. **The comparator modelled the published number as TRUNCATED.**
>    `order_entries.mas:3997-4007` divides `tbs` by 100 and applies
>    `Math::Round::nearest(1/10**tb_digits)` — a **round**. Truncation
>    mis-scores a correct value at a rate that depends on how many decimals the
>    value carries, and decimal count is driven by whether imputation fired. So
>    the instrument was *correlated with the variable being stratified on*,
>    which does not merely add noise — **it inverts the conclusion.** That is
>    how iteration 12 came to report the error as concentrated in the plain path
>    when it is concentrated in imputation and export stripping.
> 2. **Every harness that scored `opp_seed` fed it the WRONG SEED VECTOR.**
>    `tbval.py:61` and `oracle_cmp.py:56` both take `seed_order()`'s return
>    value — the **final place** map — and pass it back in as `seeds`. The
>    engine consumes the **`seed_skip`** ranking (`:1160-1173`). `seed_order`
>    itself uses the right one internally, so this was measurement-only and no
>    engine change follows from it. Corpus-wide on an identical denominator:
>
>    | tag | INNER `seed_skip` (correct) | FINAL place (what was measured) |
>    |---|---|---|
>    | `OSdPm` | 26059/31949 = **81.6%** | 19163/31949 = 60.0% |
>    | `OSd` | 6661/9268 = **71.9%** | 1969/9268 = 21.2% |
>    | `POSd` | 1219/2810 = **43.4%** | 1046/2810 = 37.2% |
>
> Against real Perl at intermediate round boundaries, with the display model
> corrected and the inner vector used, the port is **exact on every tiebreak
> the value oracle covers — 30,051 of 30,051 entry-tier values** across 24
> round boundaries in 5 events: `WinPm`, `PtsPm`, `PtsPm -1HL`, `PtsPm -2HL`,
> `RandPm`, `Bal`, `OpWPm`, `OSdPm`. The port's inner `seed_skip` vector is
> **210/210 = 100.0%** exact, read out of the oracle at the round-1 boundary
> where each entry has exactly one opponent so `OSd` *is* that opponent's inner
> seed.
>
> Bounds, because this is 5 events: the oracle's points tiers resolve only to
> ±0.5 (the rig never loaded `point_increments`, so `tb_digits` is 0 and every
> points value is rounded to a whole number), the sample is PF and LD with one
> protocol shape, and it contains no `PPts` and no `team_points`. This is not a
> corpus claim. The corpus claims are in §12c.

**Pairing**, replayed over 1,425 powermatched rounds / 36,460 rooms: exact room
reproduction **15.4%**. That number is bounded by seeding, not by the pairing
logic — a room can only be right if both entries' positions are right, and
positions are only 59% right.

### `PtsPm`: what is established

Each rule below was verified against published values, not inferred:

- **The total is the raw sum of every point score** — no averaging over judges
  or speakers (`$total += $round_score`, :2557). Published `PtsPm` equals this
  at a median ratio of 1.000.
- **Byes and forfeits draw the entry's own average.** Verified exactly: entry
  5587142, four scored rounds summing 106.75 plus an imputed 26.69 gives
  133.44, x2 = 266.88 against a published 266.90.
- **The high-low drop is over whole round totals.** Raced against per-judge and
  per-debater pools across 248 events: round totals fit **227 (91.5%)**,
  per-judge 8, per-debater 4. All three coincide wherever a round has one
  judge, which is most of them.
- **Mavericks are corrected per a stripped `mavericks` event setting**, four
  modes. Fitted per event: 87% `None`, 13% `double`. Applying any single mode
  universally fixes half the events and breaks the other half.
- **Bye rounding varies by event.** Some round the whole imputed block; others
  round the average to a whole point first (mean 29.33 imputes exactly 29.00,
  26.75 -> 27.00, 28.60 -> 29.00). Fitted per event; neither wins everywhere.

- **`P`-prefixed tags are chair-only variants** (`chair_ranks` publishes as
  `PRk`, "Parliamentarian rank"). The public dump sets `chair` on only 87 of
  81,658 ballots, so the filter is not reconstructible - but nearly every panel
  is single-judge, where chair-filtered equals unfiltered. Measured equivalent
  for `PRand` 100%, `PWin` 87.5%, `PPts` 82.5% of events, so they are
  implemented as aliases of their base computation.
- **`Z1`/`Z2` are judge-variance z-scores** (`judgevar`/`judgevar2`), with
  inputs from `judge_points_average.mas`: per-judge mean and *sample* stddev
  over every point score with `value > 2` across the whole judge CATEGORY (not
  the event), plus a category-wide mean/stddev that excludes elim and final
  rounds. The published value is additionally scaled by
  `this_round_sequence * max_entry`, which is constant across entries and so
  cannot affect ordering.
- **A tag may carry its multiplier** as a suffix (`OpW x5`), from
  `$tier_desc .= " x".$multiplier`.
- **The drop pool is per-judge-per-round in the source** (`:2514` pushes
  `$judge_points{$round}{$judge}`), equal to the round total only on
  single-judge panels. Implemented both ways and measured: whole-round totals
  score **79.6%** against **77.9%** for per-judge, because this port does not
  propagate maverick inflation into the per-judge values the way the source
  does. Round totals ship; the discrepancy is real and unresolved.
- **The high-low drop pools are built INDEPENDENTLY and may overlap**
  (`:2515-2553`). With 4 rounds and `-2HL`, `@drop_best` = the top two and
  `@drop_worst` = the bottom two together remove everything, and
  `$total = 0 if $total < 0` clamps. Guarding on `len(pool) > 2*drop` instead
  keeps the entire total and diverges completely on exactly those entries.
  Fixing this took `PtsPm -2HL` from **28.7% to 83.5%** ordering accuracy and
  events-perfect from 58.0% to 61.3%.
- **A win requires strictly more winning than losing ballots, counting only
  ballots with `forfeit = 0 AND bye = 0` on both sides** (`entry_wins.mas:188-204`).
- **Round scope follows the tag suffix.** `Pm` means prelim scope, and that is
  correct 99.4% of the time for `WinPm` and 99.9% for `PWin`. Bare tags
  (`Win`, `Pts`) use a different scope and fit neither prelim-only (71.9%) nor
  all-rounds (65.5%) cleanly - unresolved, but rare (906 values against 11,057).
- **Byes draw the entry's own average, not a maximum speaker point.** Both
  rules are implemented and fitted per event; across 375 fitted events the
  own-average rule wins 358, whole-point rounding 16, and a fixed 30 exactly 1.
  308 of those events contain entries with a missing round, so the comparison
  is meaningful.
- **The entry list of a result set is built only from entries competing in the
  round it was generated for** (`:357-362`): `elsif ($round_id == $this_round_id)`.
  Anyone who dropped earlier is absent, so their `tb_wins`/`seed` are undef and
  contribute 0 while still incrementing an opponent-mean denominator.
- **`ignore_results` rounds are excluded at the SQL level** (`:315-320`), so
  they contribute no panels, no scores and no opponents at all.
- ~~**Tested and REJECTED — restricting opponents to those with scores.**~~
  **STALE — THIS NEGATIVE HAS BEEN OVERTURNED AND THE BULLET IS RETAINED ONLY
  AS A WORKED EXAMPLE OF §12a-iii.** The original text read: *"`:400-403` only
  pushes an entry into `$panels{$panel}{"entries"}` when it has at least one
  score, which reads as though a scoreless opponent should vanish from
  opp_seed's denominator. Implementing that costs 15 points (79.6% -> 64.4%),
  so something else must repopulate that list."* The −15 points was an
  artefact of an opponent pool seeded over every entry ever seen in a prelim
  rather than only the `entry.active = 1` entries `order_entries.mas` ranks.
  Under the corrected pool the restriction **wins**, 69.1% against 65.4%, and
  it is worth +899 rooms and +1.57 valseed2. It is implemented. See §12a-iii,
  where this is the headline case.
- **The result set is "standings as of round N" (`$this_round_name`), not
  necessarily the last prelim** — but fitting that cutoff per event was tested
  end to end and every event fitted back to its full round count, scoring
  slightly WORSE than not fitting (81.48% vs 81.62%). Rejected.
- **A `chair`-filtered tiebreak has no tag suffix at all.** `entry_wins.mas`
  applies `winner.chair = 1` when the tiebreak sets it, but `:1457-1483` emits
  nothing to distinguish it, so a plain `WinPm` may silently be chair-only and
  the public dump sets `chair` on 87 of 81,658 ballots. This is a second
  quantity that is **not reconstructible from public data**, and it is a
  candidate cause for part of the residual 3.4% wins error.
- **`ignore_results` rounds and an early result-set cutoff were both tested and
  rejected** as explanations for the residual wins error: excluding one round
  fixes 2 events of 385, and fitting the cutoff round fixes 2 of 385. The
  residual (36 events) is unexplained. *(Instrument per 12a-iii: win counts
  only, which touch neither the opponent pool nor published-value precision —
  sound by triage, not re-run. Independently reconfirmed on the full corpus:
  excluding one round repairs 5 of 162 failing events.)*
- **`highlow_threshold` is implemented but disabled.** The gate exists in
  `points_total`, but fitting it against a single published `-1HL` tag
  overfits and cost more than it gained (78.48% -> 78.27%), so it stays unset.
  *(Instrument per 12a-iii: points, which use no opponent data — sound by
  triage.)*
- **The seed that feeds `opp_seed` is not the final seed.** This was the single
  largest defect. `order_entries.mas:1160-1173` obtains it from a recursive
  `order_entries` call with `seed_skip = 1`. That inner run makes no further
  recursive call, so its own `opp_seed` evaluates to 0 for every entry, and
  `next if $opp_seed_done && $seed_skip` (`:1190`) then skips **every tier after
  it**. The effective inner ranking is therefore only the tiebreaks *strictly
  before* `opp_seed` - for a set like `WinPm -> OSdPm -> RandPm -> Ballots`
  that is **wins alone**, leaving large tie blocks that competition ranking
  spreads out. Using the full tiebreak set produces a completely different seed
  vector. Fixing this moved parli from 75.8% to **84.7%** and overall from
  69.3% to **75.2%**.
- **A bye is credited the round's full ballot complement** for the `ballots`
  tiebreak (`:1745-1762`): `$bye += $max_score_count{"winloss"}{$this_round}`,
  not one ballot. Worth a further +1.4% on parli and +1.8% on top-seed accuracy.
- **A win is strictly more winning than losing ballots**, with `forfeit` and
  `bye` ballots excluded from both counts (`entry_wins.mas:184-204`); byes are
  credited separately and only where no `winloss` score exists.
- **There are two imputation paths, not one** (`:2474-2508`). `$bye` covers
  flagged byes and forfeits; `$averages` covers any round in the tiebreak's
  scope where the entry has *no scores at all* - a round they simply did not
  compete in. Both draw the entry's own average. Implementing the second lifted
  parli from 73.0% to **75.8%** and overall from 66.7% to **69.3%**.
- **`max_score_count`** (`:711-737`) counts scores per (round, tag, entry)
  across all that entry's ballots and filters `score.value > 0`; zero-valued
  points must not be counted when detecting a short-handed entry.

With all of that, **78.6% of events** have a self-consistent `PtsPm` and
**74.2%** a self-consistent `-1HL`. The remaining ~25% are not explained by any
combination tried, and that residual is the whole of the remaining error.
`order_entries.mas:2177-2615` still has untraced logic around `%student_points`,
`$tourn_total / $tourn_count`, `$averages` and `tb_highlow_threshold`.

### `OSd` is the dominant defect — seed basis closed, opponent set fixed

*Status: `OSdPm` now reproduces 62.1% of published values (107 events exact),
up from an apparent 49.0%. Part of that gap was a measurement bug and part a
real fix; both are documented below. It remains the largest known defect.*

An earlier draft claimed `OSd` needed no fix because its error was "downstream
of seeding". **That was wrong.** Segmenting parli events by tiebreak-set
composition isolates it:

| parli tiebreak set | entries correct | events perfect |
|---|---|---|
| points, **no** opp-seed | **75.9%** | **58.5%** |
| points + opp-seed | 60.8% | 32.0% |
| **no points**, opp-seed | **39.4%** | **4.3%** |

Sets without an opp-seed tiebreak do far better than sets with one. `OSd`, not
`PtsPm`, is what is holding parli back.

What is established: the shape is `mean of opponents' seeds` over every prior
panel (`order_entries.mas:3524-3554`), and on many events it reproduces
published values *exactly* — 25.25, 16.80, 29.80, 30.20, 34.00, 40.00, 10.60,
17.00, 21.25, 26.40, 17.60 all matched to the cent against mean-of-published-
places.

**The seed basis is CLOSED — it is not the defect.** This was the standing open
lead, and it is now ruled out as a *class*, not merely unconfirmed. Measured
over all 44,027 published `OSd`/`OSdPm`/`POSd` values in the corpus, holding the
formula fixed and varying only the seed vector fed to it:

| seed basis for `OSd` | first measured | **re-audited** |
|---|---|---|
| **inner ranking, tiebreaks before `OSd` (what the port does)** | 57.6% | **71.4%** |
| the port's own full final place | 36.6% | 47.1% |
| **PUBLISHED final place — an oracle, not available in production** | 53.6% | 55.7% |

*Instrument (per 12a-iii): first measured under `pool=all-entries`,
`opponents=all`, both later found broken. **Re-audited** under `pool=active`,
`opponents=score-row`. Conclusion unchanged and the margin widened from 4.0 to
15.7 points. Note: "oracle" here means the computation was **fed the published
places as an input** — it is a Python experiment, not a run of Tabroom's Perl.*

The argument is the third row. Handing the computation the *real* published
final place still underperforms what the port already does. So no better seed
vector exists to be found: the residual cannot be a seed-basis problem, because
the best possible seed basis is already beaten. The earlier per-round table
(66.0% for "final end-of-prelims place") measured a different, narrower parli
subset and should not be read as pointing anywhere.

The ranking style was varied too, and competition ranking wins by a wide margin:

| ranking style of the seed vector | first measured | **re-audited** |
|---|---|---|
| **competition rank (current)** | **57.6%** | **71.4%** |
| ordinal, no ties | 36.5% | 47.2% |
| dense rank | 25.1% | 32.6% |

*Instrument: as above. Conclusion unchanged; every alternative lost by MORE
after the correction, not less. Deduplicating opponents was also tested and lost
narrowly (57.4% on the original instrument).*

Four further eliminations, from source rather than from fitting:

- The port's inner ranking genuinely matches `order_entries.mas:1137-1173`.
  `$seed_skipper` is 1 for the normal prelim call, so the recursive call runs
  with `seed_skip=1`; `next if $opp_seed_done && $seed_skip` (`:1189`) then drops
  every tier after `opp_seed`; and `opp_seed` is itself inert inside that call
  because `$entries{"seed"}` is unpopulated there. There is no discrepancy to
  exploit.
- `$needs{"seed"}++ if ... eq "opp_seed"` (`:779`) means the seed vector *is*
  computed for opp-seed-only tiebreak sets, so those sets are not a special case.
- The round scope is already right: the corpus contains only
  prelim/highlow/highhigh/elim/final/runoff, so "not elim, runoff or final"
  (`entry_wins.mas:52-62`) is exactly the port's prelim set.
- **Tier grouping is not the explanation.** `%tb_tiers` groups by `priority`
  (`:258`), and two tiebreaks sharing a priority publish as a single `A+B` tag
  (`:1246`). The corpus contains **zero** tags containing `+`. Every published
  tier is one tiebreak, so `tier_string` cannot be grouping anything differently
  from the flat `result_keys` order.

### The opponent set — resolved, and a rejected hypothesis that was confounded

The seed basis being closed, the remaining freedom is the *opponent set*, and
that is where the defect was.

**First, locate it.** Our value is `S/n` over an entry's opponents. If the
rescaled published value `P` satisfies `S/P = n`, the count agrees and the seed
values are wrong; if `S/P` is a different integer, the count is wrong. Solved
across 43,936 entries: of the mismatches only 135 implied a count different from
ours, 3,562 implied exactly ours, and 12,535 admitted no integer solution.
**The count was right and the values were wrong**, with our mean running high by
0.2–0.4 of a seed. (A shallower inner ranking was the obvious way to produce the
extra ties that would explain a high mean; it was swept and is far worse at
every depth — 0.9% / 26.6% / 44.0% against the full depth. Dead.)

**A measurement error that inflated the defect.** `order_entries.mas` ranks only
`entry.active = 1` entries, so an opponent who dropped has no
`$entries{"seed"}` — undef, summing as 0 — while `$count++` still fires
(`:3536-3546`). Seeding over every entry ever seen in a prelim gives those a
real nonzero seed and biases every opponent-family tiebreak upward. Any
validation harness must filter the pool to the published `seed` set. Doing so
moved `OSdPm` from an apparent 49.0% to **58.4%** with no engine change at all:
part of the "dominant defect" was the instrument.

**The find.** `order_entries.mas:399-404` pushes an entry into
`$panels{$panel}{"entries"}` only `if ($score_id)`, so a co-competitor with no
score row is not an opponent. This port previously recorded that restriction as
tested and wrong (79.6% → 64.4%) — **that measurement was confounded by the pool
bug above.** Re-measured under the correct pool it wins, 69.1% against 65.4%.

Two cautions attach to that number. It must be scored on a **fixed
denominator**: restricting the opponent set leaves some entries with none, and
letting those vanish flatters the restriction to 71.4% on its own shrunken
denominator against the honest 69.1%. Per `:3549`, `$count == 0` leaves `$total`
at 0, so such an entry scores 0 rather than dropping out.

Applied, this moved `OSdPm` to **62.1%** of values and 107 events perfect
(from 61), `OpWPm` to **92.2%** (149 events, from 112), end-of-prelim seeding to
**87.07%** of entries, and powermatched room reproduction to **18.2%**.

`OSd` is still the largest known defect at 62.1%. But the general lesson is
worth more than the number: **a hypothesis rejected by measurement is only as
good as the instrument that rejected it.** This one sat in the code as a settled
negative with a specific figure attached, and the figure was produced under a
bug. Any "tested and rejected" note in this port that predates the active-pool
fix should be re-run before it is trusted.

**Seeds are competition-ranked, not dense.** `order_entries.mas:3983-3993`:

```perl
if ($tier_string eq $last_string) { $delayed_count++; }
else { $count++; $count += $delayed_count; $delayed_count = 0; }
$entries{"seed"}{$entry} = $count;
```

Tied entries share a place and the next distinct entry skips the whole tied
block — 1, 1, 3, 4, 4, 4, 7. This is now implemented, but it barely moves the
result (73.2% -> 73.3% on clean parli sets) because `RandPm` appears in nearly
every set and is unique per entry, so computed orderings almost never tie.

**This was proposed as the open lead, and it is now closed.** The reasoning was
that Tabroom's published places *do* contain ties (`3-T`), which looks impossible
if `tier_string` included a unique-per-entry coinflip — so `%tb_tiers` must group
or exclude tiebreaks differently from the flat published `result_keys` order.

It does not. `%tb_tiers` is keyed on `priority` (`:258`), and two tiebreaks
sharing a priority concatenate into one tag with a `+` separator (`:1246`).
Sweeping every published tiebreak set in the corpus finds **zero** tags
containing `+`: every published tier is exactly one tiebreak, and the flat
`result_keys` order is the true tier structure. So this explains neither the
`OSd` residual nor the `PtsPm` gap, and the published ties must arise elsewhere —
most plausibly from entries whose coinflip tier was never reached because they
were already separated, or from places written by a different code path than the
one that writes tiebreak values.

Two independent lines now point at that last possibility — see the next section:
the published `seed` result set can disagree with the order the engine actually
used, so published *places* are not a clean oracle for published *values*.

### The provenance ceiling: published results are a snapshot, not a replay

Some seeding error is unreachable no matter how good the model gets, because the
published result set does not always describe the ballots that are published
beside it. Three independent observations, from three different directions:

1. **Wins that no rule can produce.** Event 271855, entry 5568158: six clean
   single-judge prelim panels, three of them carrying `winloss = 1`, and a
   published win count of **2**. No path through `entry_wins.mas` yields 2 from
   those ballots. Corpus-wide, wins reproduce at 94.9% with errors running
   overwhelmingly one way (ours too low), and excluding one round per event —
   the `ignore_results` hypothesis — repairs only 5 of 162 failing events.
2. **One-team cascades.** 64 of 120 failing bracket events become exactly right
   by moving a single team, and none of those teams tie on any published
   tiebreak value — so the disagreement is not a tie broken differently.
3. **The coinflip.** §3.1 already records this: 14 of 14 misses fall in one
   tournament whose other 907 values matched, consistent with entries edited
   after the seed was published.

The practical consequences:

- **100% was never available** on any metric scored against the published `seed`
  set. Treat a residual of a few percent there as provenance, not modelling.
- Before asking *which tiebreak is wrong*, ask **how many teams must move**. A
  one-team move with no tied values is provenance; a broad reshuffle is a bug.
- Metrics scored against *hard observables* are not subject to this. The break
  field taken from the first elim round (§7.1) is one such observable, which is
  why it should be preferred over the published `bracket` set — see §7.1.

### Pairing

Replayed over 1,425 powermatched rounds / 36,460 rooms: exact room reproduction
**14.9%**, bounded by seeding rather than by the pairing logic — a room can only
be right when both entries' positions are right.

**Not yet good enough to ship.** The per-feature gate suppresses everything at
this accuracy, which is the correct outcome for now. The one number that is
finished is the tie rate (§5.6): the pairing layer itself is faithful.

---

## 13. The pairing layer, closed — what carries the metric and what is left

> **Scope.** This section is about POWERMATCHED PAIRING only (GOAL 1). It records
> what was measured when the layer was closed, including two levers that turned
> out to need no work and one that had been carrying the metric unmeasured since
> it was written. Numbers are on the 806-dump corpus, denominator **116753**
> rooms over 4206 rounds, computed from the dump alone before engine state
> exists (§12a-ii). Field reconstruction is the LIVE-REALISTIC rule unless
> stated: the field for round i is every entry in round i-1's sections, so
> round i is never consulted for the field.

### 13.1 Where GOAL 1 stands, and what each piece is worth

| engine | rooms exact | whole rounds |
|---|---|---|
| `round % 2` side lock, no bye pseudo-entry | 52274/116753 = 44.77% | 793/4206 = 18.85% |
| + the side_locked detector | (see §13.2) | |
| entry state before the bye work | 54692/116753 = 46.84% | 661/4206 = 15.72% |
| **current, live-realistic field** | **57358/116753 = 49.13%** | **841/4206 = 20.00%** |
| current, perfect field | 58737/116753 = 50.31% | 864/4206 = 20.49% |

Random baseline: under a uniformly random perfect matching a specific pair
appears with probability `1/(N-1)`, giving **2127/116753 = 1.8%**. Quote it next
to the headline; a metric never compared against chance is a metric that can be
silently broken, and this project shipped a 0.003% figure for most of a session
on a stratum where chance scores 2.40%.

**The live-realistic row is the product number.** The perfect-field row prices
ENGINE changes in isolation and must not be quoted to a user. The true live
figure is between them, and closer to the top: the field rule reconstructs the
true field exactly on **3439/4207 = 81.7%** of rounds, and its error is
one-directional (+1 entry on 515 rounds, +2 on 128, −1 on only 28) because it
over-includes teams that dropped between rounds. An extension reading the live
entry list knows those drops, so 81.7% is a floor and so is 49.13%.

> Score field reconstruction on EXACT SET MATCH, not entry-wise. Entry-wise it
> reads 99.94% and looks solved. `pair_debate.mas:287` branches on
> `$entry_count % 2`, so one wrong entry flips the bye on or off and re-brackets
> the whole event — the failure is not graceful and the entry-wise figure hides
> it. The dump's own `active`/`dropped` flags score WORSE (71.8%): they are
> end-of-tournament state and delete every team that dropped at any later point.

### 13.2 The side_locked detector — the largest single thing in the engine, and it was never measured

`side_locked` is not a tuning knob, it is the CHOICE OF WHICH REGIME TO FOLD
UNDER. `:79` defaults it to `round->name % 2`, which is public — but
`no_side_constraints` (event) and `sidelock_against` (round) both override it and
both are stripped from every dump (§2). Getting it wrong does not degrade a
round, it destroys it.

**The detector.** `make_pairing_hash.mas:352-360` sets `sidedue` to the opposite
of the previous round's side under a lock and to **0** when free, so the R-1→R
side FLIP RATE reads the lock directly off published results. `State.flip_ok` /
`flip_tot` pool that rate across every EVEN round already played (`replay` skips
odd names), and `pair_round_debate` uses it to SET `side_locked = False` — it
decides, it does not merely exclude rounds. It is **causal**: `replay(pre, i)`
sees only rounds before the one being predicted.

**Pricing, by switching it off.** The whole delta is confined to the rounds whose
call it changes, and both untouched strata are bit-identical — a control that
cannot move if the mechanism is what we think it is. The two arms are joined
per round, and **the join asserts that the per-round denominator is identical in
both arms before anything is compared** — a silently moved denominator is
§12a-ii in join form and would read as a clean result:

| stratum | rounds | rooms | detector OFF | detector ON | delta |
|---|---|---|---|---|---|
| **CHANGED — called FREE** | **367** | **15031** | **1493 = 9.9%** | **6577 = 43.8%** | **+5084** |
| even, unchanged (both LOCKED) | 1586 | 39795 | 20273 = 50.9% | 20273 = 50.9% | **+0** |
| odd (detector inert) | 2253 | 61927 | 30508 = 49.3% | 30508 = 49.3% | **+0** |
| TOTAL | 4206 | 116753 | 52274 = 44.8% | 57358 = 49.1% | +5084 |

**+5084 rooms / +4.36 points — larger than the bye pseudo-entry fix (+2639).**
Note the OFF column on the changed rounds: **9.9%**. Pairing a genuinely free
round under a lock is destruction, not degradation, which is the settings sweep's
"0.0% of whole fields survive a `side_locked` flip" appearing independently in
the rooms metric.

> **This detector was inherited, carried the metric from the beginning, and had
> never been turned off to see what it was worth.** Measuring an existing
> component can be worth more than building a new one — it tells you where the
> value actually is. Before doing this, the layer's headline improvement was
> attributed almost entirely to work done during the session.

**The threshold is optimal, and NOT fitted.** Sweeping it against rooms-exact
would be fitting (§12a-ii). It does not matter here, because rooms-exact and
HELD-OUT accuracy peak at the same value — and held-out accuracy is scored
against round i's OWN sides, which the detector never sees:

| threshold | rooms exact | held-out accuracy (truth ≥ 0.70) | even rounds called FREE |
|---|---|---|---|
| OFF | 52274 = 44.77% | — | 0 |
| **0.75 (committed)** | **57358 = 49.13%** | **1733/1887 = 91.8%** | 367 |
| 0.85 | 57328 = 49.10% | 1719/1887 = 91.1% | 389 |
| 0.90 | 57246 = 49.03% | 1689/1887 = 89.5% | 419 |

Two criteria on different data, same answer. No change was made.

#### The detector's limit is RECALL, not precision — and that is the whole frame

The detector's error is one-sided: at truth ≥ 0.70 it says LOCKED-when-free
**142** times against FREE-when-locked **12**. Read carelessly that is alarming,
because a wrong `side_locked` call destroys a round. Read correctly it is the
safe failure:

- **Precision is high.** Among the 367 rounds it calls FREE: **274 improved, 58
  got worse, 35 unchanged; +5271 rooms gained against −187 lost** — right about
  **28:1**. The calls it makes are good calls.
- **Recall is the gap** — roughly **74%** of genuinely free rounds get called.
- **The 142 and the 12 are not the same kind of error, and the 142 are not wrong
  calls at all.** They are rounds the detector never calls, which fall back to
  the `round % 2` default. Scored against independent force-ON/OFF labels the
  same asymmetry appears: the LOCKED class is reproduced perfectly and the (very
  few) FREE labels are missed — the same missed cases, seen through a second
  instrument.

A recall limit whose calls are right 28:1 is a categorically different and far
safer situation than a precision failure. It bounds the value left on the table;
it does not put the rounds already being called at risk.

**And the threshold is the wrong instrument for recall — this was tested, not
assumed.** The obvious fix is to loosen the threshold so more rounds are called
FREE. **It does not work.** Raising 0.75 → 0.90 recovers **4** of the 142 while
creating **48** new false-frees, and both rooms and held-out accuracy fall. The
flip-rate signal does not separate the remaining cases at any threshold, so **the
conservative bias is correct rather than a miscalibration.** Recorded because the
retraction is the finding: the "there is obvious headroom here" reading was
stated, tested, and withdrawn with numbers.

> **Bound on that 74%, and it runs in the flattering direction.** The held-out
> truth is round i's own flip rate ≥ 0.70 — held out from the detector, but the
> SAME KIND of statistic, not an independent observable. If some of the 142 are
> genuinely locked rounds whose flip rate was dragged below 0.70 by byes and
> absences, then the detector is right, the truth proxy is wrong, and real recall
> is BETTER than 74%. Quote it as *"roughly 74%, with the denominator uncertain
> in the direction that flatters us."*
>
> **OPEN, and bounded:** forcing `side_locked` ON/OFF through real Perl on a
> sample drawn specifically from those 142 disagreements settles which. That is a
> dozen cases, not a corpus. It is a measurement, not a lever — it can only make
> the detector look as good or better, and cannot reopen `side_locked` as a
> source of gain. **`oracle` to record the result here.**

Coverage is **1590/1887 = 84.3%** of even rounds; the rest are an event's first
even round, which has no prior even round to pool and falls back to `round % 2`.
Pooling across all prior even rounds beats labelling from the first one.

#### VALIDATION — the ground-truth measurements behind the numbers above

**1. The override rate is 23.50%, and the instrument has a live negative
control.** `make_pairing_hash.mas:352-360` sets `sidedue` to the OPPOSITE of the
previous round's side, and to **0** when the round is not locked. So the R-1→R
flip rate reads the lock straight off the dump. Measured on **6635** powermatched
rounds:

| | n | median | p90 |
|---|---|---|---|
| odd rounds (known FREE) | 3414 | **0.500** | 0.625 |
| even rounds (default LOCKED) | 3221 | **1.000** | 1.000 |

Odd rounds landing exactly on chance is the negative control — the instrument
reads "unlocked" correctly on rounds we know are unlocked. Even rounds are
two-humped with a thin valley (155 rounds in 0.55-0.70), so the 0.70 cut is
justified by the odd-round p90 rather than chosen. **757/3221 = 23.50% of even
rounds are observed NOT locked** (`no_side_constraints`); 116/3414 = 3.40% of odd
rounds ARE locked (`sidelock_against`).

It behaves as an EVENT property, which is what a stripped event setting predicts:
**95.8% of events are unanimous** across their even rounds, and **25.2% of events
are all-free**. Labelling an event from its FIRST even round predicts the rest at
**95.68%** against **71.98%** for the `round % 2` default — **+23.7 points**.

**2. Independent confirmation by a different observable — 62/62.** The flip rate
reads which SIDES were assigned. Forcing `side_locked` ON vs OFF through real
Perl and scoring against the round that was actually paired reads which OPPONENTS
were given. They share no assumptions. Where the winning arm clears an absolute
bar (reproduces the round at ≥ 0.70), the two agree **62/62 = 100%**, including
**2/2 in the FREE direction** — and those two are the sharpest evidence in the
investigation: `ON=0.09/OFF=1.00` and `ON=0.00/OFF=0.78`. On a genuinely free
round the unlocked arm reproduces the observed pairing almost exactly.

> **The absolute bar is load-bearing and is validated by two unrelated
> arguments.** Ungated, the A/B produced 15 FREE labels of which **10 were false**
> — it was picking whichever arm fit LESS BADLY on rounds neither arm could
> reproduce. Separately, ungated labels are only **94.6%** stable across runs
> (`PERL_HASH_SEED` is free and `setbracket:881`/`:896` resolve school ties by
> hash order), while the gated set is **59/59 = 100%** stable — and every unstable
> label is one of the same spurious FREEs. Two unrelated failure modes cut at the
> same place.
>
> **RULE: a two-arm A/B label is valid only where the winner clears an ABSOLUTE
> bar, not merely where it beats the other arm.** A relative winner between two
> failing arms is a coin flip dressed as a measurement.

**3. The FREE class, confirmed at population level — and the asymmetry matters.**
Building both classes by an identical method so noise is matched, then asking
whether `(OFF − ON)` runs positive on flip-rate-FREE events and negative on
flip-rate-LOCKED ones. 372 cases:

| class | n | mean ON | mean OFF | mean OFF−ON | OFF beats ON |
|---|---|---|---|---|---|
| LOCKED | 200 | 18.23% | 8.22% | **−10.01%** | 22/200 = **11.0%** |
| FREE | 172 | 8.99% | 10.71% | **+1.72%** | 81/172 = **47.1%** |

**Separation +36.1 points**, converging as n grew (+49.2 → +41.1 → +39.0 →
+36.1). The sign flips between classes, which noise common to both arms cannot
manufacture.

> **State the asymmetry rather than smoothing it.** LOCKED is STRONGLY confirmed —
> forcing the lock ON reproduces those rounds far better. FREE is confirmed only
> in the WEAKER sense that the locked-arm advantage VANISHES; OFF does not then
> reproduce those rounds well (10.71%, and 47.1% is chance). On a free round the
> sides are decided by something neither arm models. **The claim that survives is
> "the detector separates lock-in-force from not-in-force". It is NOT evidence
> that an unlocked round can be reproduced.**

#### The 74% recall figure is SUPERSEDED — the denominator was wrong, not merely uncertain

The bound stated above named the exact failure that then occurred. Splitting the
142 by whether the detector had any data to act on:

| bucket | n | what it is |
|---|---|---|
| **coverage gap — NOT a miss** | **127** | `flip_tot < 10`: no prior even round existed, so the detector never acted and the round fell back to `round % 2`. **125 of 127 are round 2** — structurally the first even round of an event. |
| **real threshold-attributable miss** | **15** | the detector had coverage and still said LOCKED. **10 of the 15 are within 0.10 of the cut.** |
| FREE-when-locked | 12 | the other direction, all round 4 or 6 |

So the corrected figures are **98.3% accuracy on COVERED rounds** —
`(1590 − 27)/1590`, what the mechanism is worth where it runs — and **91.8%
end-to-end**, including the rounds where it is inert but the engine must still
pair. Both are true and they answer different questions.

**There were 15 threshold-attributable misses, not 142**, which independently
reconfirms that the threshold is the wrong instrument: 15 is the entire
population a threshold change could ever have helped, and 10 sit exactly where
the truth proxy is least reliable.

#### The per-case question was input-bound, then a spy capture settled it

Forcing ON/OFF on individual disputed rounds first failed, and the reason was a
property of the INPUTS rather than of the engines:

| how the case inputs were built | mean reproduction of the observed round |
|---|---|
| **spy-captured** `%entry_by_id` (live capture) | **62.9%** — gate passes |
| rig-seeded reconstruction (real `order_entries` seeds) | 0-31% — gate cannot pass |
| published-place reconstruction | 9.3% — gate cannot pass |

Reproduction is governed by having the engine-exact **entry set, sidedue vector
and preclusion set**; seeding alone is not enough. Tested rather than assumed:
six candidate rounds were rig-loaded and A/B'd and **0 of 6 cleared the bar**.
Lowering the bar to make labels appear would manufacture the result — the same
move as shrinking a denominator — so it was not done, and an earlier cheap-input
attempt that returned "63.64% FREE" is recorded as **not a finding**, only so
nobody revives it.

**The capture was then built** (`field`), and it is **DUAL-ARM**, which is what
makes it sound. `sidedue` is computed FROM the `side_locked` decision
(`make_pairing_hash.mas:352-360`) and then mutated by the side-evening pass at
`:220-266`, which runs only under a lock. So a case captured under one setting
has a sidedue vector that is **infeasible** under the other — forcing the lock ON
over an all-zero sidedue is a degenerate configuration, not a comparison. Each
arm therefore carries its own captured `entry_by_id` and `precluded`, and the A/B
compares **two feasible configurations**.

24 cases shipped of 27 captured. **The 3 drops are informative**: all fail on the
locked arm only, and all three have near-tied largest schools — `setbracket:881`/
`:896` picking "school with the most teams" via strict `>` over unsorted keys, so
a hash-order tie is load-bearing. Those rounds were never labelable by any
instrument, and dropping them is correct rather than a compromise.

**Result — mean best-arm reproduction 64.1%, matching the 62.9% spy regime, and
9 of 17 clear the absolute bar:**

| bucket | A/B'd | pass the bar | real Perl says |
|---|---|---|---|
| **A — real detector miss** (detector LOCKED, truth FREE) | 7 | 3 | **FREE 3/3** |
| **B — FREE-when-locked** (detector FREE, truth LOCKED) | 10 | 6 | **LOCKED 6/6** |

**Both buckets resolve, in opposite directions, which is what a working
instrument looks like.** The A-bucket misses are genuine — those rounds really
were free and the detector really missed them (`ON=0.00/OFF=1.00`,
`ON=0.40/OFF=1.00`, `ON=0.10/OFF=0.81`). The B-bucket calls were genuinely wrong
in the catastrophic direction — those rounds really were locked
(`ON=1.00/OFF=0.31`, `ON=1.00/OFF=0.14`, `ON=1.00/OFF=0.40`, `ON=0.88/OFF=0.24`,
`ON=0.82/OFF=0.08`, `ON=0.71/OFF=0.57`), and three of them reproduce the observed
round **perfectly** under the lock.

So the recall figure stands at **98.3% covered / 91.8% end-to-end with 15 real
misses**, and the 15 are now confirmed real rather than suspected artifacts.

#### `sidelock_against` caught on the EVEN side — a new finding, confirmed 6/6

The detector's false-FREE calls are **not threshold noise. They are a distinct
mechanism.**

Of the 12 FREE-when-locked rounds, five have a held-out flip rate of exactly
**1.000** while their event's prior rounds pool to 0.36-0.73 — a *perfectly*
locked round inside an event that looked free earlier. **No threshold produces
that pattern**, which is what marked it as mechanism rather than miscalibration.

It is the signature of **`sidelock_against`** (`pair_debate.mas:66-77`), the
ROUND-level override that turns the lock on for a single round independently of
the event setting. §13.2 measures that channel at **3.40%** from the odd side,
where it cannot be labelled at all — these are the **only observable EVEN-side
instances**.

**Forcing the lock ON reproduces those rounds and forcing it OFF does not, 6/6
above the absolute bar**, three of them at `ON = 1.00`. The hypothesis is
confirmed.

> **Consequence for the detector, and it is a real limit rather than a tuning
> error.** A prior-round flip rate cannot see a round-level setting — by
> construction, because the setting applies to a round the detector has not
> observed yet. So this class of false-FREE is **unreachable by any threshold**,
> which is the same conclusion the threshold sweep reached from the other
> direction. It bounds what the mechanism can ever achieve; it does not indict
> the 0.75 cut.
>
> The rounds are rare (12 observed on the even side) and the detector's calls are
> still right 28:1 overall, so this is a documented ceiling, not a defect to fix.

### 13.3 The coinflip is closed — three independent confirmations, no work item

Recorded because it was twice proposed as a fold-level lever and is not one.
§3.1 and §5.9a establish the tiebreak itself; this is the pairing-side closure.

1. **Already implemented and already applied.** `coinflip()` is source-exact —
   `str(entry_id * epoch)[-8:-3]` is precisely Perl's `substr($s, -8, -3)`, where
   a NEGATIVE length means "leave that many characters off the end". **3374/4206
   = 80.2%** of scored rounds carry a coinflip tier in the protocol applied.
2. **It is a SEEDING tier, not a fold tiebreaker.** It enters through
   `seed_order` → dense `seed` → SOP. `bracket_pair`'s sort at `:1483-1492` is
   `SOP` then `seed` and **nothing else** — ties below that fall to
   `keys(%bracket)`, Perl hash order. There is no third key for a coinflip to be.
3. **And that site is tiny.** Entries tied on BOTH SOP and seed: **2966/378060 =
   0.78%**; brackets containing such a tie: 349/26312 = 1.33%. Even a faithful,
   perfect third key would be worth ≈1.3 points, and none is faithful.

Independently, substituting Tabroom's published coinflip into 1,020 events moves
**zero** entries (§12) — decisive given that 55.70% of the field is tied on every
higher tier at the round-1 boundary.

### 13.4 Two invented determinisms, disclosed

Both are places the port is more decisive than the source. Neither is removed;
both are labelled at the site so they cannot be silently load-bearing.

| site | deviation | measured |
|---|---|---|
| the bracket-walk `guard` | `guard < 4 * (hibracket + 2)` is **not in `pair_debate.mas:410`**, which is a bare `while ($x > -1)`. Where the real engine loops, the port returns a TRUNCATED pairing, and a truncated pairing is indistinguishable from a wrong one in any agreement metric. | `pair_core_guard_hits` = **0 trips** across 4206 rounds. Latent in the hard strata, not currently active. |
| `bracket_pair`'s third sort key | the port appends the entry id after `(SOP, seed)`; the source has no third key and falls to hash order. | reached by 2966/378060 = 0.78% of entries (§13.3). Kept because replacing determinism with a coin toss adds metric noise for no gain. |

A third faithfulness gap is counted rather than acted on: `:360-366` bails to
disaster mode when `min_possible_opponents == 0`, i.e. Tabroom declines to pair
the field at all. The port pairs it anyway — **21/4206 = 0.50%** of rounds.
Routing those to `pair_powered.mas` is a behaviour change of unknown sign and
wants its own measurement, not a drive-by.

### 13.5 Why the remaining headroom is NOT in the pairing layer

Splitting rooms-exact by whether the port reproduces the event's published
seeding exactly, **size-matched** because seeding and pairing are both harder on
big fields (§12a-ii):

| field size | seeding EXACT | seeding NOT exact | gap |
|---|---|---|---|
| 06-15 | 1325/2301 = 57.6% | 352/710 = 49.6% | +8.0 |
| 16-31 | 5193/8464 = **61.4%** | 1438/3951 = 36.4% | **+25.0** |
| 32+ | 36447/63053 = **57.8%** | 13982/38274 = 36.5% | **+21.3** |

A 21-25 point gap in the two bands holding 93% of the rooms, surviving
size-matching. Consistent with the fold measuring 99.2-99.4% against real Perl
when handed rig seeds: where the seeds are right the fold delivers, and where
they are wrong it cannot.

> **This is an association between an event-level property and a round-level
> metric. It is deliberately NOT converted into a rooms prize.** The
> displacement→rooms chain must not be closed by one agent — a previous attempt
> overstated it 8× through per-entry double counting. What is asserted is the
> direction and that it is size-matched.

Two further results say the residual is not bracket composition either. Of 57622
misses, **84.2% are the wrong opponent in the RIGHT win bracket** against a
**31.8%** random baseline, with a baseline-engine control at 15.4% cross-bracket
against the fixed engine's 15.8% — the bye work did not consume a cross-bracket
residual, there was never predominantly one. And of the same-bracket misses,
**99.9% (free) / 90.6% (side-locked)** are cases where the true opponent was
LEGAL AND AVAILABLE and simply ordered past; constraint over-exclusion is
0.1-0.2%. **The lever is the SOP ordering key, and SOP is built from seeds.**

### 13.6 The closure, with its bound

**"Done" means: no remaining lever in this layer that a gain can be measured
from. It does NOT mean provably at the ceiling.** The case:

- fold execution is at or above the oracle's own run-to-run noise floor on every
  stratum that instrument can resolve, odd and even, side-locked and free;
- bracket boundaries are contradicted on only **12/1871 = 0.64%** of even fields
  by a parity argument that needs no oracle (§13.7);
- the one fold-internal tiebreak site is ≤1.3 points and has no faithful fix;
- `side_locked` and the coinflip are both closed above;
- and the residual tracks seeding accuracy, size-matched.

**The honest gap.** Even on the seeding-EXACT arm the port sits at ~58-61%
against a ~95.6% effective ceiling. Those ~35 points are **not decomposed**. They
are some mixture of: event-level FINAL seeding being an imperfect proxy for the
per-round INTERMEDIATE seeding the fold actually consumes; the ~1.6-point
nondeterminism cost (§5b); settings that cannot be recovered from a public dump;
and strata the exact-diff instrument cannot resolve. No claim is made about which
dominates.

> If someone later finds a large lever in there, that would not be surprising.
> The claim is **"no lever is visible from here"**, not "none exists."

### 13.7 A parity check on bracket boundaries that needs no oracle

Worth keeping as a technique. An entry's bracket IS its win count (`:799`,
`wins >= $winbracket`), and bracket sizes force a known MINIMUM number of
cross-bracket rooms: walking win levels from the top, each level whose cumulative
count is odd must import exactly one entry from below. Cross-bracket rooms are
directly observable in the dump.

`observed > required` is **uninformative** — side lock's `aff == neg` rule
(`:1266-1267`), the school-domination test and bracket collapse all force extra
pullups. `observed < required` is a **proof** that the win counts are wrong,
because an odd bracket cannot be paired without a pullup. It fires on
**12/1871 = 0.64%** of even-field highlow rounds, and 9/1170 = 0.77% of
even + non-side-locked.

This bounds one direction only: it says how often win counts are DEMONSTRABLY
wrong, not how often they are right. A wrong win count that happens to preserve
every bracket parity is invisible to it.

### 13.8 Method notes earned in this layer

- **A control that cannot move is worth more than an aggregate.** Both the bye
  fix and the side_locked pricing were validated by strata that were
  bit-identical across arms (NOBYE 29333 both ways; even-unchanged and odd both
  +0). Design the arm that must not move, then check it did not.
- **Join two arms only after asserting the per-round denominator is identical in
  both.** A silently moved denominator is §12a-ii in join form and reads as a
  clean result.
- **Read a classifier's unanimity as a warning.** When every divergence in a
  stratum lands in one category, ask whether that stratum can produce the other
  category at all. Two instrument bugs this session were caught this way and one
  was not, and shipped.
- **`from module import *` skips underscore-prefixed names.** Measurement
  switches kept underscored in the engine were invisible to the harness, and
  four sweep arms exited silently with empty output rather than an error.
- **A scripted edit can no-op.** A string replacement whose target spanned an
  f-string boundary silently matched nothing, and the run came back with the new
  counters MISSING rather than wrong. Grep the file for a marker before trusting
  the output — one command (§12a-iv).
- **Never produce a data file through shell text utilities in this environment**
  — the RTK hook filters `head`/`sed`/`awk` and corrupts on write. Use python.

### 13.9 Per-event settings identification — measured, and NOT worth building

Recorded so it is not re-proposed. Settings were shown to be **identifiable** on
real captured fields — `pullup_method` recovered 60.5% of the time from a single
round against 36.7% on synthetic, 22.7% jointly — which reads as an obvious
workstream. It is not one. **Identifiable and valuable are different claims, and
this is the gap between them measured on the metric.**

1276 events, 4206 rounds, 116753 rooms, live-realistic field, five
`pullup_method` arms scored per round (`diag_settings.py`).

| | rooms | |
|---|---|---|
| always-`sop` (the shipped default) | 57358/116753 = 49.13% | |
| **ORACLE-FIT** — each event's best method chosen **using the answer**, scored on the same rounds | 58109/116753 = 49.77% | **+751 = +0.64 points** |

**+0.64 points is a CEILING, not an estimate.** It is what a fitter with the
answer in hand achieves, and it is inflated further by selection noise: with five
arms, picking the best of five "finds" a gain even when every event is truly
`sop`. No real fitter can reach it.

What a real fitter gets, choosing on half of each event's rounds and scoring on
the **other** half — both arms scored on the same held-out rounds, so the
denominators are identical:

| scored on the held-out half | rooms | |
|---|---|---|
| always-`sop` | 57278/116566 = 49.14% | |
| **per-event fitted** | **55425/116566 = 47.55%** | **−1853** |

**Fitting LOSES 1853 rooms.** It selects a non-`sop` method on 542/2512 = 21.6%
of half-events (`oppwin` 182, `middle` 152, `highseed` 123, `lowseed` 85) and
those picks do not survive contact with a held-out round. They are noise read as
signal — the same shape as the `nsda_district` detector and the unmatched
firing-strata split in §12a-ii, and the third time this project has priced a
selection artefact as a mechanism.

**Why the base is empty.** The corpus-wide result already implied this and should
have been weighted harder: `sop` beats every alternative by 5121+ rooms and
`pullup_minimize` costs −3239 globally. So the recovered setting is `sop` in
roughly 78% of cases, where recovering it changes nothing, and the remaining
recoveries are mostly wrong. A large at-stake multiplier — getting
`pullup_method` wrong costs 50-84% entry agreement — sitting on a base that is
almost entirely default is a small number, not a large one.

> **Leverage is not magnitude.** A high multiplier on a shrinking base is a small
> number, and three separate pieces of work on this project have made that error
> independently. The at-stake figure answers "how bad if wrong", never "how much
> is available".

**Two caveats, because a negative result is a claim about the instrument
(§12a-iii).**

1. **`pullup_method` only**, not the joint space. Judged sufficient because it is
   the strongest single dimension (60.5% against 33.6% for `pullup_minimize`),
   and because `pullup_minimize` and `pullup_repeat` already carry corpus-wide
   measurements. If the joint space has value it must come from an interaction,
   and that needs a reason to be expected before it is worth spending on.
2. **The cross-validation splits by round parity within an event, which is
   confounded with side lock** (even rounds locked, odd free), so transfer may be
   understated for reasons unrelated to settings. That weakens **−1853** as an
   estimate of a well-built fitter. **It does not weaken the conclusion**, because
   the binding constraint is the oracle-fit **+0.64** — which is computed with the
   answer in hand and has no parity structure in it at all.

**Conclusion: even a perfect per-event settings fitter is worth under
two-thirds of a point, and a real one measured negative. Do not fund it.**
