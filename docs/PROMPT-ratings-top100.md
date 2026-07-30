# Prompt — make the ratings make sense for the top ~100

Paste everything below the rule into a fresh Claude Code session at the repo root
(`~/Code/THOMAS/Debate Elo`).

This is **engine work**, not page work. A separate prompt
(`design-system/PROMPT-liquid-glass.md`) is rewriting the page's view layer in
React. Do not restyle anything. Emit new numbers and new columns in the bundle;
let the page work pick them up.

---

Read `README.md` (especially *Is it actually accurate?*), `npdl_elo/ratings.py`'s
module docstring and `Params`, and `docs/product-measurement/SUMMARY.md` before
writing code. Do not touch the Tabroom pairing engine's faithfulness — that is a
separate instrument documented in `docs/tabroom-pairing.md` and it is not in
scope.

## The problem, stated honestly

The ratings are fine in aggregate and suspect at the top. The complaint is about
roughly the top 100 debaters, and every design decision below follows from that.

**Do not expect to win on log loss.** Split panels put the per-ballot entropy
floor at ~0.554 nats against a coin's 0.693, and the shipped hybrid is at
0.6219 — so about 0.14 nats exist in total and half of it is already taken.
Anything that claims a large log-loss improvement is a bug or a leak. Improvement
here means **better identification and better-ordered elites**, not better
prediction.

### Why the existing attribution work looks like a dead end and isn't

Three mechanisms already exist in `Params` and all three ship disabled:

| knob | does | shipped |
|---|---|---|
| `partner_alpha` | weights the stronger partner above the mean | `0.5` — flat mean, off |
| `mismatch_damp` | damps the update for someone carrying a weak partner | `0.0` — off |
| `partner_split` | zero-sum movement between partners from their own speaks | `0.0` — off |

They were built, measured across `tools/cs_partner.py`, `cs_bandfit.py` and
`cs_tune.py`, and switched off because none moved **global** log loss. That is the
expected result, not a refutation: 12,388 debaters' rounds drown out the ~100
where partner-carrying actually distorts a rating. `speak_split()`'s own docstring
states the bug precisely —

> *"A debater who got ahead early and then partnered with someone weaker can stay
> ahead of them indefinitely on no further evidence."*

— and that is the complaint. **Re-test all three under the new arbiter below.**

## 1. The arbiter: an elite-weighted loss, with calibration as a constraint

Replace global log loss as the *tuning target* with

```
L = Σᵢ wᵢ · logloss(roundᵢ)      wᵢ rising steeply in the eliteness of participants
```

Every round still contributes, so no calibration information is discarded, and
there is no cliff at a rank boundary. Weight the top ~100 far above the rest;
pick the shape (and justify it) but make it steep.

**Global log loss becomes a hard constraint, not the objective.** This is the
lesson already recorded in `SUMMARY.md` §5: a naive maximiser of a set-metric
walks straight past the calibration optimum into overconfidence. Same trap here.

### Where the weights come from — this matters more than the shape

Compute eliteness **once**, from the currently shipped rating, using
**train-era rounds only**. Freeze it to `data/elite_weights.json`. Score every
variant against that identical frozen weighting.

If the weights come from the rating under test, each variant is judged on a
different set of rounds and no two results are comparable. Do not recompute them
per variant.

Cross-check the frozen elite set against the NPDL's own published rankings
(`npdl_elo/rankings.py`, `MATRIX_FIRST_TOURNEY_COL = 7`, columns: rank, school,
partner 1, partner 2, points, unique points, region). If they disagree sharply,
that is a finding worth reporting before you tune anything. Note the official list
ranks *partnerships* and rewards attendance, so it validates — it is never the
target.

`evaluate.py`'s `metrics()` already takes `min_games` and `division`. There is no
ranking-quality metric in the codebase at all; you are adding the first one.

## 2. Three models, three jobs

The README already argues two. There are three:

| job | model | scored by |
|---|---|---|
| **PREDICT** | experience-gated hybrid | forward-chaining log loss |
| **RATE** | online Elo | current form; what the page shows live |
| **RANK** | **new** — batch, time-dynamic (WHR / Bradley-Terry) | the leaderboards |

`whr.py` and `evaluate_whr()` exist, and WHR scored 0.6417 against Elo's 0.6304.
**That was the wrong test.** Forward-chaining log loss measures prediction; WHR is
a retrospective estimator. It lost a race it was not running.

Batch is right for RANK for three reasons: it propagates information *backward*,
so beating someone who later proved elite correctly raises your rating for that
round — something online Elo structurally cannot do; it yields a real posterior,
which replaces the approximated `#2–22` rank bands with actual intervals; and it
has no recency decay distorting an all-time list.

## 3. Speaker points become a first-class signal everywhere

Speaks enter **all three** models: `z_adj` as a feature in PREDICT, and
`speak_split` enabled (`β > 0`) in RATE and RANK. Speaks are the only
per-individual signal in a 2v2 sport — a team result gives one bit for two
people, so without them attribution rests entirely on partner rotation, which is
scarcest exactly at the top where elite pairs stay together for whole seasons.

