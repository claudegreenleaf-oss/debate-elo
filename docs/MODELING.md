# Prediction modelling: the protocol, and what it says

This file is written in two halves. The first half is the **protocol** - the
rules a candidate model has to be measured under before any number it produces
counts. The second half is the **result table** and the verdict on each
candidate. The protocol was fixed and written down before any candidate was
fitted, which is the only way the table means anything.

Short version: **a ten-feature regularised logistic model beats a per-fold
re-tuned Elo on every one of four rolling-origin folds, by 0.014 to 0.019 nats
of log loss with every interval excluding zero, and it ships** as
`npdl_elo/predictor.py` with a JavaScript port in `site/predict.js`. The Elo
remains the rating and the ranking; the predictor is what a head-to-head, a
scouting sheet or a simulator forecasts with.

It is ten features rather than thirty-nine because a size rule fixed before the
folds were run said so: the smaller model reached 89.0% of the larger one's
gain, over the 80% threshold, so it wins on having fewer ways to overfit. Every
speaker-point feature in it is standardised causally; the leak found in the
first pass is fixed rather than tolerated, and it cost about a quarter of the
gain to fix.

---

## 1. The protocol

Implemented in `tools/model_protocol.py`. Every candidate in this document is
scored through it.

### Forward chaining

A model may only use rounds strictly earlier than the one it is forecasting.

- Online systems (Elo, Glicko-2, TrueSkill) get this for free by replaying
  matches in order and predicting each one before absorbing it.
- Batch systems (Bradley-Terry, Whole-History Rating) are refitted in
  chronological blocks: fit on everything before the block, forecast the block,
  absorb it, refit. No block is ever forecast by a model that has seen it.
