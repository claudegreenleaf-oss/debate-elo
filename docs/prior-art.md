# Prior art and the rating literature

What else exists, what it does, and which findings in the literature are
actionable here. Read before changing the rating engine — several things this
project already does were arrived at independently and are corroborated below,
and several open questions have published answers.

---

## Part 1 — other debate rating projects

### Debate Land — "OTR" ([methodology](https://www.debate.land/news/methodology))

**Not an Elo system**, despite being described as "ELO-like". It is a
per-tournament composite:

```
OTRcomp = (pWP * opWPM) + (∑ RxRcomp) * BreakBoost * rnpScore
```

- `pWP` = prelim win percentage; `opWPM` = mean of opponents' prelim win rates.
- `RxRcomp` = `1 + (x^5 / (1 + sqrt(x^9)))` where `x = opPWP − PWP`, an
  "underdog modifier" — zero when negative, so beating a stronger team adds and
  losing to one never subtracts.
- `BreakBoost` = round last won plus one (quarters → ×2, semis → ×3).
- Season total is the sum of tournament composites times **a deflator that
  decreases the score as a function of number of tournaments attended**.

Two things are worth noting against our own findings. First, it is a
*points-accumulation* system, so it has no probabilistic interpretation and
cannot be scored by log loss — and indeed publishes no accuracy figure. Second,
the deflator is the mirror image of a trap this project measured and rejected:
we found that discounting by posterior width correlates +0.93 with round count
and *stops ranking skill and starts ranking who showed up*. Debate Land applies
an attendance correction deliberately and in the opposite direction. Neither
choice is obviously right, but ours is at least measured.

### NSD / DebateDrills ([NSD](https://www.nsdebatecamp.com/elo-rankings), [DebateDrills](https://www.debatedrills.com/rankings), [data](https://github.com/skumar-ml/debate-rankings))

Genuinely Elo-based, and the closest comparator. Covers **LD and PF**. Stated
mechanics:

- Points scale with opponent strength, as in standard Elo.
- "Tournaments with more entries and thus more bids are given proportionally
  more weight."
- "An additional bonus for reaching elimination debates, based on the size of
  the tournament, and **elo losses in elimination debates are scaled down**."

The last one is a substantive disagreement with this project. Scaling down elim
losses is not a rating adjustment, it is a *bonus for having advanced*: it makes
the rating a partial function of attainment rather than of strength, and it
breaks the zero-sum property that keeps an Elo scale stable. This project
handles elims through `elim_weight` and `elim_depth_exp`, both fitted against
out-of-sample log loss and both symmetric across wins and losses — the same
reasoning that made `mismatch_damp` symmetric.

The shared GitHub repo is a **data archive only** — "NSD x DebateDrills x
DebateLand elo-rankings (2021-2024)", no algorithm, no parameters, no
evaluation. None of the three publishes a K-factor, a starting rating, a
calibration table, or any accuracy number.

> **The gap this project fills.** No debate rating system found here publishes
> out-of-sample predictive accuracy. Not log loss, not Brier, not calibration,
> not a baseline comparison. That is the entire basis on which this project's
> parameters are chosen, and it is why the shipped engine is deliberately the
> *less* accurate of the two it runs (see README, "Two models, two jobs").

### APDA — [results.apda.online](https://results.apda.online/)

Point accumulation across tournaments, seasons 2004-05 to 2025-26, covering team
standings, speaker rankings and club rankings. **No API and no data export**, and
no published methodology. Important for scope: APDA runs its own results system,
so the 27 APDA tournaments reachable on Tabroom are a small and probably
unrepresentative slice of the circuit. An `apda` rating built from Tabroom alone
should say so.

### Monash — Elo for British Parliamentary ([article](https://monashdebaters.com/introducing-elo-ratings-in-british-parliamentary-debating))

The only source found that handles **four-team rounds**, which is the shape BP
and Worlds take. Their approach:

