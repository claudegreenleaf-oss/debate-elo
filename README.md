# High-School Debate Elo

Elo (and Glicko-2) ratings for US high-school debate, built from tournament
results on [Tabroom](https://www.tabroom.com). Four formats are rated:
**parliamentary**, **Lincoln-Douglas**, **public forum** and **policy**.

Ratings are attached to **individual debaters**, not partnerships, and every
hyperparameter is fitted against out-of-sample predictive accuracy rather than
picked by hand.

```bash
pip install -r requirements.txt

python -m npdl_elo -v build      # discover, download and ingest (slow, once)
python -m npdl_elo tune          # fit the rating parameters to the data
python -m npdl_elo rank          # the leaderboard
python -m npdl_elo eval          # how accurate is it, really
```

Every command takes `--format {parli,ld,pf,policy}` and defaults to `parli`.
The four are rated as four **independent pools** that are never merged or
compared — see *Four formats* below for why, and for what that costs.

```bash
python -m npdl_elo --format ld rank      # the Lincoln-Douglas leaderboard
python -m npdl_elo --format policy eval
```

---

## Where the data comes from

**Which tournaments count, in parli.** The NPDL publishes its
sanctioned-tournament calendar as a Google Sheet embedded on
[parliamentarydebate.org](https://www.parliamentarydebate.org/tournament-calendar).
The workbook keeps **one tab per season**, so it is a multi-year record of what
the NPDL actually recognised — not just this year's list. That is supplemented
with the Tabroom circuit calendars the NPDL rankings run off (circuits 179 and
107), and then expanded backwards: for every tournament found, Tabroom's
`past.mhtml?webname=` page lists every prior edition of the same tournament
series. A candidate only survives if its data actually contains a
parliamentary event with recorded ballots.

**Which tournaments count, in the other three.** Nothing equivalent exists.
There is no single body that sanctions LD, PF or policy the way the NPDL
sanctions parli, so those formats have no published universe to inherit — which
left only one honest answer: take all of them.

**The sweep.** `python -m npdl_elo crawl` walks the entire Tabroom tournament-id
space, 1 to 41,000, and downloads every dump. That is the only way to be
*complete*: the calendar and circuit pages only ever show the current season,
and `past.mhtml` only expands series something else already found, so both can
widen a set but neither can define one. The sweep settles **32,745 tournaments
and 8,263 dead ids**, and after it the cache *is* the universe — every format
discovers by reading it, and back-expansion finds nothing new by construction.

It is also by far the most expensive thing here, so it is built to be paid once:

- **Misses are recorded, not just hits.** Roughly a fifth of the id space is
  private, deleted, or belongs to another activity, and a miss writes no file.
  Without `data/cache/misses.txt` every rerun would re-ask all 8,263 of them,
  and the project's promise that a rebuild costs no additional requests would
  quietly have become false. A *transport* failure is deliberately not recorded
  — that would bake a network blip into the cache permanently — so those ids
  stay unsettled and a later pass retries them.
- **Writes are atomic.** Dumps land via a temporary file and a rename, so an
  interrupted sweep can never leave a half-written tournament to be parsed later
  as though it were whole.

**A new season is the one case where "cached forever" is wrong.** A tournament
swept before it happened is cached as an empty dump, and the classification
manifest then remembers it as "no ballots". `python tools/refresh_season.py`
re-asks the dumps that had not finished at sweep time, the recent misses, and the
ids above the old ceiling, and drops every id it touched from the manifest so
`classify` reads them again. Skip that last part and the refreshed results are
on disk but invisible, which is how Harvard and Yale went missing from the first
2026-27 rebuild. Then `build --from-cache`, `publish`, `site`.

One dump carries every event at that tournament, so a single sweep serves all
four formats; `crawl` is format-independent for exactly that reason.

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

**Lincoln-Douglas needs none of that**, and gets better names because of it. LD
is debated one-on-one, so its entry label names a single person *in full* —
`entry_name = "Cameron Sanders"`, not `"Sanders & Liu"`. There is nothing to
disambiguate and no surname to reconstruct, so the label is taken at its word
wherever exactly one competitor is linked to the entry. That path also picks up
parli mavericks and the scattered one-person entries in PF and policy. The
result is that **100% of LD debaters are named unambiguously**, against parli's
long tail of `Liu/Chen?` pairs who never split.

---

## Four formats

Measured 2026-09-17, after `publish`, on the unscoped all-of-Tabroom sweep:

| format | tournaments | matches | debaters | name uncertain | seasons | per side |
| --- | ---: | ---: | ---: | ---: | --- | ---: |
| parliamentary | 1,076 | 96,554 | 22,250 | 2,950 | 2012–2026 | 2 |
| Lincoln-Douglas | 6,349 | 637,383 | 61,340 | **22** | 2012–2026 | 1 |
| public forum | 6,548 | 656,509 | 134,851 | 28,228 | 2012–2026 | 2 |
| policy | 4,545 | 292,648 | 60,367 | 8,357 | 2012–2026 | 2 |

**Read "tournaments" carefully: this table is unscoped.** `python -m npdl_elo
scope --apply` cuts parli to the 474 tournaments the NPDL rankings count
(58,911 matches, 13,673 debaters, seasons 2017-2025), and the numbers this table
carried before 2026-09 were that scoped set against a smaller sweep. LD, PF and
policy have no scope concept at all, because there is no equivalent published
list saying which of their tournaments count, so their rows are the whole sweep
and always were.

**"Name uncertain" is not "no name".** Only 7 debaters across all four formats
have no name material at all. The column counts real name strings that are not
confidently one identified person. LD's 22 against PF's 28,228 is the single
clearest measurement in this table, and the PF rows say why: they read
`Patil/Rahimzada? #46927 (Half)` and `Sheren (Bronx)`. A two-person entry code
is two surnames glued together, and when no roster splits it the two debaters
stay one unresolved pair; a one-person LD entry has nothing to split.

LD and PF each carry **many times more rated debates than parli does**, and all
three of the new formats reach back as far, because parli's back-expansion
through `past.mhtml` pulled in older editions of tournaments that ran those
formats too.

**They are four pools, not one.** Ratings are never merged or compared across
formats, and there is no cross-format leaderboard. The temptation is real —
about 10% of debaters appear in two formats, which looks like enough to fit a
conversion — but the crossover is small *and* selected: someone who debates both
LD and PF is not a random LD debater. Fitting a bridge on them would measure
who double-enters rather than who is better, and the README already records the
same trap in another guise, where discounting by posterior width turned out to
be discounting by attendance. Each format therefore gets its own database, its
own tuned parameters, its own leaderboards and its own scale, and the number
1750 means four different things.

**The engine needed almost nothing.** The rating was already built around
individuals rather than partnerships, so a one-person LD entry is not a special
case: `team_strength` of one rating is that rating, and the partner mechanisms
(`partner_alpha`, `mismatch_damp`, `partner_split`) are already no-ops at team
size one. LD simply has no partnership layer — 0 partnerships, 0 inseparable
pairs — rather than a disabled one. Speaker points needed nothing either: all
four formats mark on a 30-point scale with a median of 28, and because
normalisation z-scores *within each event*, policy's tighter spread (SD 0.97
against parli's 1.21) is absorbed with no rescaling.

**Sides are stored as `gov`/`opp` in every format.** That is parli's vocabulary,
kept because roughly 35 scripts under `tools/` read those columns and they are
the evidence behind findings this README cites. `gov` is side 1 throughout: Aff
in LD and policy, Pro in PF. Each database records its own display labels in a
`meta` table, and the exported bundle carries them under `format`, so nothing
downstream has to hardcode the mapping.

### The college circuits: classified, not rated

APDA and NPDA are college parliamentary debate. Both are recognised by the
classifier and neither is rated, and the split between those two facts is the
point.

**Why they are not rated: volume.** Tabroom holds 27 APDA tournaments (3,231
matches) and 58 NPDA (4,112), against 1,560 for high-school parli. Below roughly
a hundred tournaments a pool is too thin and too weakly connected for a rating
to carry meaning. APDA's case is worse than the raw count suggests: the circuit
runs [its own results system](https://results.apda.online) — ~1,099 tournaments
back to 2004 — and tabs on mit-tab rather than Tabroom, so what is reachable
here is a small *and non-random* slice rather than a small league. That system
publishes tournament placings and speaker awards but **no round-by-round
results**, so it cannot substitute: this project's unit of record is the match,
and 1,099 tournaments of placings do not replace 27 of rounds.

**Why they are still classified: it is what keeps college out of parli.** `npda`
was a positive *parli* match from the first commit — NPDA is the National
Parliamentary Debate *Association*, the college body, against NPDL the
high-school league. Recognising it as its own circuit is what moves 1,790 college
rounds at Rice, Western Washington and Mercer out of the high-school pool.
Deleting these two entries to "drop" the formats would silently put them back,
so they live on in `config.FORMATS` with `rated: False`. They can still be built
and inspected through `--format`, which keeps the volume judgement above
re-measurable rather than asserted; `config.RATED_FORMATS` is what ships.

### What sweeping all of Tabroom drags in

The id space is not a list of US high-school debate tournaments. It is every
tournament Tabroom has ever hosted, and two populations in it have to be kept
out rather than rated.

**College debate, which shares this project's vocabulary.** NPDA is the National
Parliamentary Debate *Association* — the college body — against NPDL, the
high-school league. CEDA is college policy, NFA-LD college LD, IPDA and NPTE
college too. An `npda` event has been a positive parli match since the first
commit, and stayed harmless only because the NPDL calendar never pointed at a
college tournament. Pointed at all of Tabroom it stops being harmless: those
debaters would carry ratings on the same scale as high-schoolers they will never
face. Rejection is judged on the **whole tournament**, not per event, because a
college tournament gives itself away through its other events — a room running
"Open" beside "CEDA Open" is college policy however it is labelled — and
admitting half a college tournament is worse than admitting none.

The obvious way to write that rule is wrong, and was written wrong first: a
large share of the best high-school tournaments are *hosted at* universities and
carry their names. Matching the bare word "college" threw out the Vassar College
Invitational, the Harvard College Debating Union Season Opener and the Jean Ward
Invitational at Lewis Clark College — all high-school tournaments already in the
parli dataset. The rule now matches college *organisations* only, and is checked
against the 399 known-good NPDL tournaments, where it rejects none.

**Everything outside the US.** Tabroom hosts GB, CN, CA, IE, PH, MY, AU and NL
tournaments whose circuits never meet the US ones, so their debaters are
unrateable against the rest of the field. Filtered on the dump's own `country`.

### Same name, never met — an inference that does not survive the scale

`identity.merge_duplicate_accounts` fuses two ids carrying the same full name
that never appeared at one tournament, reading them as one person who changed
accounts or transferred schools. Inside a single regional league that is strong
evidence: any two debaters plausibly *could* have met, so never meeting means
something.

Across all of Tabroom it means almost nothing. Two different students called
Michael Chen in California and New York have never shared a tournament either,
and never will. The rule now additionally requires the two ids to have competed
in a **shared state**.

That costs the genuine cross-country transfer, who stays split. It is the right
way to be wrong: a false merge fuses two real careers and corrupts both ratings
permanently, while a missed merge leaves two thin records that are each
individually correct. It is the same asymmetry that already stops the code
merging two debaters who once shared a tournament, and the same reasoning that
left 119 same-name parli debaters unmerged on purpose. The count the guard
blocks is logged on every build, so the evidence for keeping it is re-measured
rather than asserted.

### Two bugs this uncovered

Both predate the multi-format work and both affected parli:

- **Grade-prefixed event names were dropped entirely.** Some tournaments name an
  event `"10Parliamentary Debate"`. The format patterns anchor on a word
  boundary, and there is none between the `0` and the `P`, so the event matched
  nothing and was silently discarded. Stripping the prefix recovers 9 parli
  events, plus around 19 across the other three formats. No event that
  previously classified as parli stopped doing so — the new classifier is a
  strict superset, checked event-by-event across all 806 cached tournaments.
- **A four-person entry crashed the rating engine.** Tabroom links debaters to
  entries through their speaker-point rows, so a partnership that substituted a
  member mid-tournament arrives as a three- or four-person entry. The hot loop
  indexes a fixed-length table of all-ones credit vectors by team size, and that
  table stopped at three — which was enough for parli, whose largest entry is
  three, and raised `IndexError` on policy's six four-person entries.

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

| system | log loss | accuracy | where it is used |
| --- | --- | --- | --- |
| experience-gated hybrid | **0.6188** | 66.13% | head-to-head calculator |
| prediction engine (gradient boosting) | 0.6224 | 65.84% | inside the hybrid |
| Elo, elaborate | 0.6244 | 65.74% | inside the hybrid |
| **Elo, as shipped (`data/elo_params.json`)** | **0.6335** | **64.2%** | **every displayed rating and ranking** |
| Whole-History Rating | 0.6417 | 63.23% | built, measured, not shipped |
| Bradley-Terry, static | 0.6421 | 63.01% | — |
| Glicko-2 | 0.6545 | 61.50% | shown for its confidence band |
| TrueSkill | 0.7531 | 60.99% | — |
| OpenSkill (Plackett-Luce / Bradley-Terry) | 0.7551 | 62.43% | — |

The shipped row was re-measured in September 2026 by forward-chaining on the test
era from 2025-01-26 (16,313 matches): log loss 0.6335, Brier 0.2058, accuracy
64.2%, expected calibration error 0.018, slightly underconfident and mostly in
debut matches. One caveat on that row: the rating-linked K damping and `k_init`
were swept on the same era before it was frozen, so it is not a fully untouched
test and the figure is mildly optimistic. The first three rows are from the
2026-05-30 database; the lower rows are earlier figures on the previous snapshot
and are not exactly comparable.

All scored on the identical held-out subset. TrueSkill and OpenSkill rank
competently but are wildly overconfident on their defaults, which are tuned for
matchmaking in games with a far wider skill spread than debate.

### Two models, two jobs — and the split is deliberate

A **rating** must be one interpretable number that people read, argue about, and
recognise themselves in. A **prediction** has no such duty and can use anything that
correlates. Those are different jobs and this project now runs a different model for
each, rather than one compromise:

| job | model | where it appears |
|---|---|---|
| **rate and rank** | the tuned Elo in `data/elo_params.json` | every rating, leaderboard, profile and title on the site |
| **predict** | experience-gated hybrid over a gradient-boosted engine | the head-to-head calculator only |

**The displayed rating is the tuned Elo, and this is what it contains.** An earlier
version of this section described a "simplified Elo, five parameters"; that model
(`data/elo_params_simple.json`) was measured and is not the one that ships. The
rating every reader sees is `data/elo_params.json`, fitted for parli by `tune`:

- **K schedule:** K starts at 110 and decays toward 16 with a time constant of 90
  rounds, so a thirty-round debater still updates at about K 80.
- **Rating-linked damping:** above 1550 K is divided by `1 + (rating - 1550) / 250`,
  so a strong debater's rating moves slowly at the top. This is the one term that
  shapes the leaderboard: it was fitted on held-out data and improved log loss
  (0.63553 to 0.63423), and it compressed the top of the scale, which is why the
  all-time peak is 2056 and not the 2255 an older version of this file quoted.
- **Season carry 0.85:** a rating is pulled 15% of the way back to the mean over a
  summer.
- **Hierarchical prior (`prior_kappa` 20):** a debut rating starts from their
  school's running mean rather than from 1500, weighted as 20 rounds of evidence.
- **Partner attribution (`partner_alpha` 0.8):** a team is not the plain mean of its
  members; the stronger partner carries more of the team rating.
- **Mismatch damping 2, motion shrink 25, panel exponent 0.25, elimination weight
  1.25, field exponent 0.15, side advantage -10:** a lopsided pairing moves ratings
  less, a round's motion effect is shrunk toward zero, a 3-0 counts more than a 2-1
  but not three times as much, elimination rounds count a quarter more, a deep field
  counts a little more, and Opposition wins slightly more often than Government.

Speaker points are not fused into the update (`speak_gamma` 0). It costs about
0.011 nats against the fully elaborate configuration inside the head-to-head model.

The head-to-head calculator has no such constraint. Nobody reads a prediction as a
verdict on their career, so it uses everything: speaker-point features, panel and
field weighting, partner-mismatch damping, the speaks fusion, and the gradient
boosting engine blended in by how much evidence exists about the least-established
debater in the round.

**A batch model was built for the leaderboards and rejected.** A time-dynamic
Bradley-Terry fit with a real posterior, a conformally calibrated lower bound and
era-drift bands is in `npdl_elo/rankmodel.py`, and on the metrics it beat the online
rating at its own job — given a fair test (hide rounds at random, ask each model what
it believed on the date of the hidden round) it won on log loss 0.62913 to 0.63177
and accuracy 64.90% to 64.25%. The published forward-chaining comparison that had
retired it, WHR 0.6417 against Elo 0.6304, was the wrong test: forward chaining asks
a retrospective estimator to throw away the future, which is the one thing it exists
not to do.

Its lists were still rejected, on inspection, and that gate outranks the metrics
here. It is switched off rather than deleted, because the measurements are the
evidence for why and a measurement that cannot be re-run stops being evidence.

The engine's advantage over the rating is concentrated exactly where the rating is
weakest:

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

Collected, cleaned and reported as their own dataset, **and fed into the
ratings**. `python -m npdl_elo speaks`.

> This page used to say speaks were *"never fed into the ratings"*. That sentence
> is left here rather than quietly deleted, because it was true when written and
> is now false, and anyone who read it deserves to know it changed. Where they
> enter, and why, is below.

Where they enter now depends on which model, and the split is the whole point:

| model | speaks? |
|---|---|
| the **displayed rating** (the shipped Elo) | **no.** Not in the forecast, not in the update, not in the margin. The published number is built from ballots alone. |
| the **head-to-head calculator** | **yes** — prior-tournament and prior-career speaker form as engine features, the speaker-point margin in the update, and the speaks fusion on the elaborate rating it uses internally |

So the original sentence is true again *of the number on the page*, and false of the
prediction tool. Both halves matter: a debater looking themselves up is seeing a
rating that speaker points never touched, and anyone running a head-to-head is
getting a forecast that uses them.

Speaker points are the only *per-individual* signal in a 2v2 sport — a team result
gives one bit for two people — which is why they are worth this much care. It is
also why they were tested hard rather than assumed:

**`partner_split` is off, and that is now a measured result rather than a prior
belief.** It moves rating between partners according to which of them out-scored the
other. Re-tested under an elite-weighted arbiter built specifically to see effects
that global log loss cannot, it made things worse at *every* setting — elite-vs-elite
loss up by +0.0006 to +0.0121, ordering AUC down — which is exactly what the original
reasoning predicted. Parli has a first and a second speaker, the first speech is
largely scripted and easier to score well in, partnerships almost never swap those
roles, and Tabroom records speech position nowhere. So the speaks *difference between
two partners* is mostly a role artefact, and charging it to skill is a trap.

**`mismatch_damp` and `partner_alpha` went the other way**, and they are live in the
head-to-head model: turning them on improved the elite-vs-elite loss by −0.00354
(z = −5.5), the ordering AUC, the global log loss *and* the calibration
simultaneously. They had been sitting at zero for years because global log loss
could not see them.

**Leakage is guarded by a test, not by care.** A round's speaker points are awarded
in that round, so using them to forecast it would show up as a suspiciously good log
loss and nothing else. `tests/test_leakage.py` perturbs one round's speaks and
asserts that round's forecast is bit-identical while *later* forecasts do move — the
second half matters, because a test that only checked the first would pass just as
happily if the whole mechanism were deleted. It was verified by injecting a real
leak into the engine and confirming it failed (forecast moved 0.513 → 0.9998) before
being trusted.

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

## Asking it questions

```bash
python -m npdl_elo ask "best winrate in 2019 of a partnership"
python -m npdl_elo ask "vesta thomas MLK round 3 opponents"
python -m npdl_elo ask            # interactive prompt
```

The parser reads a vocabulary **discovered from the schema**, so "winrate", "win pct" and
"record" all reach `win_pct` without being enumerated, and a new column becomes askable
the moment it exists. Ambiguity is resolved by consequence rather than by prominence:
"MLK" is seven tournaments and "Tim Zhu" is both a debater and a judge, so candidate
readings are executed and scored by whether they used what the question named.

Measured on 782 questions and 3,175 labelled slots, templates split so none appears in
both train and test: **95.9% held-out slot accuracy**. Every answer carries the plan that
produced it, because a wrong filter looks exactly like a right one.

No embedding model ships. Five were tested; the best gained +1.47 points against the
buggy parser and −0.09 against the fixed one — it was compensating for bugs worth about
+7 points. `docs/HANDOFF.md` has the full account.

## Commands

`--format {parli,ld,pf,policy}` goes before the command and applies to all of
them, defaulting to `parli`. It redirects the database, the tuned parameters and
the reports together, so a whole pipeline runs against one format:

```bash
for f in parli ld pf policy; do
  python -m npdl_elo --format $f build
  python -m npdl_elo --format $f tune
  python -m npdl_elo --format $f publish
done
```

| Command | What it does |
| --- | --- |
| `crawl` | Sweep the whole Tabroom id space and download every tournament dump. Format-independent — one sweep serves all four. Resumable and idempotent: both hits and misses are cached, so a second run costs nothing. `--start/--stop` for a range. |
| `build` | Discover and ingest one format from the cache. Parli defaults to the NPDL calendar as its universe; `--from-cache` gives it the whole sweep instead, and the other three always use the sweep. `--no-expand` skips back-expansion, which is redundant after a full sweep. |
| `stats` | Dataset summary by season and division. |
| `tune` | Random search over Elo hyperparameters against out-of-sample log loss; saves the winner to that format's `elo_params.json`. |
| `eval` | Accuracy and calibration of the saved parameters on the held-out era, plus an Elo vs Glicko-2 comparison. |
| `rank` | Debater leaderboard. `--season 2025`, `--division novice`, `--min-games N`. |
| `teams` | Partnership leaderboard. Empty for LD, which has no partnerships. |
| `speaks` | Speaker-point dataset with tournament + judge normalisation, and a data-quality audit. |
| `profile <name or id>` | One debater's record, partners and rating trajectory. |
| `publish` | Clean the raw ingest and materialise every published table and view. |
| `scope` | Restrict the data to the tournaments the NPDL rankings counted. **Parli only** — it is defined by the NPDL's own workbooks, and refuses any other format rather than matching nothing and deleting everything. |
| `ask "<question>"` | Answer a question in English. Omit the question for a prompt. |

## Layout

Parli keeps the original artefact paths — `data/npdl.sqlite`, `reports/`,
`data/elo_params.json` — because the scripts under `tools/` hardcode them and
are the evidence behind findings cited here. The other three sit beside it:

```
data/
  cache/                 shared by all four; one dump holds every format
  npdl.sqlite            parli
  elo_params.json        parli
  ld/ld.sqlite           ld/elo_params.json, ld/bundle.json, ...
  pf/pf.sqlite           pf/...
  policy/policy.sqlite   policy/...
reports/                 parli;  reports/ld/, reports/pf/, reports/policy/
```

```
npdl_elo/
  config.py     paths, endpoints, the format registry and event classification
  fetch.py      cached rate-limited HTTP
  discover.py   which tournaments count: NPDL calendar (parli) or cache (rest)
  ingest.py     tournament JSON -> normalised matches
  identity.py   speaker id -> debater name
  speaks.py     speaker points: cleaning, tournament + judge normalisation
  optout.py     data/optout.txt removal requests, honoured at publish time
  db.py         SQLite schema
  ratings.py    Elo and Glicko-2 engines
  evaluate.py   forward-chaining accuracy and hyperparameter search
  search.py     the search index: folding, aliases, acronyms, prominence
  vocab.py      question vocabulary, discovered from the schema
  ask.py        natural-language questions -> a plan -> an answer
  # built, measured, NOT shipped - kept so the findings stay re-runnable
  whr.py        batch whole-history rating, with a posterior
  rankmodel.py  peak posterior skill and the fields it would publish
  elite.py      the elite-weighted arbiter and the ranking-quality metrics
  conformal.py  calibrated lower bounds on peak skill
  report.py     leaderboards and profiles
  cli.py        command line interface
tests/          318 tests over ingest, ratings, identity, speaks, metrics,
                speaks leakage, search, the question parser, and format
                classification / per-format isolation / one-person entries
docs/HANDOFF.md orientation for a new contributor: what ships, what was
                built and rejected, and which constants are load-bearing
```

## What the leaderboards rank

The all-time list is ordered by **peak rating**, with one gate: a career under 30
rounds is listed as provisional and not numbered, and a peak still at the 1500 floor
is not numbered either. Equal peaks (to a tenth of a point) share a rank. Without the
gate 34 of the top 100 had under 50 rounds and a 7-round career sat at #89; the
NPDL's own lists agree with the gated peak order far better. A season list is ordered
by the conservative bound `rank_stat` (Glicko-2 less three deviations on that
season's evidence), because a single season is short enough that its peak is mostly
noise. There is no posterior and no drift correction in either ordering.

**The peak is a corrected peak.** It used to be the running maximum of the
instantaneous rating, and a running maximum never comes back down, so it kept every
high draw of noise permanently. Measured against a smoothed batch fit, the overshoot
was **72–87 rating points at every experience level** — flat in experience, which is
the signature of selection on noise rather than of anyone peaking and declining. So
`peak_elo` sat about 80 points above what it claimed to measure, for everybody.
`EloParams.peak_window` now averages the last eight rounds before a rating may set a
peak, which brings the overshoot among the elite to +1.6. The peak is never lifted to
the final rating afterwards (it was, until September 2026, which handed a debater
who stopped while hot their last round's noise back), so a debater still improving
can sit above their own peak, and the site says so rather than hiding it.

Because that moved the scale — and because the rating-linked K damping compressed the
top of it — **the title cutoffs moved with it**, re-derived to preserve the original
populations exactly (GM 318 holders, IM 217, FM 516, CM 955, ATGM 15). Nobody loses a
title to a measurement fix. `tools/peak_window.py` recomputes them if the engine
changes again.

### What was tried, and what it cost

Considerable machinery was built for the leaderboards before the simple version was
chosen: an elite-weighted arbiter that can see effects global log loss cannot, a
batch time-dynamic Bradley-Terry model with a real posterior, a conformally
calibrated lower bound with measured coverage, cross-era drift bands from a cluster
bootstrap, and a five-rung ablation ladder. All of it measured better than what
ships. None of it survived looking at the resulting lists.

That is not wasted and it is not hidden — `reports/` carries every number, the
modules still run, and the findings that outlived the models are in the caveats
below. The ones worth knowing:

- **The elite ordering is barely reproducible in any model.** Split-half rank
  correlation over the top 100 runs from +0.02 to +0.25 against a possible 1.0. The
  original complaint that the top of the list is suspect is correct, and no model
  tried here fixes it.
- **A discount by posterior width is a discount by attendance.** Pushed hard enough
  to make rankings reproducible, it correlates +0.93 with round count while
  predictive accuracy collapses — it stops ranking skill and starts ranking who
  showed up. That trap is why the shipped list has no uncertainty term in it.
- **The prediction engine has always been overconfident** (worst calibration bucket
  1.36–1.38×). The elaborate rating was masking it in the blend. This is why the
  head-to-head model, not the displayed rating, is where the elaborate machinery
  lives — and it is a known open issue there, recorded below.

Full working: `reports/ablation.json`, `simple_elo.json`, `rank_bakeoff.json`,
`conformal_peak.json`, `lcb_sweep.json`, `drift.json`, `linkage.json`,
`elite_vs_npdl.json`, `peak_window.json`.

## Caveats

- **In parli**, coverage is only as good as the NPDL's own calendar. Sanctioned
  tournaments whose calendar row has no Tabroom link cannot be resolved
  automatically and are skipped; they are listed in `data/tournaments.json` by
  absence.
- **In LD, PF and policy, coverage is everything Tabroom will serve — which is
  not the same as everything that happened.** The sweep settles the entire id
  space, so the selection bias that came from inheriting parli's tournament list
  is gone. What remains is Tabroom's own coverage: a tournament that never used
  Tabroom, or ran on it privately, is invisible here and there is no public
  signal that it existed. That bites hardest in the earliest seasons and in
  regions that adopted Tabroom late, so a debater's record is only as complete
  as their circuit's tooling was at the time.
- **These four pools are not one league.** Parli's ratings describe a league
  whose members mostly play each other. LD, PF and policy at national scale are
  thousands of tournaments across every state, and a rating is only as
  meaningful as the field it was earned against — two debaters on opposite sides
  of the country connected through a long chain of intermediaries are placed far
  more loosely than their numbers suggest. The per-region uncertainty measured
  for parli in `reports/linkage.json` has not been re-measured at this scale and
  should be assumed larger.
- Tabroom person ids are assumed stable. A debater with two Tabroom accounts
  appears as two people; there is no reliable public signal to merge them.
- Ratings across divisions are comparable only to the extent that novice and
  open pools are connected by debaters who compete in both.
- A rating is a summary of results against the field a debater actually faced.
  Regional circuits that rarely cross over will be calibrated against each other
  more weakly than the numbers alone suggest — **but this has now been measured,
  and cross-over density is not the thing that matters.** What decides how firmly a
  region's scale is pinned is its *size*: the correlation between a region's
  bootstrap uncertainty and the share of its debaters with 10+ cross-region rounds
  is +0.015, i.e. nothing. CA1 has the weakest anchoring of any region (14% of its
  debaters cross over) and is the most firmly placed of all, at ±5.1 points, because
  it holds 3,562 debaters; Florida has similar anchoring and ±43.1 on 25. Cross-over
  density per region pair is in `reports/linkage.json`.
- The earliest and latest eras are **not** directly comparable. Zero debaters have
  10+ rounds in both 2017 and 2025 and exactly one appears in both at all, so the
  scale between them is transported through a chain of eight season hops. Every
  individual hop is dense (443–1177 shared debaters), and the accumulated
  uncertainty is measured rather than assumed: ±13.5 rating points at 2017 against
  ±6.4 at 2025, compounding at +0.66 points per hop. It ships as `drift_band` and is
  deliberately excluded from any ranking statistic.
