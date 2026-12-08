# Orientation for whoever picks this up next

Read this before changing anything. It is short on architecture — the modules say what
they do — and long on the two things that are expensive to rediscover: **what was built,
measured, and deliberately not shipped**, and **which innocuous-looking constants are
load-bearing**.

The single most useful habit here: this project keeps its evidence. Nearly every number
below is reproducible from `reports/`. If you are about to change something that has a
measurement attached, re-run the measurement rather than reasoning about it.

---

## 1. What ships

Three separate models, deliberately, because they answer different questions.

| job | model | where | measured |
|---|---|---|---|
| **rate and rank** | the tuned Elo in `data/elo_params.json` | every rating, leaderboard, profile, title | 0.6335 log loss, 64.2% acc, Brier 0.2058, ECE 0.018 (test era from 2025-01-26; see caveat) |
| **predict** | experience-gated hybrid over gradient boosting | head-to-head calculator **only** | 0.6188, 66.13%, calibration 1.14× |
| **ask** | schema-derived slot parser | `python -m npdl_elo ask` | 95.9% held-out slot accuracy |

**The displayed rating is the tuned Elo, not the "simplified five-parameter" one an
earlier version of this file described.** That simple model is measured and kept in
`data/elo_params_simple.json`; what ships is `data/elo_params.json`, and its
leaderboards are the ones that were inspected. Its terms, all fitted for parli by
`tune`: K 110 decaying to 16 over a 90-round time constant; rating-linked K damping
above 1550 with a 250-point scale (the one term that shapes the top of the list,
commit 655a41d4); season carry 0.85; hierarchical school prior weighted as 20 rounds;
partner attribution 0.8; mismatch damping 2; motion shrink 25; panel exponent 0.25;
elimination weight 1.25; field exponent 0.15; side advantage -10; `peak_window` 8;
no speaks fusion. The measured 0.6335 comes with a caveat: `k_init` and the K damping
were swept on the same era before it was frozen, so it is mildly optimistic. The
choice of list still outranks the metrics and should not be quietly reverted by
someone optimising log loss.

Parameters live in three files and they are not interchangeable:

- `data/elo_params.json` - the shipped engine, above.
- `data/elo_params_simple.json` - the five-parameter version: K 56 to 32 over a
  90-round time constant, side -10, carry 1.0, `peak_window` 8, everything else off.
  Measured, not shipped.
- `data/elo_params_predict.json` - the elaborate engine, for head-to-head. Keeps the
  speaks fusion, `margin_weight`, `partner_alpha` 0.6, `mismatch_damp` 1.0, panel and
  field weighting.

Forcing the hybrid onto simple Elo breaches the 1.20× calibration ceiling (1.35×). The
split is what keeps both constraints satisfied; do not collapse it.

---

## 2. What was built, measured, and NOT shipped

All of it still runs. It is switched off rather than deleted because the measurements are
the evidence for the decisions above, and a measurement that cannot be re-run stops being
evidence. **Do not delete these to "clean up".**

| thing | module | why it is off | evidence |
|---|---|---|---|
| batch time-dynamic Bradley-Terry | `npdl_elo/rankmodel.py`, `whr.py` | beat the online rating on a fair test (0.62913 vs 0.63177) and its **lists** were rejected on inspection | `reports/rank_bakeoff.json` |
| conformal peak bound | `npdl_elo/conformal.py` | coverage is honest (93.2–96.9% per bucket) but it ranks *worse* than a miscalibrated Laplace bound | `reports/conformal_peak.json` |
| elite-weighted arbiter | `npdl_elo/elite.py` | the tuning target for the rejected ranking work | `reports/ablation.json`, `elite_frozen.json` |
| cross-era drift bands | `tools/drift.py` | measurement, not a model change; the joint fit already equates implicitly | `reports/drift.json` |
| embedding models (5 tested) | `tools/semantic_slots.py`, `distil_lexicon.py` | **see §4** — they were compensating for parser bugs | `reports/hybrid_tune*.json` |
| `EloParams.speak_credit` | `npdl_elo/ratings.py` | scales each debater's own share of a result by their own speaker z. Wins log loss on the Elo surface and almost none of it reaches the hybrid; what it actually does is **inflate the rating scale**, and on the predict engine it breaches the 1.20× calibration ceiling | `reports/speak_credit.json`, `reports/speak_credit_predict.json`, `reports/speak_credit_controls.json`, `tools/speak_credit_sweep.py`, `tools/speak_credit_controls.py` |