The signal is already clean: `speaks.py` fits
`points_z = judge_effect + debater_effect + noise` by alternating least squares
with judge effects mean-centred, so the adjustment does not shift the population.

Two obligations come with this decision:

- **A published claim becomes false.** `README.md` says speaks are *"Collected,
  cleaned and reported as their own dataset — never fed into the ratings"*, and the
  methodology tab says the same. Rewrite both to state exactly where speaks now
  enter and why. Do not quietly delete the sentence.
- **Leakage guard, with a test.** A round's speaker points are awarded *in* that
  round. Using them to forecast that round is leakage and will show up as a
  suspiciously good log loss. Only *prior* speaks may reach a forecast. Write a
  test that fails if a round's own speaks can influence its prediction, and report
  it passing.

## 4. What the headline list ranks: peak posterior skill

The all-time list ranks `maxₜ E[skill(t)]` — the highest skill the batch model
believes the debater ever reached.

This is where batch pays off immediately: **online Elo systematically understates
peaks** because it is always lagging, climbing toward a level the debater has
already reached. A retrospective model recovers the actual summit. That is a
concrete "makes more sense" win available with no new data.

Keep the per-season lists too; the NPDL's own per-season rankings give you
something to validate them against.

## 5. Cross-era and cross-region linkage: chained equating

This is a **test-equating / vertical-scaling** problem, the same one behind chess
Elo inflation arguments. Measured on this dataset:

```
2017 vs 2025, debaters with >=10 rounds shared:      1
consecutive-season overlap:      437-1151 shared, jaccard 0.40-0.51
chain length 2017 -> 2025:       8 hops
```

So there is **no direct comparison** between the earliest and latest eras, but
every individual hop is densely linked. Skill is therefore estimable *through the
chain*, while drift compounds over eight hops with nothing anchoring the far end.

Estimate a per-hop drift term `δₛ` from the common debaters at each hop, and let
league strength genuinely change rather than asserting it constant — the active
field grew from 527 to 1,529, so a fixed-population anchor would be assuming
away something real. **Propagate the compounding drift uncertainty into each
rating's displayed band**, so a 2017 peak visibly carries a wider interval than a
2024 one.

Apply the same machinery across **regions**, using cross-over rounds as the common
links. I measured era linkage and not regional linkage — measure the regional
cross-over density first and report it, because the README already flags this as a
live caveat (*"regional circuits that rarely cross over will be calibrated against
each other"*) and it is a prime suspect for top-100 nonsense.

## 6. Rank by a lower confidence bound

Order the headline list by the **5th percentile of the peak-skill posterior**, not
its mean. A thin record has a wide posterior and a low bound, so it cannot reach
the top — no arbitrary round threshold, and backlog item **D5** ("nobody should be
unranked") survives intact because everyone still gets a rank.

**One critical interaction.** The bound uses only the debater's *own* skill
uncertainty. **Do not** include the era-drift σ from §5 in it — if you do, every
pre-2020 debater sinks for the crime of being old and the list becomes silently
recency-biased. Drift uncertainty is *displayed* as a band; it does not enter the
ranking statistic. Getting this backwards will look like a subtle bug and produce
a confidently wrong list.

Related, already measured: backlog Q1 found a Platt slope of 1.109, so only ~11%
wider rating spread is justified — do not widen the scale to make the top look
more separated.

## 7. The acceptance gate

Five changes at once to a system with 0.14 nats of headroom. Land them as an
**ablation ladder**, each measured alone, in this order, against the frozen elite
weights so every delta is attributable:

```
0  baseline, re-scored under the elite-weighted loss
1  + batch RANK model (WHR / Bradley-Terry)
2  + speaks everywhere (partner_alpha, mismatch_damp, partner_split re-tested)
3  + chained equating and drift bands
4  + LCB ranking
```

Report the delta at every rung. If a rung does not earn its place, say so and
drop it — I would rather ship three changes that work than five that might.

**Hard constraints, all four:**

- Global forward-chaining log loss must not regress past a stated ε of 0.6219.
  State ε before you start and justify it.
- Calibration worst bucket stays at or under ~1.20×.
- Zero speaks leakage, proven by the test from §3.
- No change to the pairing engine's deterministic fold.

**The final gate is human.** Produce a side-by-side diff of the current top 100
against the new one — name, old rank, new rank, movement, and the reason the model
gives for each large move. I will read it. "Makes more sense" is a human
judgement and no metric substitutes for it, so build that diff early and show it
to me at every rung, not once at the end.

## Deliverables

1. The ablation table: five rungs, elite-weighted loss and all four constraints at
   each.
2. The regional cross-over density measurement, reported before you model it.
3. The frozen elite set vs the official NPDL rankings comparison.
4. The top-100 before/after diff, with explanations for the largest moves.
5. `README.md` and the methodology tab rewritten where speaks are concerned, plus
   a note on the three-model split.
6. New bundle fields for the page — peak posterior, LCB, posterior band, drift
   band — with `tools/page/PAGE-API.md` updated. Do not restyle the page.

Existing experiment scripts in `tools/` (`cs_*.py`, `bakeoff.py`, `whr_search.py`,
`melo.py`, `tiers.py`, `transitivity.py`) are prior art on most of this — read
before rebuilding, and say what you reused.
