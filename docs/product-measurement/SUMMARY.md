# Prediction as a product: candidate sets and the confidence-set metric

This is **product measurement on top of the reverse-engineered engine**, not part of
the engine's faithfulness (which is documented in `../tabroom-pairing.md`). It answers:
if the extension shows a *set* of likely opponents rather than one, how good is it, and
how should the set be sized?

**Scope / caveats.** All numbers are the **perfect-field arm** for both instruments, so
the live-realistic engine top-1 is ~1.2 points lower; the hybrid-vs-pure and
raw-vs-calibrated *comparisons* are far larger than that and not sensitive to it.
Instrument checks reproduced known values (engine k=1 = 50.34% vs the recorded 50.31%;
pure-probabilistic k=1 = 21.53% vs recorded). Full tables: `topk_by_field_size.txt`,
`adaptive_confidence_set_metric.txt`.

## 1. Top-k: "show 1-2 candidates" does NOT reach 90%

At **k=2** the true opponent is in the set **53-73%** of the time depending on field size.
Smallest k to reach 90% coverage:

| field size | k for 90% |
|---|---|
| under 14 teams | k=5 |
| up to ~47 teams | k=8-12 |
| up to ~63 teams | k=20 |
| 64+ teams | not reached even at k=20 |

The 2nd candidate is cheap (k=1→k=2 buys 5-23 points); everything after flattens hard in
exactly the large fields where a long list is least usable. In a 128+ field, showing 20 of
~127 opponents still covers only 69%.

**Engine-first is mandatory.** The engine's single deterministic pick (50.34%) beats the
probabilistic layer's *top-5* (42.37%). Ship the engine's pairing as candidate 1,
probabilistic alternatives after. Pure-probabilistic ranking should not ship.

## 2. Whole-round "2-3 bracket sheets": not viable, for a structural reason

A pairing is a perfect matching, so **you cannot have exactly one wrong room** — the
smallest possible error is a swap, which is two rooms (31 rounds have 1 wrong room vs 266
with 2). And 38% of rounds have 12+ wrong rooms, while the uncertainty flag locates only
9.4% of the actual errors. No variant scheme over flagged rooms can work.

## 3. The confidence-set metric (Thomas's design)

Accumulate candidates by confidence until they sum to ≥90% mass; score = the confidence
placed on the true opponent if it is in that set, else 0. It is **honest** — it refuses to
reward the large-field coverage trap (128+ reaches 95% *coverage* only by taking 77 of ~127
candidates, and the metric correctly collapses to 3.7% there).

**Shipping configuration: hybrid + calibration, up to ~95 entries.** Hybrid triples the
metric and cuts set size ~30% vs pure at every band; calibration up to ~95 buys 5-8 points
of coverage at unchanged set size. Above 96 entries, calibration buys coverage only by
inflating the set — so calibrate at/below ~95, not above. Both are *selecting between
measured configurations*, not tuning.

| region | recommendation |
|---|---|
| ≤ ~30 teams | set display is a real feature: 3-9 candidates, ~80% coverage |
| ~30-95 teams | usable but set grows; hybrid+calibration keeps it as tight as possible |
| 64-95+ teams (esp. 96+) | gate/suppress — the set is tens of candidates; a set display does not work |

**A fixed k is the wrong design** — candidate count should scale with field size.

## 4. Calibration

Powermatched confidence is **S-shaped**: head ~1.58x overconfident, shoulder ~0.71x
under-confident. A single temperature cannot fix an S (this confirms goal1b's rejection of
temperature scaling, now on the full 15M-pair corpus). Preset is well-calibrated throughout
(worst bucket 1.15x). A held-out empirical reliability map helps preset (clear win) and,
above ~95 entries, hurts powermatched.

## 5. The metric is game-able — measured, not asserted

Sweeping the powermatched layer's concentration parameter `POS_W` (goal1b fitted 6.0 on
log loss):

| POS_W | metric (a) | coverage | set size | log loss |
|---|---|---|---|---|
| 3.0 | 5.78% | 92.06% | 45.7 | 3.4721 |
| **6.0 (fitted)** | 7.10% | 90.98% | 43.6 | **3.4275** |
| 12.0 | 8.94% | 89.38% | 40.2 | 3.4394 |

Metric (a) rises monotonically with concentration while log loss is minimised at the fitted
6.0 — so a naive maximiser of the metric alone walks past the calibration optimum into
overconfidence. **The honest tuning objective is the metric JOINTLY with log loss, with log
loss as the constraint, cross-validated** (fit held-out, score the rest).

Headroom: a 4x concentration sweep moves the metric ~50% relative — real but bounded, and
most of the available gain is already taken by the hybrid (3x) and calibration.

## 6. Tuning guardrail

The tunable object is **how mass is spread over candidates** (`POS_W`, `PULLUP_W`, the
reliability map) — never the deterministic fold. None of these changes the top-1 prediction;
the engine's pick enters the hybrid as candidate 1 regardless of any confidence parameter, so
the fold stays exactly as faithful to Tabroom as it is. A fold that scored better on this
metric while diverging from the real algorithm would be *worse*, and the metric cannot reward
that.

## Open, deferred

Two tuning jobs identified and not executed, pending a product decision:
1. **Preset calibration remap** — a clean, nearly-free win (the held-out map is already built).
2. **Powermatched shape-aware recalibration** — bounded work (S-shape needs more than a
   temperature), worth it only if the ≤30-team set display is a feature to ship polished
   rather than gate large fields regardless.