`data/whr_params.json`, `conformal_peak.json`, `era_drift.json` and `elite_weights.json`
exist for these tools. Publishing ignores them.

**`speak_credit`, in more detail, because it is the one that looks like a win.** ε was
0.62362 (val 2023-10-07 / test 2025-02-15, re-derived — the checked-in ε of 0.623515 was
written on a different era split and could not gate this). Validation picked 0.40 on the
simple engine and 0.30 on the predict engine, both from smooth unimodal curves, and both
posted a big Elo-surface gain: −0.00455 (z −5.3) and −0.00399 (z −4.0). Almost none of it
survives to the surface that ships. On the hybrid the same variants are −0.00049 (z −2.3)
and −0.00046 (**z −1.9**, missing the pre-stated z ≤ −2 bar), because the gradient booster
already has speaker points as features — the rating channel is re-deriving what the
predict stack already knows.

The reason log loss improves is that the term inflates the **scale**, not the ordering.
Mean career peak moves +57.6 (simple) and +43.1 (predict); GM holders go 166 → 804 and
201 → 683. Title cutoffs are absolute, so that is the term handing out titles, and every
metric in `evaluate.metrics` is blind to it because they all read rating *differences*.
Widening the spread is also why the nats appear — the Elo surface was underconfident and a
temperature increase buys nats there — and on the predict engine it overshoots into
**1.22× worst-bucket calibration against the 1.20× ceiling** (ECE 0.0116 → 0.0135), which
fails the variant on a hard constraint on its own.

The docstring used to claim "the multiplier averages to 1 across the field and the scale
does not drift". It does not: mean own-z is **+0.418 on the side that won and −0.407 on
the side that lost**, so gains are inflated and losses damped by nearly the same fraction,
98,919 times. That claim, and the prose that described a directional term the formula never
implemented, are corrected in `EloParams.speak_credit`.

**And it is not a speaker term at all**, which is the finding that settles the "is a sixth
number worth it" question for the simple engine. `tools/speak_credit_controls.py` re-runs
the simple engine on four speaks maps of *identical coverage*, each stripping one component
out of z (validation era only — the test era was already spent). At the winning c = 0.40:

| map | what it keeps | validation delta |
|---|---|---|
| `real` | everything | −0.00461 |
| `outcome` | only the mean z for that side's **result** — zero per-debater information | **−0.00602** |
| `outcome_all` | the same, on all debater-rounds instead of the 82.4% with a score | **−0.00685** |
| `centred` | round-mean z removed (judge generosity gone) | −0.00563 |
| `side_centred` | z centred within the debater's own side — the purely per-debater part | **+0.00016 ± 0.00030** |

A map containing no speaker information *beats* the real one, and the part that is actually
about who spoke well is worth nothing at either dose tested (+0.00016 at 0.40, −0.00001 at
0.20). The term earns its nats by stepping further for winners than for losers — the same
asymmetry that inflates the scale — and that mechanism needs no `speaker_points` table. It
would be a sixth number that reads a whole new table for zero speaker-attributable gain,
which is exactly the trade §1 refuses. For scale, moving the K the engine already has
instead of adding a number: K ×1.40 is −0.00162 for +40 points of mean peak.

Left open, deliberately, as a *different* piece of work: an outcome-asymmetric step size is
worth ~−0.0069 nats on validation at full coverage — about 65% of the whole 0.0106 simple-
vs-elaborate gap — but it inflates the scale, so it would need `tools/title_cutoffs.py`
re-run (§3: recompute rather than adjust) and an argument for why winners should learn
faster than losers. It should not arrive disguised as a speaker term.

