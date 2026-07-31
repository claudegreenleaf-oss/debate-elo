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
| **rate and rank** | simplified Elo, 5 parameters | every rating, leaderboard, profile, title | 0.6350 log loss, 64.17% acc |
| **predict** | experience-gated hybrid over gradient boosting | head-to-head calculator **only** | 0.6188, 66.13%, calibration 1.14× |
| **ask** | schema-derived slot parser | `python -m npdl_elo ask` | 95.9% held-out slot accuracy |

**The displayed rating is deliberately the less accurate one.** Simple Elo costs 0.0106
nats against the elaborate version — about 7.6% of all the headroom that exists between a
coin flip and the entropy floor — and was chosen anyway, because the elaborate version's
leaderboards were rejected on inspection. That was a human judgement (`Thomas`), it
outranks the metrics, and it should not be quietly reverted by someone optimising log
loss.

Parameters live in two files and they are not interchangeable:

- `data/elo_params.json` — the simple engine. K 56→32 over τ=90, side −10, carry 1.0,
  `peak_window` 8. Everything else off.
- `data/elo_params_predict.json` — the elaborate engine, for head-to-head. Keeps the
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

`data/whr_params.json`, `conformal_peak.json`, `era_drift.json` and `elite_weights.json`
exist for these tools. Publishing ignores them.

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

**Title cutoffs `1746.6 / 1698.5 / 1630.7 / 1588.4`** — not round numbers because they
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

**One primary slot per span, except intent and direction** (`ask.Asker.parse`) — a span
filling every slot it scores on let "speaker" set both the subject *and* the metric, so
"worst speaker by win percentage" ranked by speaker points (−8 points of metric
accuracy). But forcing strictly one slot cost **19 points of direction** accuracy,
because a superlative genuinely co-expresses intent and direction. Both halves are
needed.

**Context hits carry no kind bonus** (search scoring) — with it, debaters whose school is
Palo Alto scored 322 on the query "palo alto" while the school itself scored 186. A
high-bonus kind must not hijack a query aimed at a low-bonus one.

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
python -m pytest tests/ -q              # 268 tests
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

**Decided, do not re-litigate**

- Ascending person-level queries ("worst debater in 2020") return named rows. The concern
  was raised — it names identifiable minors, and the bottom of a rating list is where a
  rating means least — and the decision was to leave them as they are.
- The simplified rating stays, despite being fourth on its own accuracy table.

**Worth doing next, in rough value order**

1. The `direction` slot, now measurable at n=583.
2. Refit `elo_se`/`elo_rel` on the simple engine and re-characterise the split-half curve.
3. Real query logs, which would let the learned ranker's prominence weight be fitted
   honestly instead of clamped.
4. More executors in `ask.py` — round-level and tournament-level questions are thin.
