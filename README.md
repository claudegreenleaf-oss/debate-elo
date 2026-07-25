# NPDL Parliamentary Debate Elo

Elo (and Glicko-2) ratings for US high-school parliamentary debate, built from
every NPDL-sanctioned tournament on [Tabroom](https://www.tabroom.com).

Ratings are attached to **individual debaters**, not partnerships, and every
hyperparameter is fitted against out-of-sample predictive accuracy rather than
picked by hand.

```bash
pip install -r requirements.txt

python -m npdl_elo build -v      # discover, download and ingest (slow, once)
python -m npdl_elo tune          # fit the rating parameters to the data
python -m npdl_elo rank          # the leaderboard
python -m npdl_elo eval          # how accurate is it, really
```

---

## Where the data comes from

**Which tournaments count.** The NPDL publishes its sanctioned-tournament
calendar as a Google Sheet embedded on
[parliamentarydebate.org](https://www.parliamentarydebate.org/tournament-calendar).
The workbook keeps **one tab per season**, so it is a multi-year record of what
the NPDL actually recognised — not just this year's list. That is supplemented
with the Tabroom circuit calendars the NPDL rankings run off (circuits 179 and
107), and then expanded backwards: for every tournament found, Tabroom's
`past.mhtml?webname=` page lists every prior edition of the same tournament
series. A candidate only survives if its data actually contains a
parliamentary event with recorded ballots.

**The results themselves.** Tabroom has no documented public API, and it now
puts entry lists and pairings behind a login *specifically because of scrapers*.
It does, however, still serve a complete public JSON dump per tournament:

```
https://www.tabroom.com/api/download_data.mhtml?tourn_id=<id>
```

One request returns the whole tournament — every round, section, ballot,
win/loss and speaker point. This project uses only that endpoint plus two small
index pages, rate-limits itself, and caches every response permanently, so a
full rebuild of the ratings costs zero additional requests. Please keep it that
way if you modify it.

**Identity across tournaments.** Each speaker-point row carries a numeric
`speaker` id that is stable across tournaments and seasons — which is exactly
what a rating system needs. It carries no name, though, and the only name
material is the partnership label (`"Adl-Tabatabai & Liu"`), which names the
team rather than the individuals. `identity.py` recovers names by constraint
propagation: a debater's surname must appear in the label of *every* entry they
have ever competed in, so intersecting those sets collapses to one surname as
soon as someone changes partners, and partners who never split are then resolved
by elimination once either is known elsewhere. Debaters who cannot be
disambiguated are shown as `Liu/Chen? #1234` rather than being silently guessed.

---

## Modelling decisions

**Individuals, not teams.** Parli partnerships rotate constantly, so a rating
attached to a partnership decays into noise. Each debater carries a rating; a
team's strength is the mean of its two members, and both partners move by the
same delta after a round. Partnership ratings are a derived view
(`python -m npdl_elo teams`).

**Unequal partners are handled twice, in opposite directions.** Expectation and
blame are different questions.

For the *expectation*, a team is not the flat average of its two debaters — a
strong debater lifts a weak partner further than the mean implies — so team
strength is `alpha·stronger + (1−alpha)·weaker`, with alpha fitted.

For *blame*, a round played alongside a much weaker partner is weak evidence
about the stronger debater, because the result is largely decided by the weak
link. A varsity debater drawn with a random novice should not be hammered for
it, so their update is damped in proportion to the rating gap. The damping is
**symmetric across wins and losses** — shielding only the losses would let strong
debaters farm weak partners for free rating. Per-debater K decay does most of
this work anyway: a novice with four rounds moves on a far larger K than a
partner with eighty, so the learning lands where the uncertainty is.

**Multiple judges in outrounds are handled in two places.** *Closeness* rides in
the score: a 2-1 moves ratings about a third as far as a 3-0. *Confidence* rides
in K, via a fitted `panel_exp` — a 3-0 panel and a 1-0 single judge produce the
identical score of 1.0, but they are not equally strong evidence, and only the
K multiplier can express that.

**Topic imbalance is corrected per motion.** A single global side term cannot see
that one motion broke 70% government. Every section of a round argues the same
motion, so that round's aggregate result estimates its lean, shrunk toward the
global side rate by how few rooms back it up. The correction applies when
*crediting* a result — winning on a broken topic earns less — and is computed
leave-one-out, so a match never helps explain away its own outcome. It is
deliberately **not** applied to the forecasts the evaluator scores, since at
prediction time nobody yet knows how a motion will break.

**Byes and forfeits are dropped, not scored.** A team alone in the room beat
nobody. Sections that record no decision, double wins, or mismatched ballot
counts are discarded rather than fed to the model as results.

**Seasons.** Debaters graduate and improve over a summer, so ratings are pulled
part-way toward the mean at each season boundary. How far is a tuned parameter.

**Novice and open share one rating pool.** They are connected in practice —
novices become open debaters and carry their ratings with them — so a single
pool keeps everyone on one comparable scale. `--division` filters the view.

---

## Playstyles and non-transitivity

Debaters describe rock-paper-scissors matchups: a style that beats one opponent
gets crushed by another. If that exists in the results, a rating built on a
single number per debater cannot express it, and a *vector field* of matchups
could. Two independent tests say it is not there.

**Cyclic triads.** A beats B, B beats C, C beats A. Cycles occur by chance even
under perfectly transitive skill, so the observed rate means nothing until it is
compared with what the transitive model itself predicts on the same fixtures:

| | share of triads |
| --- | --- |
| cyclic, observed | 16.99% |
| cyclic, predicted by transitive Elo | 18.80% |
| (purely random outcomes would give) | 25% |

The data is **more** transitive than Elo assumes, not less - a 9.6% *deficit* of
cycles across 249,089 triads.

**Multidimensional Elo.** Balduzzi et al.'s mElo2k gives every debater a rating
*plus* a 2k-dimensional style vector, where the matchup bonus is the cross
product of the two vectors - exactly a vector field, and able to represent only
cyclic structure. Fitting 1, 2 and 4 cyclic dimensions changes out-of-sample log
loss by nothing at all, and the style vectors shrink to a mean magnitude of
0.0016. There is no cyclic signal for them to hold.

A third test - whether debaters over-perform in front of particular judges -
is **inconclusive rather than null**: only 269 debater-judge pairings reach four
shared ballots, giving a split-half correlation of +0.076 that is
indistinguishable from zero at that sample size. Debaters simply do not see the
same judge often enough in this dataset to measure it.

None of this proves playstyles do not exist. It shows they do not survive into
*outcomes* at a scale these 44,104 matches can detect - which is unsurprising
when 56% of three-judge panels disagree with themselves.

## Is it actually accurate?

The honest test for an online rating system is forward-chaining: predict each
round using only ratings built from earlier rounds, then update. No information
about a round can reach its own forecast. `tune` searches the hyperparameters
against log loss on a validation era, then `eval` reports the chosen settings
once on a later, untouched test era, against a no-information baseline.

### How predictable is a debate, even in principle?

Panels judge the same debate several times, so split decisions measure
irreducible noise directly. **56.3% of three-judge panels split**, and 78% of
five-judge panels. Fitting judge agreement gives a per-ballot entropy floor of
about **0.554** against a coin-flip's 0.693 - so only ~0.14 nats are available
to any model at all. The systems below capture about half of it.

| system | log loss | accuracy |
| --- | --- | --- |
| experience-gated hybrid | **0.6219** | 66.34% |
| prediction engine (gradient boosting) | 0.6241 | 66.28% |
| Elo, tuned | 0.6304 | 64.73% |
| Whole-History Rating | 0.6417 | 63.23% |
| Bradley-Terry, static | 0.6421 | 63.01% |
| Glicko-2 | 0.6545 | 61.50% |
| TrueSkill | 0.7531 | 60.99% |
| OpenSkill (Plackett-Luce / Bradley-Terry) | 0.7551 | 62.43% |

All scored on the identical held-out subset. TrueSkill and OpenSkill rank
competently but are wildly overconfident on their defaults, which are tuned for
matchmaking in games with a far wider skill spread than debate.

### Two models, two jobs

A **rating** must be one interpretable number - people read it and argue about
it - which caps how much it can know. A **prediction** has no such duty and can
use anything that correlates. So the Elo rating becomes one *feature* of the
prediction engine rather than competing with it, and the engine's advantage is
concentrated exactly where the rating is weakest:

| prior rounds of the least-seen debater | weight on engine | Elo | engine |
| --- | --- | --- | --- |
| 0-2 | 1.00 | 0.6395 | 0.6124 |
| 3-9 | 0.90 | 0.6326 | 0.6198 |
| 10-24 | 0.65 | 0.6326 | 0.6284 |
| 25-49 | 0.70 | 0.6737 | 0.6683 |
| 50+ | 0.65 | 0.6604 | 0.6570 |

Gate weights are fitted on the validation era and applied unchanged to the test
era. Reported metrics: log loss, Brier score, accuracy on decisive rounds, skill
relative to base rate, and a calibration table — because a rating that says 70%
should win about 70% of the time, and that is a separate question from whether
it ranks people correctly.

Accuracy is also broken out by how many rounds the least-experienced debater in
the match has behind them. A rating built on two rounds is a prior, not a
measurement, and lumping those in flatters the model.

See `reports/evaluation.json` after running `eval`.

---

## Speaker points

Collected, cleaned and reported as their own dataset — **never fed into the
ratings**. `python -m npdl_elo speaks`.

They are the dirtiest field on Tabroom: tournaments run different scales (30-point,
100-point, occasionally 0-50), judges sit at wildly different generosity levels,
and there is a steady trickle of junk — zeros for no-shows, placeholders,
forfeits recorded as full marks. So cleaning runs in two stages.

**Tournament normalisation.** Raw points are z-scored within each *event* — each
division of each tournament, since novice and open pools at the same tournament
are marked on different curves. Values outside the detected scale's plausible
band are rejected before the baseline is measured, so a pile of zeros cannot
drag it down.

**Judge normalisation.** The naive fix — z-scoring against each judge's own
average — is wrong, because a judge who only sits elimination panels legitimately
sees better speakers, and subtracting their high average would erase real
quality. Instead the model is additive,

```
points_z  =  judge_effect + debater_effect + noise
```

fitted by alternating least squares. A judge is identified as generous only if
they score *the same debaters* above what other judges gave them. Judge effects
are shrunk toward zero by ballot count, so three rounds cannot buy a large
correction.

The reported `z_adj_mean` carries both corrections; raw averages are kept
alongside but are not comparable across tournaments.

## Commands

| Command | What it does |
| --- | --- |
| `build` | Discover, download and ingest every NPDL tournament. `--no-expand` for the current season only, `--refresh` to bypass the cache. |
| `stats` | Dataset summary by season and division. |
| `tune` | Random search over Elo hyperparameters against out-of-sample log loss; saves the winner to `data/elo_params.json`. |
| `eval` | Accuracy and calibration of the saved parameters on the held-out era, plus an Elo vs Glicko-2 comparison. |
| `rank` | Debater leaderboard. `--season 2025`, `--division novice`, `--min-games N`. |
| `teams` | Partnership leaderboard. |
| `speaks` | Speaker-point dataset with tournament + judge normalisation, and a data-quality audit. |
| `profile <name or id>` | One debater's record, partners and rating trajectory. |

## Layout

```
npdl_elo/
  config.py     paths, endpoints, parli event classification
  fetch.py      cached rate-limited HTTP
  discover.py   which tournaments the NPDL recognises, all seasons
  ingest.py     tournament JSON -> normalised matches
  identity.py   speaker id -> debater name
  speaks.py     speaker points: cleaning, tournament + judge normalisation
  db.py         SQLite schema
  ratings.py    Elo and Glicko-2 engines
  evaluate.py   forward-chaining accuracy and hyperparameter search
  report.py     leaderboards and profiles
  cli.py        command line interface
tests/          102 tests over ingest, ratings, identity, speaks and metrics
```

## Caveats

- Coverage is only as good as the NPDL's own calendar. Sanctioned tournaments
  whose calendar row has no Tabroom link cannot be resolved automatically and
  are skipped; they are listed in `data/tournaments.json` by absence.
- Tabroom person ids are assumed stable. A debater with two Tabroom accounts
  appears as two people; there is no reliable public signal to merge them.
- Ratings across divisions are comparable only to the extent that novice and
  open pools are connected by debaters who compete in both.
- A rating is a summary of results against the field a debater actually faced.
  Regional circuits that rarely cross over will be calibrated against each other
  more weakly than the numbers alone suggest.