---

## 3. Constants that look arbitrary and are not

Each of these was measured, several were wrong once, and all of them will look like
magic numbers to a reader. Changing one without re-running its measurement is the most
likely way to silently regress this project.

**`EloParams.peak_window = 8`** — the online peak used to be the running maximum of the
instantaneous rating. A running maximum never comes back down, so it kept every high
draw of noise: overshoot was **72–87 points at every experience level**, flat, which is
the signature of selection on noise rather than of anyone peaking and declining. Eight is
calibrated against the batch model's near-zero overshoot; 12 over-corrects to −14.5.
Re-derive with `tools/peak_window.py`.

**Title cutoffs `1746.6 / 1698.5 / 1630.7 / 1559.7`** — not round numbers because they
are the *original populations* re-derived on the corrected peak scale (GM 318, IM 217,
FM 516, CM 955, ATGM 15). Absolute cutoffs would have stripped titles from about a third
of the people holding them. If the engine changes again, recompute rather than adjust.

**`search.SPAN = 12`** — prominence is a **tiebreaker** added directly to a string score
whose range is ~100 and whose step is 4 per character of match position. The first
version used 140–360, which made prominence the entire ranking and cut exact-name
recall@1 from 84.3% to 56.2%. If a prominent entity ever outranks a better string match,
this is too large.

**Alias separator is `|`, never a space** — alias forms are multi-word ("alex georgatos"),
so a space-joined field cannot be split back apart. This shipped once and made recall
worse on every query shape.

**`prom_norm` clamped to 0 in `data/search_ranker.json`** — the learned ranker fitted
−6.56, i.e. *penalise* prominence. Correct for the training objective (targets are
sampled uniformly) and wrong for a user, who typing "chen" wants the prominent Chen.
Needs real query logs to fit honestly. The other ~19 weights generalise.

The same asymmetry now has a direct measurement, and it is the reason **not** to
"fix" the one number where the shipped search reads worse than the matcher it
replaced. Surname recall@5 goes 48.3% → 47.5%, which looks like a regression; the
`substring > context, prom off` control arm in `reports/search_eval_js.json` is the
identical engine with the 12-point tiebreaker switched off, and it moves **every
shape upward at once** — surname r5 back to 48.1%, and overall recall@1 53.5% →
57.4%, recall@5 72.2% → 73.8%. Prominence cannot be costing 4 points of recall on
seven unrelated query shapes because it is mis-tuned; it costs them because the
benchmark draws its target uniformly, so putting the prominent Chen first is a loss
exactly when the target is a random Chen. The old matcher scored better on surnames
by ordering ties on the match's *position in the string* — that is, by forename
length, which is noise, and noise is unbiased against a uniform sampler. Leave
`SPAN = 12` where it is; the arm is there so the next person does not read the
surname number as a defect and tune the product to a sampler.

**One primary slot per span, except intent and direction** (`ask.Asker.parse`) — a span
filling every slot it scores on let "speaker" set both the subject *and* the metric, so
"worst speaker by win percentage" ranked by speaker points (−8 points of metric
accuracy). But forcing strictly one slot cost **19 points of direction** accuracy,
because a superlative genuinely co-expresses intent and direction. Both halves are
needed.

**Context hits carry no kind bonus** (search scoring) — with it, debaters whose school is
Palo Alto scored 322 on the query "palo alto" while the school itself scored 186. A
high-bonus kind must not hijack a query aimed at a low-bonus one.