- Each 4-team debate is decomposed into **six pairwise matchups**; a 3rd-place
  team "wins against 1 team and loses against 2".
- Team rating is the **arithmetic mean** of its two speakers, `(RA + RB) / 2`.
- When a team's rating moves by X, each speaker moves by X — the same
  both-partners-move-together rule this project uses.
- `K = 32`, so a single debate can move a team up to 96 points (3 opponents).

Relevant only if BP or Worlds is ever added. Note their K is unfitted (the chess
default), and they observe swings "often approaching 300 points", which is what
an unfitted K on a short season looks like.

### Not reachable

[TOC bid list](https://tocbidlist.com/) (HTTP 307) and
[SpeechRanks](http://www.speechranks.com/ranking/event/TP) (connection refused)
did not respond. The TOC bid list matters for a future scope decision — it is the
natural definition of "the national circuit" for LD, PF and policy, and would be
a principled alternative to rating every tournament on Tabroom.

---

## Part 2 — the rating literature, and what is actionable

### Aldous, *Elo Ratings and the Sports Model* ([PDF](https://www.stat.berkeley.edu/~aldous/Papers/me-Elo-SS.pdf))

The most useful source here, and it corroborates this project's central claim
from a completely different direction.

**The headline result.** From the simulation study, under three different models
of time-varying strength:

> "Under plausible models of time-varying strengths, the typical error of
> predicted win-probabilities will not be substantially less than 10%,
> regardless of number of matches played."

He raises this specifically to contradict the widely-copied "ratings tend to
converge on a team's true strength after about 30 matches" claim, whose origin
he could not find and for which he found no theoretical or empirical basis.

This matters to us twice over. It independently supports the README's position
that there is an irreducible accuracy floor — we measured ours directly from
split panels (per-ballot entropy floor ≈ 0.554 nats against a coin's 0.693, so
only ~0.14 nats are available to any model). And it undercuts the intuition that
a debater with enough rounds has a "settled" rating, which is exactly why this
project reports accuracy **banded by the least-experienced debater's round
count** rather than in aggregate.

**Three sources of rating error**, a useful decomposition we do not currently
name explicitly:

- **Mismatch error** — using an update function not adapted to the win-probability
  function. Measured small: 0.9–2.9% RMS for logistic `W` (Table 2).
- **Lag error** — data comes from past results reflecting past strength.
- **Noise** — randomness of recent results.

The choice of K (`δ` in his notation) is precisely the **bias-variance tradeoff
between lag error and noise**, which is a cleaner statement of what our
`k_init`/`k_final`/`k_tau` schedule is doing than anything currently in the
README.

**A concrete open project he flags, which we are unusually well placed to run.**
The balance relation between update function `Υ` and win-probability function `W`
is

```
Υ(u)/Υ(−u) = W(−u)/W(u)                                    (6)
```

Conventional Elo uses `Υ(u) = δ·L(−u)` (scaled logistic), which satisfies it. But
the extra freedom in the general solution allows imposing a *second* condition —
that the **variance** of the rating change be constant — giving the
"variance-stabilising" update

```
Υ(u) = δ·sqrt( W(−u) / W(u) )                              (9)
```

He writes: *"This suggests a project: look at real-world Elo ratings based on the
logistic, and see whether the alternative update function (9) arising from the
Cauchy gives better predictions."* We now hold ~1.76M rated debates across six
formats and a forward-chaining tuning harness that can score exactly this. It is
a drop-in change to the update step and would be scored the same way everything
else here is.

### Kovalchik, *Extension of the Elo rating system to margin of victory* (Int. J. Forecasting 36:1329-1341, 2020) — [abstract](https://ideas.repec.org/a/eee/intfor/v36y2020i4p1329-1341.html)

Four MOV extensions compared: **linear, joint additive, multiplicative, logistic**.
Result: all MOV variants using within-set statistics improved predictive
performance over standard Elo, but **only the joint additive model yielded
unbiased ratings with stable variance** in simulation.

Directly relevant: `margin_weight` ships at 0.0 here, and the speaker-point
margin enters only the head-to-head engine. If margin is revisited, this says
*which* functional form to use — the naive multiplicative form is the one that
destabilises variance. (Caveat: tennis games-won is a far cleaner margin signal
than debate speaker points, which this project already documents as the dirtiest
field on Tabroom.)

### Angelini, Candila & De Angelis, *Weighted Elo rating for tennis match predictions* (EJOR 297:120-132, 2022) — [PDF](https://cris.unibo.it/bitstream/11585/821483/2/Weighted%20ELO%20rating%20predictions%20in%20tennis.pdf)

Weights the Elo update by the scoreline of the last match. Evaluated on **60,000+
ATP/WTA matches** against standard Elo, Bradley-Terry, and the Klaassen-Magnus
logit and Del Corral probit regressions. WElo beat all four on **both Brier score
and log loss**, and returned +3.56% ROI (men) / +2.93% (women) on a betting
strategy, 2012-2020.

A special case of Kovalchik's multiplicative model, but with no tuning parameters
to set — which is why they claim reproducibility over her framework.

### Chan, *MSE-optimal K-factor of the Elo rating system for round-robin tournament* (JQAS 18:59-72, 2022) — [abstract](https://ideas.repec.org/a/bpj/jqsprt/v18y2022i1p59-72n3.html)

Derives the K minimising mean squared error rather than picking it by heuristic.
Finding: the optimal K depends strongly on **n** and on **the variance of the
deviation between true rating and pre-tournament rating**.

That is a theoretical justification for something this project already does
empirically — per-debater K decay, where a novice with four rounds moves on a far
larger K than a partner with eighty. Their deviation-variance term is exactly the
quantity our K schedule is proxying with round count.

### Hamilton, Kalenkova & Roughan, *The impact of intransitivity on the Elo rating system* ([PMC](https://pmc.ncbi.nlm.nih.gov/articles/PMC12742789/))

First rigorous analysis of Elo under violated transitivity. Two results we should
care about:

1. **Ratings depend on the schedule, not just on skill.** When the advantage
   matrix is not strongly-transitive, different *selection* matrices `Q` (who
   plays whom) give different final ratings: "the long-term outcome of the
   ratings system doesn't just depend on the skill of the players, it depends on
   the probabilities with which players are selected to play one another."
   This is a formal statement of the README's regional-linkage caveat, and it
   gets sharper at national scale where the schedule is far from random.
2. **A measurable intransitivity statistic**, `I(A)`, with values below 1
   indicating predominantly transitive games and above 1 intransitive.

This project already tested non-transitivity two ways — cyclic-triad rate against
what transitive Elo itself predicts (16.99% observed vs 18.80% predicted, a 9.6%
*deficit* of cycles), and mElo2k with 1/2/4 cyclic dimensions (no log-loss change,
style vectors shrinking to magnitude 0.0016). `I(A)` would be a third and more
principled measure, and unlike the other two it is a single comparable number.

### Team skill aggregation

*Evaluating Team Skill Aggregation in Online Competitive Games* was not
retrievable (ResearchGate 403). The question it addresses — mean vs sum vs max vs
min vs weighted aggregation of individual ratings into a team rating — is live
here as `partner_alpha`, which weights the stronger partner and ships at 0.5 (the
flat mean). Worth another attempt through a different host.

---

## Results

Two of the four follow-ups have been run. Both are recorded here whatever they
said, because a measurement that only gets written down when it agrees with you
is not a measurement.

### 1. Aldous's variance-stabilising update: tested, and it loses

Implemented as `ratings.variance_stabilising_gain`, applied as a multiplier on
the delta so K decay, panel weight, elim weight and the credit split are all
untouched and the comparison isolates the update shape. Scored by
forward-chaining out-of-sample log loss on each format's held-out era, every
other parameter held at its fitted value.

| format | conventional | variance-stabilised | difference |
|---|---:|---:|---:|
| parli | 0.64178 | 0.64245 | +0.00068 |
| LD | 0.61621 | 0.62030 | +0.00410 |
| PF | 0.62375 | 0.62614 | +0.00239 |
| policy | 0.59741 | 0.60212 | +0.00471 |

**Worse in all four, consistently.** For scale, the gap between the shipped
simplified Elo and the elaborate version is 0.0106, so LD and policy give up
roughly 40% of that by switching update shape.

The direction is interpretable rather than mysterious. Holding the variance of
the rating change constant means damping the update exactly where the result was
most surprising - and in debate a surprise is disproportionately *information*,
not noise, because the favourite is rarely a heavy favourite to begin with. The
per-ballot entropy floor of ~0.554 nats says most rounds are close; there is no
long tail of lopsided matchups whose variance needed stabilising.

So the answer to Aldous's open question, on 1.8M debate rounds: the conventional
logistic update is better, and the alternative is not worth its complexity here.
The code stays, switched off behind `EloParams.variance_stabilised`, so the
result can be re-run rather than taken on trust.

### 2. I(A) intransitivity: computed, but it disagrees with the other two tests

`tools/intransitivity.py`. Raw I(A) is uninterpretable on its own - a pair that
met three times can only score 0, 1/3, 2/3 or 1, and that sampling noise lands
in the residual where nothing distinguishes it from real cyclic structure. So
each format is scored against its own null: fit the additive model, regenerate
every pair's record from it with the same number of meetings, recompute.

| format | I(A) | transitive null | pairs |
|---|---:|---:|---:|
| parli | 1.661 | 1.532 | 5,497 |
| LD | 1.687 | 1.496 | 11,265 |
| PF | 1.685 | 1.520 | 36,631 |
| policy | 1.708 | 1.506 | 24,165 |

Every format sits **above** its null - nominally "more intransitive than
transitive play alone would produce". That contradicts both of this project's
existing tests, which found the opposite: a 9.6% *deficit* of cyclic triads
against what transitive Elo predicts, and mElo2k style vectors shrinking to
magnitude 0.0016.

**Do not read this as evidence that playstyles exist.** Two explanations are
more likely than rock-paper-scissors, and neither is controlled for here:

- **Time.** The pairwise matrix aggregates a pair's whole shared history into
  one number. Debaters improve; two who met as novices and again as seniors
  have a combined record that no *static* additive model can fit, and that
  misfit is non-stationarity, not intransitivity. The triad and mElo tests do
  not have this problem in the same form.
- **The fit is crude.** `div` here is the mean over incident edges, which is the
  true graph divergence only on a regular graph. The real interaction graph is
  wildly irregular, so the additive approximation is worse on observed data than
  on the simulated null, which inflates the gap by construction.

The honest summary: I(A) as implemented is not yet a trustworthy third opinion,
and the disagreement is most likely an artefact of the two issues above. Fixing
it means solving the Laplacian system properly for the additive fit and
restricting to pairs whose meetings fall inside one season. Until then the
existing triad and mElo results stand and this one does not overturn them.

### 3. Margin of victory: Kovalchik was right, and team size decides which form

Kovalchik compares four MOV extensions and finds only the *joint additive* one
keeps ratings unbiased with stable variance. This project already had a margin
term, and it was the **linear** form: `target = (1-w)*actual + w*logistic(margin_z)`,
which pays for the margin by discounting the ballot - at weight w the win/loss
only counts (1-w). The joint additive form instead ADDS the margin residual to
the update and leaves the ballot at full weight.

| format | per side | no margin | linear blend | joint additive |
|---|---:|---:|---:|---:|
| parli | 2 | 0.64178 | 0.64201 | **0.64069** |
| LD | **1** | 0.62653 | **0.61472** | 0.61823 |
| PF | 2 | 0.62576 | 0.62324 | **0.62253** |
| policy | 2 | 0.59815 | 0.59741 | **0.59683** |

**Joint additive wins in all three 2v2 formats. Linear wins in LD, the only 1v1
format.** That split is not noise, and it has a mechanism: speaker points are the
only per-INDIVIDUAL signal in debate. In LD they attach directly to the one
person being rated, so the margin is a clean measurement and the linear form -
which weights it heavily, at the cost of the ballot - is exploiting real
information. It is worth 0.0118 log loss there, more than the entire gap between
this project's simplified and elaborate engines. In 2v2 the margin is a team
aggregate shared between two debaters, so it is noisier, and the form that adds
information without trading away the ballot is the better bet.

Also worth noting: in parli the linear blend is WORSE than using no margin at
all (0.64201 vs 0.64178), which is exactly the instability Kovalchik predicts
for the non-joint-additive forms. `EloParams.margin_joint` selects the form.

## What to do with this

Ranked by expected value, all scored the same way everything else here is —
forward-chaining out-of-sample log loss, with the elite-weighted arbiter as a
second opinion:

1. **Test Aldous's variance-stabilising update (9)** against the conventional
   logistic update. Explicitly flagged as an open question in the literature,
   cheap to implement, and we have more data than anyone who has asked it.
2. **Compute `I(A)`** as a third non-transitivity measure, now across six formats
   — it is a single number and would make the existing null result comparable
   across formats rather than parli-only.
3. **Revisit margin as joint-additive**, per Kovalchik, rather than the
   multiplicative form — but expect the speaker-point noise floor to dominate.
4. **Do not adopt** elim-loss scaling (NSD/DebateDrills) or an attendance
   deflator (Debate Land) without measuring them. Both make the rating a function
   of attainment rather than strength, which is the failure mode this project has
   already measured once and rejected.

### 4. External validation: the first independent check this project has had

Every accuracy number elsewhere in this repo is self-scored — log loss against
our own held-out ballots. That measures calibration, not whether the thing we
are ranking is the thing the community recognises as skill. Debate Land ranks
the same debaters from the same Tabroom results by a completely different
method (OTR, a points-accumulation composite — see Part 1), so agreement with
it is evidence no amount of internal cross-validation can supply.

**All-time top 50, measured on the first full four-format build:**

| format | overlap with Debate Land top 50 | rank correlation |
|---|---|---|
| Lincoln-Douglas | 50 / 50 | +0.655 |
| public forum | 49 / 50 | +0.476 |

Overlap is near-total; the correlation is positive but far from 1, which is
what should be expected between an Elo and a points-accumulation system. The
two disagree most on *how far apart* the top debaters are, and Part 1 explains
why: their deflator penalises attendance, ours does not.

**Re-checked after every deletion pass** — synthetic brackets, placeholders,
camp exclusion and the 985 duplicate-account merges — against
`/datasets/2026-national-varsity-lincoln-douglas`, to confirm none of it
degraded agreement. It did not: the matching set is identical before and after,
only the internal ranks moved. 13 of our LD 2025-26 top 20 appear in their top
25.

| ours | theirs | debater |
|---|---|---|
| 1 | 9 | Om Modi (Lynbrook) |
| 2 | 3 | Bolang Zhu (Lynbrook) |
| 3 | 2 | Siddhartha Daswani (Harker) |
| 4 | 25 | Sarah Koshy (Greenhill) |
| 6 | 4 | Sterling Utovac (Peninsula) |
| 8 | 7 | Olivia Ohr (Marlborough) |
| 10 | 5 | Kaitlyn Tapia (Coppell) |
| 11 | 21 | Abby Merges (Marlborough) |
| 12 | 13 | Salma Gheith (Horace Greeley) |
| 13 | 10 | Zayn Charania (American Heritage Broward) |
| 14 | 11 | Kaison Maruyama (Harvard-Westlake) |
| 15 | 16 | Sanjith Senthil (Harker) |
| 18 | 18 | Atharva Srivastava (McNeil) |

Three caveats, stated because the number is only as good as its units. Their
public list identifies most entries by school plus initials ("Lynbrook BZ"), so
the join is by initials and is ambiguous where a school has two debaters sharing
them: "Harker SS" is either Sanjith Senthil or Sofia Shah, and both are in our
top 20 — which is why the count is 13 and not 14. Their season is 2026 and in
progress; ours is 2025-26 complete. And their ordering is OTR, so a rank gap is
not by itself an error in either system.

The comparison is also **not available for parliamentary or policy**: Debate
Land publishes neither, which is why the college-circuit and synthetic-bracket
findings in those two formats rest on internal evidence alone.

### 5. Scope, checked against the TOC bid circuit

tocbidlist.com is unreachable (307, its APIs 404), but the national circuit does
not need a third-party list. Tabroom defines it directly as **circuit 228,
"Tournament of Champions"** — Yale, Glenbrooks, Berkeley, Stanford, the Barkley
Forum, Blake, Greenhill, Apple Valley and the rest. `tools/toc_circuit.py`
crawls its calendar across 2013–2026 (679 tournament ids, saved to
`data/toc_circuit_ids.txt`) and reports the overlap.

| format | circuit tournaments in our data | circuit share of matches | circuit share of the top 100's entries |
|---|---|---|---|
| parli | 62 | 8.4% | 7.1% |
| LD | 380 | 16.2% | **37.9%** |
| PF | 369 | 18.6% | **35.0%** |
| policy | 312 | 16.5% | **27.7%** |

The question was never whether to rate *only* these — that discards four fifths
of the data. It is whether the leaderboards measure circuit debate or measure
who entered the most local tournaments. In the three national formats the top
100 draw roughly **twice** the base rate of their rounds from bid tournaments,
which is the enrichment you would want and did not have to be engineered: no
part of the rating knows what a bid tournament is.

Parliamentary is the exception at 7.1%, and correctly so — the NPDL is a
separate league that does not compete on the TOC circuit, which is also why it
is a separate pool.

So the scope stands as it is, and the circuit list is kept as a *reporting*
dimension rather than a filter.

### 6. Is ranking by peak overfitting to short hot streaks?

A reasonable worry, and the reasoning behind it is sound: peak is a *maximum*,
maxima are biased upward by whatever noise is in the series, and a short career
has a high K and an unconverged rating. The parliamentary all-time list is full
of 26- to 36-round records sitting above 178-round ones, which is what a
noise-inflated maximum would look like.

The descriptive evidence looked damning at first. The 99th-percentile peak by
round count *rises* with rounds in the deep formats — LD 1842 → 2234, PF 1834 →
2157 — which is what should happen, since climbing means beating more strong
people. Parliamentary is **flat**: 2006, 2082, 2074, 2104, 2076, 2078. A
25-round parli debater reaches the same ceiling as a 200-round one.

Two out-of-sample tests, both on a chronological 70/30 split of parli, say the
correction is nevertheless wrong.

**Shrinkage fitted on held-out rounds.** Scoring `mu + (peak - mu) * n/(n+k)`
against each debater's win rate over rounds not used to compute the peak:

| k | 0 | 10 | 30 | 50 | 100 | 250 |
|---|---|---|---|---|---|---|
| Spearman | **0.5946** | 0.5893 | 0.5868 | 0.5857 | 0.5822 | 0.5777 |

k = 0 is raw peak, and it wins outright; every amount of discounting makes the
ordering monotonically worse.

**Do short peaks over-predict?** If a 26-round peak were mostly luck, those
debaters would fall short of it later. Observed minus expected win rate on
held-out rounds, bucketed by the rounds behind the peak: 20-29 **+2.76%**, 30-49
+1.57%, 50-79 +3.54%, 80-129 +4.09%, 130+ +1.22%. No downward trend for short
records. (The uniformly positive residual is survivorship — this cohort is by
construction still competing.)

**What the flat ceiling actually is.** Strength of schedule explains it. Among
the top 50, LD debaters face the same opposition at every career length (~1769),
because its pool is deep enough that the top is unreachable without playing
strong people. Parliamentary's short top-50 records face **1596.8** against its
long records' **1639.5** — 43 Elo weaker. The NPDL is a thin enough field that
the ceiling can be reached quickly.

So a short parli peak is a slightly *cheaper* achievement, which is a claim
about what a peak means — not evidence that the number is noise. Elo already
prices most of the schedule difference in. Round-count shrinkage, a peak LCB and
a higher round floor are all rejected; if the schedule point is ever worth
acting on, the honest lever is strength of schedule directly.

### 7. K that shrinks as a rating gets high

The round-count decay (`k_init` → `k_final` over `k_tau`) cannot tell a
genuinely strong debater from one riding a short streak, because both are early
in their career. parliamentary's tuned `k_init` is 110 against a `k_final` of 16
and a `k_tau` of 90, so a 30-round debater still updates at K ≈ 83 — which is
why a hot streak spikes a peak.

**Cutting K globally is expensive.** Sweeping `k_init` on the untouched test
era: 110 → 0.63553, 70 → 0.63694, 55 → 0.63897, 40 → 0.64243, 30 → 0.64588. The
model's entire edge over a coin flip is 0.693 − 0.636 = 0.057, so `k_init` = 40
spends **12% of all the signal it has** to clear short records from the top 50.
Slowing the decay pays some of it back (70/130 beats 70/90) but not most.

**Damping K by RATING instead is free, and better than free.** This is what
USCF and FIDE do in bands, and it acts only at the top of the scale, where the
leaderboard is decided, leaving the mid-pool — most of the matches and most of
the predictive signal — alone:

    k /= 1 + max(0, rating - k_rating_r0) / k_rating_tau

| format | fitted r0 / tau | log loss off → on | short records in top 50 |
|---|---|---|---|
| parli | 1550 / 250 | 0.63553 → **0.63423** | 25 → 17 |
| LD | 1600 / 250 | 0.60561 → **0.60390** | 1 → 0 |
| PF | 1700 / 250 | 0.61632 → **0.61572** | 0 → 0 |
| policy | **off** | 0.58112 (best) | — |

So accuracy improves *and* the short-record inflation falls: it is not a trade
of prediction for tidiness, which is what a global K cut would have been.

Policy is the exception and is left undamped. Its log loss rises monotonically
as damping strengthens, approaching the undamped value from above (r0 1500 →
0.58813, 1700 → 0.58420, 1900 → 0.58210, 2000 → 0.58160, off → 0.58112). Policy
has by far the widest rating spread — a 2568 maximum against parli's 2255 — so
its high band sits above anything worth damping, and its ratings evidently
still carry information at the top that a smaller K would throw away.

### 8. The NPDL table, and the round floors it sets

Parliamentary had no external check — Debate Land does not cover it, so every
parli finding above rested on internal evidence. The NPDL publishes its own
season standings (`npdl_elo/rankings.py`, seasons 2017–2025), and that is the
league itself, which makes it the closest thing to ground truth available.

It measures something different and that governs the reading: NPDL points
**accumulate over tournaments attended**, so they reward travel as well as
winning, and Elo has no attendance term at all. Perfect agreement is neither
expected nor wanted.

**Joining it is where the first attempt went wrong.** Candidates were keyed by
surname in a dict, so a school with two debaters sharing one silently kept
whichever came last: Menlo's "Egleson" resolved to Tamsin (11 rounds) rather
than Persis (99), Berkeley's "Goldblum" to Sage (10) rather than Kash (92).
That understated agreement and had to be fixed before anything could be read
off it — keep every same-surname candidate, take the most active, and require
BOTH partners before counting a team.

**What it showed.** Our top 25 for 2025 split almost perfectly on round count:
every debater with 60+ rounds sat in the league's top 4% (Miller and Georgatos
at 0.6%, Egleson 1.1%, Greenleaf 1.7%, Savla 2.3%), while those under ~35 sat in
its bottom half or worse — Crepon-Wall 19th on 20 rounds against a league
standing in the bottom 0.6%, Wray 22nd on 19 rounds and unranked entirely.

**This overturned §6.** The held-out test there found raw peak beat every
shrinkage and concluded short records were fine. That test required each debater
to have later rounds to score against, which structurally excluded the debater
who spikes over 15 rounds and stops — exactly the population in question. The
league table has no such hole.

Sweeping the floor against it, over 3,485 matched debater-seasons and 2,142
careers:

| season floor | agreement | | career floor | agreement |
|---|---|---|---|---|
| 5 | 0.503 | | 20 | 0.595 |
| 10 (was) | 0.567 | | 30 | 0.639 |
| **20** | **0.653** | | **50** | **0.671** |
| 30 | 0.651 | | 60 | 0.685 |
| 40 | 0.599 | | 80 | 0.689 |

So the season floor moves 10 → 20 and the career floor 20 → 50. Shrinkage was
re-tested against the same target and is still not worth it (0.503 raw, 0.516 at
its best k), which is why the fix is a floor and not a discount.

The career floor stops at 50 rather than the 80 optimum deliberately: league
points reward attendance, so a round-count filter agrees with the target partly
*by construction*, and the gain past 50 is mostly that tautology.

Median league percentile of our 2025 top 25 afterwards: **8.0%**, with 25 of 25
matched. The three that remain low — Winkel, Crepon-Wall, Pham — are not a
round-count problem (Pham has 39). The league ranks NPDL member teams only, so a
debater whose Tabroom results we rate but who is not registered with the league
scores near zero there whatever their skill.

### 9. Elo and Glicko-2: a hybrid, but by division of labour

The two engines disagree about which is better, and which one wins depends
entirely on the job. Elo predicts more accurately; Glicko orders people better.
That looks like complementary information, so it was tested as such.

**Blending their predictions gains nothing.** Mixed on the log-odds, with the
weight fitted on the validation era and scored on the untouched test era:

| format | Elo | Glicko | best w(Elo) | blend | gain |
|---|---|---|---|---|---|
| parli | 0.63423 | 0.65203 | 0.90 | 0.63408 | +0.00015 |
| LD | 0.60390 | 0.66069 | **1.00** | 0.60390 | 0 |
| PF | 0.61572 | 0.63542 | 0.90 | 0.61521 | +0.00051 |
| policy | 0.58112 | 0.61770 | **1.00** | 0.58112 | 0 |

For predicting the next round, Glicko is a noisier copy of what Elo already
knows — not a second opinion.

**Blending their orderings also gains nothing**, in the other direction. An
earlier attempt subtracted Glicko's rd from an Elo rating, which mixes units;
rescaling rd into Elo units first (×0.812 here, the ratio of the two spreads)
makes the comparison fair, and every blend still loses monotonically in the Elo
weight:

| statistic | 2025-26 | 2023-24 |
|---|---|---|
| glicko2 − 3·rd | **0.6599** | **0.6751** |
| rank-blend w_elo = 0.25 | 0.6597 | 0.6683 |
| rank-blend w_elo = 0.50 | 0.6539 | 0.6544 |
| peak_elo − 4·rd_rescaled | 0.6405 | 0.6307 |
| shrunk(peak_elo) − 3·rd_rescaled | 0.6411 | 0.6297 |

Applying Glicko's shrinkage to Elo's estimate does not recover the gap either,
so the advantage is not the shrinkage alone — Glicko's whole update produces
better-ordered estimates while predicting worse.

So the hybrid exists, and it is the one already shipped: **Elo produces `elo`,
`peak_elo` and every accuracy figure in this document; Glicko produces
`rank_stat` and the ordering of every list.** Each is used where it wins, and
neither is blended into the other's job, because measurement says blending is
worth nothing in both directions.