- Feature-based stackers build their features causally (`npdl_elo/features.py`
  walks matches in order and never reads a match's own outcome) and freeze
  their fitted coefficients before the test era begins.

### Three eras, split by date

| era | dates | matches | tournaments | what may touch it |
|---|---|---|---|---|
| train | up to 2023-12-31 | 63,116 | 703 | anything |
| validation | 2024-01-01 to 2025-01-25 | 12,574 | 131 | hyperparameters, blend weights, model selection |
| test | 2025-01-26 onward | 16,194 | 177 | the final table, once |

The test boundary is the one the README already quotes, so the new numbers can
be read against the published ones.

**The baseline is re-tuned on the validation era.** The README records that the
shipped `data/elo_params.json` had `k_init` and the rating-linked K damping
swept on the test era before being frozen, so the shipped row is mildly
optimistic and scoring a candidate against it would hand the candidate a
handicap the baseline never carried. Both are therefore reported: `elo_shipped`
as served, and `elo_retuned` with parameters chosen by `evaluate.tune_elo` on
the validation era alone.

### The same match set for every model

The scored set is **every test-era match**, including debuts: 16,194 rounds. A
protocol that dropped inexperienced debaters would reward a model that is good
only where the rating already is, and the shipped predictor will be asked about
first-round novices too. `tools/model_protocol.align` intersects the rounds
every model scored and raises if they do not line up, so a candidate cannot win
by quietly declining the hard rounds.

Results are also cut by prior experience of the least-seen debater (0, 3, 10,
25 rounds) and reported, but that cut never decides anything.

### Metrics

**Log loss is primary**, in nats, on P(Government wins). Brier score, accuracy
on decisive rounds and expected calibration error over ten equal-width bins are
reported and never decide anything. Accuracy is the least informative of the
four because it throws away the probability, which is the product.

### Confidence intervals

Bootstrap on the *difference* in mean log loss against the baseline, resampling
**tournaments** rather than rounds. Rounds inside a tournament share a field, a
judge pool and a day, so their residuals are correlated and a round-level
bootstrap reports an interval several times too narrow. 2,000 resamples, fixed
seed 20260917.

### The integration gate

A candidate ships only if it beats the **re-tuned** baseline on the test era by
at least **0.004 nats** of log loss with the bootstrap interval excluding zero.
If nothing clears that, nothing ships.

### The ceiling this is measured against

The README's irreducible-noise estimate: 56.3% of three-judge panels split and
78% of five-judge panels, which fits a per-ballot entropy floor of about
**0.554 nats** against a coin flip's 0.693. Only about 0.14 nats are available
to any model at all, so an improvement of 0.01 nats is 7% of everything there
is to win, and a table of models separated by 0.02 nats is not a table of small
differences.

### Reproducing it

```bash
python tools/rolling_eval.py --samples 120 --folds 2022   # one fold per process
python tools/rolling_eval.py --merge .cache/rolling_20*.json --out .cache/rolling.json
python tools/fresh_rounds_eval.py                # the 2026-27 rounds
python tools/model_prep.py                       # warm the input cache
python tools/model_baseline.py --samples 400     # shipped and re-tuned Elo
python tools/model_features.py                   # causal feature matrix
python tools/model_stacker.py --mode live        # candidate (c), and minimal / shippable
python tools/model_ratings.py --which bt         # candidate (a)
python tools/model_ratings.py --which trueskill  # candidate (b)
python tools/model_ratings.py --which glicko     # for candidate (d)
python tools/model_ensemble.py --members predictor elo_retuned glicko ts bt --name pool_all
python tools/fit_predictor.py --final            # the shipped model
python tools/fit_conformal_pred.py --final       # its intervals
python tools/predict_conformance.py              # python against javascript
python tools/model_table.py --era test --baseline elo_retuned
```

Every fit is seeded (`tools.model_protocol.SEED` = 20260917) and every iteration
order is sorted, so a rerun reproduces the numbers exactly. The input cache is
keyed on the database's size and mtime, so a rebuilt database invalidates it
rather than quietly serving stale rounds.

### 1b. Rolling-origin validation, and the rules fixed before the numbers

One fixed test era is not enough evidence for a 39-feature model, for two
reasons. The era from 2025-01-26 has been the yardstick for this project for
weeks, so it is not untouched in the way a holdout is supposed to be. And
picking a winner out of a table of test-era scores is itself a selection on the
test set, mildly but really.

So the decision moves to **rolling-origin folds**, and the rules below were
written down and committed before any fold was run. `git log` on this file is
the evidence: the commit that introduces this section contains no results.

**The folds.** Each of the seasons 2022, 2023, 2024 and 2025 is held out in
turn (a season is the year it starts in, so 2025 means 2025-26). For a fold on
season S:

- **validation era** is season S-1, and is where the Elo re-tune, the
  regularisation strength, the gate weights and the conformal calibration are
  chosen;
- **fit era** is everything strictly before the fold's first match, and is where
  the standardisation means and scales, and the final coefficients, come from;
- **the fold itself** is scored once, and nothing about it reaches any of the
  above.

Everything is refitted per fold. The Elo re-tune is not carried over from
another fold, the standardisation is not carried over, the gate is not carried
over. A fold that reused any of them would be measuring a model that had
already seen its own future.

**The criterion, fixed in advance.** The predictor ships only if, against the
per-fold re-tuned Elo:

1. its log loss is lower on **all four** folds - the sign never flips; and
2. the tournament-clustered bootstrap interval on the difference **excludes
   zero on at least three** of the four.

This is enforced in code, not by hand: `npdl_elo.predictor.rolling_gate` decides
it and `tools/fit_predictor.py --final` refuses to write `data/predictor.json`
when it fails. A future refit cannot silently ship a model that stopped
generalising.

**The size rule, fixed in advance.** A smaller model has fewer ways to overfit
and is easier to explain, so it wins ties and near-ties. Two reductions are
measured on the same folds:

- **top-10**: the ten features with the largest absolute standardised
  coefficient, selected **per fold from that fold's own fit era** so the choice
  never sees the fold;
- **Elo plus strength of schedule**: the smallest thing that could plausibly
  work, three features.

The rule: **if the top-10 model reaches 80% or more of the 39-feature model's
mean gain over the re-tuned Elo across the four folds, and passes the same
criterion above, the ten-feature model ships instead.** Ten features chosen by a
per-fold rule are not a fixed list, so the shipped list is the top ten from the
final pre-test fit, and the folds report whether they agree on which ten.

**The genuinely fresh rounds.** The 2026-27 tournaments added to the cache on
2026-09-17 were not in the database when any parameter in this project was
chosen. They are scored separately, with the model fitted through 2026-08-01.
There are only a few hundred of them, so the interval is wide and is reported as
wide rather than quietly dropped.

### 1c. Leakage audit

Written out feature by feature, because "the walk is causal" is a claim and this
is the thing that makes it checkable.

**Where the cutoff comes from mechanically.** `npdl_elo.predictor.walk` hooks
`run_elo`'s `on_predict`, which fires *before* the engine applies a match's
result. Inside the hook the order is fixed and load-bearing:

1. `observe()` folds in the Elo rating each debater is carrying **into** the
   round (peak, volatility and the running school mean update from it);
2. the round's `Context` is built;
3. `assemble()` produces the feature vector;
4. only then is the result absorbed into rounds, wins, form, speaks, side
   record, strength of schedule, margin, last-seen date and seasons.

So every state-derived feature is cut off at **the end of that debater's
previous rated round**, and the only thing the current round contributes is the
pre-round rating, which is knowable before it starts.

| feature | built from | cutoff |
|---|---|---|
| `elo_diff`, `elo_mean`, `gap_gov`, `gap_opp` | the Elo rating carried into the round, from `run_elo`'s hook | previous round |
| `exp_gov`, `exp_opp`, `exp_diff` | `rounds`, incremented in step 4 | previous round |
| `form_gov`, `form_opp`, `form_diff` | `form_wins` / `form_n`, updated in step 4 | previous round |
| `speaks_gov`, `speaks_opp`, `speaks_diff` | `speak_sum` / `speak_n` over `predictor.load_causal_speaks`; **this round's own speaker points are read in step 4, after the vector exists** | previous round, standardisation included |
| `rust_gov`, `rust_opp` | `day - last_day`; `last_day` set in step 4 | previous round |
| `school_diff` | running mean of last-known pre-round ratings per school | previous round, plus this round's own pre-round ratings |
| `side_edge_gov`, `side_edge_opp` | `wins`, `gov_wins`, `rounds`, `gov_rounds`, all step 4 | previous round |
| `offpeak_gov`, `offpeak_opp` | `peak`, raised in step 1 from the pre-round rating | previous round + this round's pre-round rating |
| `vol_gov`, `vol_opp` | mean absolute move between consecutive pre-round ratings | previous round |
| `career_gov`, `career_opp` | `first_day`, set on first sight | first round ever (zero on a debut) |
| `seasons_gov`, `seasons_opp` | `seasons`, stepped in step 4 | previous round |
| `sos_gov`, `sos_opp`, `sos_diff` | `opp_rating_sum` / `rounds`, both step 4 | previous round |
| `mov_gov`, `mov_opp`, `mov_diff` | `margin_sum` / `rounds`, both step 4 | previous round |
| `same_school` | roster attribution | static |
| `is_elim`, `log_ballots`, `log_field`, `round_seq` | round and event metadata | when the pairing is published |
| `is_novice`, `is_jv` | the event's division | at registration |

**Standardisation.** `tools/fit_predictor.fit` computes the mean and the scale
from the matrix it is handed, and it is handed `X[fit_mask]` where `fit_mask` is
strictly before the era being scored. Hyperparameter selection uses statistics
from the train era alone. No scaling constant ever sees a round it is later
scored on.

**The mechanical check.** `tools/rolling_eval.leakage_check` rebuilds the whole
walk with the fold and everything after it deleted from the input, and compares
every feature of every earlier match against the full-history run. A single
forward-looking read anywhere in the walk moves at least one number. Results per
fold are in the table below.

**The speaker-point leak, found and fixed.** `ratings.load_speaks` standardises
a score inside its (event, judge) cell using every ballot that judge ever cast,
including ones after the round being scored. The *score* is from the right
round; its normalising constants were not. For the rating that is harmless,
because the shipped Elo gives speaker points no weight in its update at all, but
in a predictor feature it is a leak, and a bounded leak in a production feature
is still a leak.

`npdl_elo.predictor.load_causal_speaks` replaces it for the predictor only. It
is the same idea evaluated at the right moment: each ballot is standardised
against an **expanding window** of what was known about that judge strictly
before the round it was cast in, with the judge's mean and variance shrunk
toward the event's running statistics (kappa 8) and the event's toward the whole
pool's (kappa 20), which is the same fallback ladder `load_speaks` uses. A round
is scored whole and only then absorbed, so two debaters in the same room cannot
normalise each other either, and a round with no prior evidence at all yields no
entry rather than an invented average.

The rating engine still receives `ratings.load_speaks` unchanged, so no
displayed number moves; `predictor.walk` takes the causal table through a
separate `feature_speaks` argument, and a test asserts that changing one leaves
the other's ratings identical. `tests/test_predictor.py` also asserts the causal
table is prefix-stable: truncating the season changes no earlier z.

It cost about a quarter of the measured gain, which is section 2b.

**Two things that remain not strictly causal, stated plainly.**

- **School labels come from the finished identity resolution**, which ran over
  the whole database. A debater's school is an attribute rather than a result,
  so it cannot encode who won, but it is not a quantity that was knowable in
  2019 either.
- **`field_size` is entries in the event and `n_ballots` is ballots actually
  cast.** Both are effectively known when a pairing goes up; a mid-tournament
  drop or a judge no-show makes them a few percent retrospective. Neither
  carries the result.

---

## 2. Results

### 2a. Rolling-origin folds - the evidence the decision rests on

Everything refitted per fold on data strictly before the fold. `delta` is the
model's mean log loss minus the per-fold re-tuned Elo's, so negative is the
model winning; the interval is the tournament-clustered bootstrap.

All speaker-point features here are the **causal** ones described in section 1c;
the leaky version is not used anywhere in this document's final numbers.

| fold | rounds | tournaments | Elo shipped | Elo re-tuned | predictor (39) | delta, CI | top-10 | delta, CI |
|---|---|---|---|---|---|---|---|---|
| 2022-23 | 9,445 | 124 | 0.64003 | 0.63955 | 0.62347 | -0.01608 [-0.01980, -0.01284] | 0.62482 | -0.01473 [-0.01821, -0.01143] |
| 2023-24 | 9,925 | 97 | 0.63240 | 0.62816 | 0.61224 | -0.01592 [-0.01997, -0.01202] | 0.61429 | -0.01387 [-0.01750, -0.01038] |
| 2024-25 | 12,138 | 131 | 0.63784 | 0.63419 | 0.61409 | -0.02010 [-0.02443, -0.01589] | 0.61503 | -0.01916 [-0.02323, -0.01518] |
| 2025-26 | 11,142 | 119 | 0.63593 | 0.63046 | 0.61297 | -0.01749 [-0.02222, -0.01259] | 0.61629 | -0.01417 [-0.01829, -0.01017] |

**The criterion is met.** The rule asked for the sign never to flip and for at
least three of four intervals to exclude zero. The sign never flips and **all
four** intervals exclude zero, for the thirty-nine-feature model and for the
ten-feature one alike. The gain is also stable across folds - 0.0159 to 0.0201
for the full model - which is not what a model that had memorised one era would
look like.

`npdl_elo.predictor.rolling_gate` is what decides this, and
`tools/fit_predictor.py --final` refuses to write `data/predictor.json` without
it. The refusal was tested by doctoring one fold's delta positive: the script
declines and leaves the existing file untouched. The report that let the current
file through ships beside it as `data/predictor_rolling.json`, so the claim can
be re-checked by anything that loads the model, and `tests/test_predictor.py`
does exactly that.

### 2b. The size rule, and the leakage bound, on the same folds

Mean gain over the per-fold re-tuned Elo, averaged across the four folds:

| model | features | mean gain | share of the full model's | passes the criterion |
|---|---|---|---|---|
| predictor | 39 | 0.01740 | 100% | yes, 4/4 |
| **top-10 (ships)** | **10** | **0.01548** | **89.0%** | **yes, 4/4** |
| predictor without speaker points at all | 36 | 0.01453 | 83.5% | yes, 4/4 |
| Elo plus strength of schedule | 3 | 0.00250 | 14.4% | yes, but only 3/4 |

**The size rule fires: 89.0% is over the 80% threshold, so the ten-feature model
ships.** That was written down before the folds ran and it is what happens,
including the part where it costs 0.0019 nats to obey it.

The ten features chosen from the final fit era are `elo_diff`, `exp_diff`,
`speaks_diff`, `school_diff`, `career_gov`, `seasons_gov`, `seasons_opp`,
`sos_diff`, `is_elim` and `log_ballots`. Six of the ten are selected by every
fold independently; the rotation is among `career_gov` / `career_opp` /
`sos_opp` / `exp_diff`, which are the features whose coefficients sit closest
together. A selection that swung wildly from fold to fold would mean the
coefficient ranking was noise; this one does not.

**What the causal rebuild cost, and what it was worth.** Making the speaker-point
z-scores causal took the full model's mean gain from 0.02289 to 0.01740, so
roughly 0.0055 nats of the original figure - about a quarter of it - was the
leak. That is the honest size of the problem this found, and it is now gone from
everything reported here.

**Causal speaker points still earn their place.** Keeping them beats deleting
them outright, 0.01548 against 0.01453 mean gain for the shipped shape, so
option (b) - drop the three features - was measured and rejected in favour of
option (a). The margin is small, which is the fair reading: most of what
speaker points were worth in the original model was the leak, and what survives
is a real but modest signal.

### 2c. Leakage check, per fold

`tools/rolling_eval.leakage_check` rebuilds the walk with the fold and
everything after it removed from the input, then compares every feature of every
earlier match against the full-history run. The truncated run rebuilds its own
causal speaker-point table from the truncated match list, so the check covers
the standardisation as well as the walk.

| fold | rows compared | worst feature difference | worst Elo difference |
|---|---|---|---|
| 2022-23 | 48,865 | 0.0 | 0.0 |
| 2023-24 | 58,310 | 0.0 | 0.0 |
| 2024-25 | 68,235 | 0.0 | 0.0 |
| 2025-26 | 80,373 | 0.0 | 0.0 |

Bit-identical in every case. Nothing in the walk reads forward.

### 2d. The genuinely fresh rounds

369 rated rounds from the two 2026-27 tournaments added to the cache on
2026-09-17, none of which existed while any parameter here was being chosen.
Model fitted through 2026-08-01, validated on 2025-08-01 to 2026-08-01.

| model | log loss | Brier | accuracy |
|---|---|---|---|
| Elo, as shipped | 0.63398 | 0.21253 | 62.87% |
| Elo, re-tuned on 2025-26 | 0.64796 | 0.21769 | 64.23% |
| **predictor (ten-feature, causal speaks)** | **0.63295** | 0.21288 | 64.50% |

The predictor is ahead of both, and ahead on each tournament separately (0.658
against 0.667 on one, 0.616 against 0.635 on the other). **The interval does not
settle it.** There are two tournaments, so the clustered bootstrap has two
clusters to resample and its interval is not usable; the round-level interval,
which assumes rounds inside a tournament are independent and is therefore
optimistic, is [-0.0317, +0.0019] against the re-tuned Elo and includes zero.
Against the shipped Elo the gap is only -0.0010 with an interval of [-0.0080,
+0.0090], well inside noise.

So: **directionally consistent with the folds, and statistically inconclusive on
its own.** 369 rounds is not enough to resolve a 0.015 effect, and reporting it
as confirmation would be reading an error bar as a result. Against the shipped
Elo specifically these rounds say essentially nothing either way. It is worth
rerunning once a full 2026-27 season is in.

One thing it does show clearly: the Elo re-tuned on 2025-26 is **worse** on
these rounds than the shipped Elo (0.64796 against 0.63398). A one-season
validation window is a thin basis for choosing fifteen hyperparameters, which is
an argument for the rolling folds and against the single-era re-tune, and a
reason the re-tuned Elo is measured but not shipped.

### 2e. The fixed test era

Everything below is the original single-era protocol. It is kept because the
candidate comparison was run on it and the numbers are real, but the folds above
are what the ship decision rests on.

Two caveats on reading it. The `stack_*` rows were built from
`npdl_elo/features.py`, whose speaker-point columns still use the leaky
whole-database standardisation, so they are flattered by roughly the same
quarter-of-the-gain the predictor lost when it was fixed. And they are separated
from each other by a thousandth of a nat, which is inside what one era can
resolve. The rating-system rows (Elo, TrueSkill, Bradley-Terry, Glicko) use no
speaker-point features at all and are unaffected.

Database: `data/npdl.sqlite` as of 2026-09-17, 91,884 rated matches,
2013-04-13 to 2026-09-05. All 16,194 test-era matches, no experience cut. Log
loss in nats on P(Government wins). The CI is on the difference against
`elo_retuned`, clustered on the 177 test-era tournaments, 2,000 resamples.

| model | val | test | CI on the difference | Brier | acc | ECE | fit |
|---|---|---|---|---|---|---|---|
| **predictor, ten-feature, causal speaks (ships)** | 0.61897 | **0.61740** | **-0.01182 [-0.01529, -0.00807]** | 0.19838 | 66.37% | 0.0107 | 0.1 s |
| predictor, all 39, causal speaks | 0.61609 | 0.61780 | -0.01143 [-0.01498, -0.00750] | 0.19856 | 66.37% | 0.0094 | 0.4 s |
| predictor, all 39, leaky speaks (not shipped) | 0.61126 | 0.60905 | -0.02017 [-0.02434, -0.01569] | 0.19485 | 66.98% | 0.0077 | 0.4 s |
| pool of everything | 0.61020 | 0.60879 | -0.02044 [-0.02478, -0.01566] | 0.19475 | 67.00% | 0.0096 | +5 models |
| stacker, boosted + Elo gate, live features | 0.61976 | 0.61457 | -0.01465 [-0.01826, -0.01103] | 0.19734 | 66.19% | 0.0081 | 9 s |
| stacker, logistic + Elo gate, live features | 0.62167 | 0.61557 | -0.01365 [-0.01674, -0.01065] | 0.19768 | 66.35% | 0.0153 | 0.2 s |
| stacker, logistic + Elo gate, shippable features | 0.62234 | 0.61655 | -0.01267 [-0.01590, -0.00968] | 0.19812 | 66.18% | 0.0147 | 0.2 s |
| stacker, boosted alone, live features | 0.62201 | 0.61911 | -0.01011 [-0.01529, -0.00426] | 0.19929 | 65.89% | 0.0124 | 9 s |
| stacker, logistic alone, live features | 0.62276 | 0.61761 | -0.01161 [-0.01517, -0.00821] | 0.19853 | 66.06% | 0.0062 | 0.2 s |
| pool of the rating systems only | 0.63292 | 0.62807 | -0.00115 [-0.00206, -0.00024] | 0.20320 | 65.06% | 0.0130 | 4 models |
| **Elo, re-tuned on validation (the baseline)** | 0.63422 | **0.62922** | 0 | 0.20361 | 64.63% | 0.0125 | 20 min |
| Elo, as shipped in `data/elo_params.json` | 0.63844 | 0.63378 | +0.00456 [+0.00183, +0.00725] | 0.20580 | 64.23% | 0.0186 | 3 s |
| TrueSkill, tuned | 0.64495 | 0.63745 | +0.00823 [+0.00497, +0.01138] | 0.20753 | 63.46% | 0.0131 | 1 s |
| Bradley-Terry, batch, time-decayed | 0.64961 | 0.64331 | +0.01408 [+0.01031, +0.01795] | 0.21023 | 62.34% | 0.0118 | 4 s/block |
| Glicko-2, tuned | 0.67071 | 0.65996 | +0.03074 [+0.02555, +0.03596] | 0.21718 | 61.06% | 0.0352 | 6 s |

Negative is better. `fit` is wall clock for the final fit, not the sweep.

### Broken out by experience

Thirty-nine features on leaky speaks, so the levels are optimistic; the shape is
what matters and it survives the fix.

| prior rounds of the least-seen debater | n | log loss | accuracy | ECE |
|---|---|---|---|---|
| all | 16,194 | 0.60905 | 66.98% | 0.0077 |
| 3 or more | 12,138 | 0.61368 | 66.53% | 0.0076 |
| 10 or more | 7,648 | 0.62368 | 65.60% | 0.0137 |
| 25 or more | 4,044 | 0.63092 | 65.21% | 0.0161 |

The model is *better* on debuts than on veterans, which is the opposite of the
Elo's shape and is the whole reason it helps: a debut has no rating to speak of
but does have a school, a division, a partner and a field.

### Reliability diagram for the shipped model

Test era, ten equal-width bins, expected calibration error 0.0102. (The rows
below are the thirty-nine-feature model's, at ECE 0.0077; the ten-feature
model's are within 0.01 of them in every bin.)

| bin | n | predicted | observed | gap |
|---|---|---|---|---|
| 0.0-0.1 | 190 | 0.0735 | 0.0544 | -0.0191 |
| 0.1-0.2 | 1,036 | 0.1577 | 0.1481 | -0.0095 |
| 0.2-0.3 | 1,869 | 0.2540 | 0.2375 | -0.0165 |
| 0.3-0.4 | 2,492 | 0.3512 | 0.3565 | +0.0053 |
| 0.4-0.5 | 3,044 | 0.4503 | 0.4405 | -0.0098 |
| 0.5-0.6 | 2,959 | 0.5483 | 0.5530 | +0.0047 |
| 0.6-0.7 | 2,210 | 0.6472 | 0.6447 | -0.0025 |
| 0.7-0.8 | 1,516 | 0.7462 | 0.7536 | +0.0074 |
| 0.8-0.9 | 729 | 0.8409 | 0.8381 | -0.0028 |
| 0.9-1.0 | 149 | 0.9228 | 0.8859 | -0.0369 |

Mildly overconfident at both ends and flat in the middle, where 92% of the mass
is. The 0.9-1.0 bin is 149 rounds, so its -0.037 is one bad weekend wide.

### Two findings worth keeping even if the model is replaced

**The shipped Elo parameters are not the best Elo parameters, on any era.** A
400-configuration random search on the validation era alone found a
configuration that is better on validation (0.63422 against 0.63844) *and* on
the untouched test era (0.62922 against 0.63378). The README's caveat that the
shipped figure is mildly optimistic because `k_init` and the rating-linked K
damping were swept on the test era turns out to understate the problem: the
shipped settings are not optimal on the era they were swept on either. The
re-tuned parameters are in `.cache/elo_retuned_params.json` and are **not**
shipped, because changing the rating changes every number on the site and that
is a separate decision from adding a predictor. It is written down here so the
decision can be made on the numbers.

**Strength of schedule is the one thing the rating genuinely discards.** Adding
the mean rating of the field a debater has already faced, and the mean ballot
margin they have been winning by, moved the predictor from 0.61192 to 0.60905
on the test era. `sos_diff` is the third largest coefficient in the fitted
model, behind only the rating gap and recent speaker points.

---

## 3. Verdicts, candidate by candidate

### (a) Bradley-Terry, batch, time-decayed, regularised: **loses**

Test 0.64331, worse than the re-tuned Elo by 0.0141 with the interval well clear
of zero. Fitted by L-BFGS on the exact penalised likelihood, refitted every 28
days on all earlier matches with an exponential weight on age, warm-started from
the previous block. Swept over the L2 strength and the half-life; the winner
(lam 0.4, half-life 700 days) sits inside the grid rather than on its edge.

Elo is the online approximation of this model, so the interesting result is that
the approximation is *better* than the thing it approximates. The reason is not
mysterious: the Elo carries mechanisms the plain batch fit has no way to express
- a K schedule that decays with experience, a hierarchical school prior for
debutants, partner attribution, mismatch damping and a season carry. A batch
Bradley-Terry with a single global shrinkage has none of that, and time decay is
a blunt substitute for all five.

One trap is recorded because it looked like a verdict. The first version divided
the likelihood by the total sample weight and kept the penalty undivided, so the
prior outweighed ten thousand rounds of evidence, every strength collapsed to
zero, and the model "scored" 0.6930 - which is exactly log 2 and means it had
learned nothing at all. A result that lands on a round number that also happens
to be the no-information answer is a bug, not a finding.

### (b) TrueSkill-style Gaussian with team composition: **loses**

Test 0.63745, worse than the re-tuned Elo by 0.0082. Implemented as the exact
two-team closed-form update rather than a factor graph, which is all a 2v2 with
no partial credit needs, with a partnership weight on the stronger partner
mirroring the Elo's `partner_alpha`.

Worth noting against the README's existing row: tuning it properly takes it from
**0.7531 to 0.6375**, so the published claim that TrueSkill is "wildly
overconfident" is about its defaults, not about the model. Its defaults are
built for matchmaking across a far wider skill spread than debate has. Fitted on
validation it chose beta 9.0 (a wide per-round noise, which is the model
agreeing that debate is mostly noise), tau 0.8, alpha 0.65 on the stronger
partner. It still loses, and for the same reason Bradley-Terry does: no
experience-dependent learning rate, no school prior, no season carry.

### (c) A stacker over engine features: **wins, and is the basis of what ships**

Read this section against the rolling folds above rather than on its own: these
are single-era numbers and the variants are separated by a thousandth of a nat,
which is inside what one era can resolve.

Every variant beats the baseline. The interesting comparisons are between the
variants, and all three cut the same way:

- **A forest buys almost nothing over a line.** Boosted 0.61457 against logistic
  0.61557 with the same gate and the same features: 0.001 nats. That does not
  pay for exporting a forest to a browser, so the shipped model is linear and
  `site/predict.js` is the model rather than an approximation of it.
- **In-tournament records buy almost nothing.** Dropping win-loss records so far
  at this tournament costs 0.0001 (0.61457 to 0.61562). The predictor therefore
  does not need them, which means it works before a tournament starts, which is
  what scouting actually needs.
- **The matrix features buy almost nothing.** Head-to-head record, common
  opponents, school against school, the partnership's own rating and per-judge
  history are together worth 0.001 (0.61457 to 0.61554). They would need an
  O(n^2) lookup shipped to the browser. They are left out.

### (d) Glicko and WHR ensembles: **not enough**

A logistic pool of the re-tuned Elo, Glicko-2, TrueSkill and Bradley-Terry
scores 0.62807, which is 0.00115 better than the Elo alone: real, since the
interval excludes zero, and a twentieth of the gate. Four rating systems to
maintain for a thousandth of a nat is not a trade worth making.

Adding the predictor to that pool gives 0.60879 against the predictor's own
0.60905 - 0.00026, four models for a quarter of a thousandth. The rating systems
have essentially nothing the predictor has not already absorbed, which is what
you would expect once the Elo rating is a feature of it.

**WHR is measured at one configuration only, and it is not competitive.**
`npdl_elo/whr.py` and `evaluate.evaluate_whr` were run under this protocol, but
a twelve-configuration sweep does not fit the budget: WHR refits from scratch at
every weekly block and one configuration takes about fifty minutes. The first
one finished - `w2` 0.0001, `virtual_games` 1.0 - and scored **0.65882 on the
validation era**, against the re-tuned Elo's 0.63422 and Bradley-Terry's
0.64961. That is one point of an unfinished sweep, so it is a lower bound on
what a tuned WHR would do rather than a measurement of WHR, and it is reported
as such. It is also consistent with the README's earlier 0.6417 on an older
snapshot and with the README's own argument that forward chaining is the wrong
test for a retrospective estimator. Rerun with
`python tools/model_ratings.py --which whr` if the budget ever allows it.

### (e) From the team-sport rating literature: **partly wins, and is folded in**

- **Margin of victory from ballot counts** is in the shipped model as `mov_*`:
  the average ballot margin a debater has been winning by. Its coefficients are
  small (`mov_diff` +0.022 standardised) but not zero. The Elo's own
  `margin_weight` was in the 400-configuration re-tune's search space and the
  winner did not select it, so margin helps as a *feature* and not as a change
  to the update rule.
- **Strength of schedule** is in as `sos_*` and is the largest single addition
  measured here (0.61192 to 0.60905). The full PageRank-style eigenvector on the
  win graph was **not** run: it cannot be expressed as one number per debater,
  which is the constraint that keeps the model shippable to a browser, and the
  Elo already propagates transitive strength through its own updates. What was
  tested is the first-order version, the mean rating of the field faced, and it
  is worth having.

---

## 4. What ships

`npdl_elo/predictor.py`. Fitted parameters in `data/predictor.json`, exported to
`bundle.params.predictor`, ported to `site/predict.js`.

### The formula, in full

    x        = assemble(gov, opp, context)        39 features, order fixed
    x        = x[columns]                         the model's own ten of them
    z        = intercept + sum_i coef[i] * (x[i] - mean[i]) / scale[i]
    p_model  = 1 / (1 + exp(-z))
    S_side   = alpha * max(rating) + (1 - alpha) * min(rating)
    p_elo    = 1 / (1 + 10 ^ ((S_opp - S_gov - side_adv) / 400))
    w        = gate[bucket of the least-experienced debater's prior rounds]
    P(Gov)   = w * p_model + (1 - w) * p_elo

`alpha` is `partner_alpha`, 0.8, the same partnership weighting the rating uses.
The gate edges are 3, 10, 25 and 50 prior rounds. Every feature is a property of
a debater, a school or the round, so a browser rebuilds a matchup from two
eighteen-number rows (`npdl_elo.predictor.SNAPSHOT_FIELDS`).

### Conformance

`tools/predict_conformance.py` draws 1,000 real matchups from the walk, runs
Python and node on identical inputs and compares the probability and all 39
assembled features. Worst absolute difference: **4.7e-15**, on `elo_diff`. The
check fails the run above 1e-9. Both sides assemble the full vector and select
the model's ten columns from it, so a caller never has to know which ten
survived.

### Intervals

`npdl_elo/conformal.py` gained two objects, calibrated on the validation era and
measured once on the test era.

- **Prediction set** (split conformal, Mondrian on prior experience, alpha 0.1):
  coverage **0.8955** against a target of 0.90 on 15,782 decisive test rounds,
  mean set size 1.553. Per bucket: 0.8891 / 0.8991 / 0.8872 / 0.9055. So in
  about half of rounds the model can name one side at 90% confidence and in the
  other half it correctly declines to.
- **Probability band** (cluster bootstrap on tournaments, per experience bucket
  and probability decile, alpha 0.1): **31 of 32** held-out cells land inside
  their band, fallback half-width 0.060. This is a calibration band, not a
  conformal set, and is labelled that way rather than borrowed the guarantee.

### How far from the ceiling

The README's entropy floor is about 0.554 nats, so roughly 0.139 nats separate a
coin flip (0.693) from a perfect model. The shipped Elo captures 0.059 of that,
which is 43% of it; the re-tuned Elo 0.064, which is 46%; the shipped ten-feature
predictor 0.076, which is **55% of everything there is to win**.

### Where the remaining error is

The model is worst on veterans (0.631 at 25+ prior rounds against 0.609 overall),
which is the part of the field the entropy floor binds hardest: two experienced
debaters who have both been rated for years are genuinely close to a coin flip
plus a judge. There is no feature left in this family that fixes that, which is
the honest reason not to keep adding features.