**`site/search.js` `TIER_SUB = 2000`, `TIER_CTX = 1000`** — these are new, they are not
in the measured configuration, and they exist because that configuration does not
survive contact with a real query box. The scorer in `tools/search_eval.py` spans ~100
points, with only 59 between the best substring hit and the best subsequence one; `BASE`
spans 288 from debater to judge, because it was lifted unchanged from `tools/page/app.js`,
whose own string score spans ~800 and swamps it. Put the 100-point scorer under the
288-point kind prior and a bare subsequence match collects a debater's 300 and beats a
real substring match in another kind: "menlo" answered with **Malena Bloom** above the
school, and "mlk" never reached the tournament whose initialism it is. The two constants
rank the *evidence* before the score — contiguous substring, then exact context, then
letters in order — and both exceed 352 = 40 + the largest prominence, so the tiers cannot
interleave. **Within a tier nothing changed**: the arithmetic is `search_eval.py`'s and
`SPAN = 12` is still the tiebreaker it was fitted to be. Measured paired against the flat
scale on 7,591 queries in `reports/search_eval_js.json`: better on every shape
(overall recall@1 50.7% → 53.5%) except `initial`, which loses 0.6 points. Set them to 0
to get the flat engine back and re-run `tools/search_eval_js.js`.

**`elite.SHAPE_BOTH` exists alongside `SHAPE_MAX`** — weighting a round by its *most*
elite participant loads the loss onto lopsided elite-vs-field rounds, which are the
easiest in the dataset (0.6095 against 0.6318 unweighted on the same rounds). Ordering
information lives in the ~784 elite-vs-elite rounds, which only the BOTH shape sees.

---

## 4. The embedding question, settled — and the lesson

Five models were tested for the question parser: MiniLM-L6, E5-large-v2, potion-base-8M,
potion-retrieval-32M, and a distilled static lexicon. A confidence-margin threshold was
tuned on train and scored on held-out test.

| parser state | metric slot accuracy | best embedding gain on TEST |
|---|---|---|
| before parser fixes | 69.5% | **+1.47 points → would have shipped** |
| after parser fixes | 98.2% | **−0.09 points → does not ship** |

**The embedding's entire value was compensating for parser bugs.** Fixing them was worth
about +7 points; the model was worth +1.47; once fixed it is 7.6 MB of bundle for a net
loss. The first result passed a legitimate held-out test — the mistake would have been
shipping on it without first asking why the parser was losing.

If it is ever revisited, **`potion-base-8M` is the model**: 7.6 MB int8, 256-dim, a
static token lookup with no transformer and no ONNX runtime, implementable in ~20 lines
of JS. It scored higher standalone than MiniLM at a third of the size.

**Dense vectors for entities remain wrong at any size.** 38,355 short proper nouns have
no semantics to embed; 384-dim int8 for all of them is 14.7 MB against an 18 MB bundle.
The entity-resolution literature that favours embeddings benchmarks multi-field *records*
(name + address + phone), not bare two-token names. FAISS and hnswlib solve a scale
problem this corpus does not have — 38k vectors is brute-force territory.

---

## 5. Reproducing anything

```bash
python -m npdl_elo publish --no-csv     # clean + rebuild all published tables
python tools/verify_numbers.py          # 37 checks; published numbers vs the engine
python -m pytest tests/ -q              # 541 tests
python -m npdl_elo ask "..."            # the question engine

python tools/question_suite.py --build --score   # 782-question suite + accuracy
python tools/simple_elo.py               # re-tune the simple engine (needs many cores)
python tools/peak_window.py              # re-derive peak_window and title cutoffs
python tools/ablation.py                 # the five-rung ladder and its constraints
```

Heavy sweeps ran on **a6000-box** (128 cores; GPUs usually busy with other work — check
before claiming them) and the embedding work on **fortawesome** (`ssh
ubuntu@100.111.102.44`, CPU torch venv at `~/embed-venv`, plus `model2vec`). Both have
the repo synced under `~/debate-elo*`. `~/debate-elo` on the Mac is a symlink to this
checkout so the ~40 legacy `tools/cs_*.py` scripts still resolve their paths.

**Do not re-run `tools/freeze_elite.py`.** The elite weighting is frozen deliberately so
that every variant is scored against an identical weighting; recomputing it makes past
results incomparable.

---

## 6. Boundaries

- **The page is not yours.** A separate agent owns `tools/page/`. Emit numbers and
  columns; update `tools/page/PAGE-API.md`; do not restyle.
- **`npdl_elo/tabsim.py` is out of scope.** It is a faithful port of Tabroom's pairing
  algorithm, documented in `docs/tabroom-pairing.md`, and its deterministic fold is a
  hard constraint. It is byte-identical to where this work started. There is a
  `.gitignore` rule for `*.orig` because a stale second copy of it was once committed and
  a second copy invites editing the wrong one.
- **ε is stated before measuring, not after.** `tools/baseline.py` derives it from the
  baseline's own noise (hybrid + 2× paired se). Picking it afterwards makes it a
  rationalisation.
- **Fold both sides.** `search.fold` must be applied to the query *and* the indexed text.
  A fold on one side only silently stops exact matching — that is how a debater stored
  with U+00B4 as an apostrophe became unfindable.

---

## 7. Open items

**Known bugs / gaps**

- `direction` slot is the weakest at 90.1% (n=583); `subject` 94.4%, `limit` 92.2%.
- `elo_se`, `elo_rel` and `elo_lcb` are refitted automatically on publish, but the
  split-half curve behind them was characterised on the elaborate engine. Their absolute
  values are provisional. `elo_lcb` has R² = **−5.1** against the measured curve and is
  deliberately **not** in the bundle.
- 969 debaters have no resolved forename; their "full name" is a bare surname shared with
  dozens of people and no engine can rank one first. `name_certain` is now 0 for all of
  them.
- 119 same-name debaters remain unmerged on purpose — they shared a tournament, which is
  the one signal proving two people are distinct.
- **The title cutoffs no longer produce the populations they were derived to preserve.**
  `data/titles.json` is what `enrich` loads (1884.5 / 1833.0 / 1747.1 / 1629.2, ATGM 31)
  and it records the populations those cutoffs were chosen to give: GM 650, IM 1093,
  FM 2147, CM 4099 out of 8,526 eligible. Against the engine and database as they stand
  today they give **GM 165, IM 437, FM 1540, CM 3979 out of 8,264** — Grandmaster is
  roughly a quarter of what it was fitted to be, and only CM still lands. (Those
  counts moved slightly when the entry-code initialisms and the disconnected
  pockets came out; the conclusion did not.) §3 above quotes a
  third set of numbers again (1746.6 / 1698.5 / 1630.7 / 1559.7, GM 318), so the prose,
  the file and the data now disagree three ways. §3's own rule is the answer — *if the
  engine changes again, recompute rather than adjust* — but recomputing moves titles on
  live profiles, so it is a decision rather than a fix. Re-derive with
  `tools/title_cutoffs.py`, and update §3 in the same commit.
- `elite.calibration_ratio` is **seed-unstable**, and the constraint built on it inherits
  that. `tools/baseline.py` fits its hybrid with `HistGradientBoostingClassifier(
  random_state=0)`; across seeds 0–4 the worst-bucket ratio for one variant ran
  1.101 / 1.210 / 1.204 / 1.174 / 1.182 against a 1.20× ceiling, so the same variant
  passes or fails depending on the seed, and a claimed 0.04 improvement sat inside a
  ±0.05–0.11 band. The ratio's own docstring warns about this and `min_claim` damps but
  does not remove it. Quote a seed band, or average over seeds, before resting a decision
  on this number. ε is anchored to the seed-0 hybrid too, which is the lowest of the five.

**Decided, do not re-litigate**

- Ascending person-level queries ("worst debater in 2020") return named rows. The concern
  was raised — it names identifiable minors, and the bottom of a rating list is where a
  rating means least — and the decision was to leave them as they are.
- The shipped rating stays, despite being fourth on its own accuracy table.

**Worth doing next, in rough value order**

1. The `direction` slot, now measurable at n=583.
2. `elo_se` now ships the population-scale standard error of measurement (September 2026); the split-half spread stays in the fit points as "se".
3. Real query logs, which would let the learned ranker's prominence weight be fitted
   honestly instead of clamped.
4. More executors in `ask.py` — round-level and tournament-level questions are thin.
