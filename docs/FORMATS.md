# Formats, caselists and topic skew

The plan and the data findings for wave-2 rows 2.20 to 2.23. The mission, in the
owner's words: "do policy, LD, and PF debate formats and integrate with
opencaselist to show what people are running round by round, and line up the
dates to decide which topics are skewed (because there are month-long topics or
longer in some cases)."

Three questions sit behind that sentence, and they want different work.

1. **Are the other three formats actually shipped?** The engine already builds
   them. Whether they carry the same cleaning as parli, and whether the site can
   be built for them at all, was never checked.
2. **What was run in each round?** Tabroom records who won; it does not record
   what was argued. The opencaselist wiki does, in the round reports teams
   disclose, and this project already mirrors that wiki for evidence search.
3. **Which topics are skewed?** A season-long policy resolution averages its
   imbalance away. A one-month PF topic does not. Attributing every round to a
   topic by DATE is what makes the two comparable.

## 1. What already exists

`npdl_elo/config.py` carries a `FORMATS` table of six entries: four rated high
school formats (parli, ld, pf, policy) and two classified but unrated college
circuits (apda, npda). `--format` redirects the database, the parameters and the
reports:

| format | database | reports |
| --- | --- | --- |
| parli | `data/npdl.sqlite` | `reports/` |
| ld, pf, policy, apda, npda | `data/<f>/<f>.sqlite` | `reports/<f>/` |

The HTTP cache is deliberately shared: one `data/cache/tourn_<id>.json.gz`
carries every event at that tournament, so all four formats read the same dumps.

Sides are stored as `gov_entry`/`opp_entry` in every format because roughly 35
scripts under `tools/` read those columns. `gov` is side 1 throughout: Aff in LD
and policy, Pro in PF, Government in parli. The display labels live in each
database's `meta` table and in the bundle under `format`.

### Rebuild, 2026-09-17

All three non-parli formats rebuild from the shared cache in about ninety
seconds each (`--from-cache --no-expand --shards 32`). Pre-clean, before
`publish` runs the hygiene rules:

| format | tournaments | matches | debaters |
| --- | ---: | ---: | ---: |
| ld | 8,412 | 668,416 | 71,501 |
| pf | 8,970 | 689,943 | 155,344 |
| policy | 6,785 | 351,945 | 79,369 |

Those are raw sweep totals, not results. The season range pre-clean runs from
"14" to "2999", which is exactly the junk the cleaning phase exists to remove.
The four-format table in `README.md` was measured in August against a smaller
sweep and is stale for every format including parli; the corrected table is
produced by package A and lands in `README.md` there, not here.

## 2. Where the dates are

Topic attribution needs a date per ROUND, not per tournament, because a
tournament can straddle a topic boundary.

- `rounds.start_time` is a `"YYYY-MM-DD HH:MM:SS"` string and is present for
  95,863 of 96,554 parli matches (99.3 percent).
- `tournaments.start` is present for every tournament and is the fallback.

One trap, resolved in `npdl_elo/topics.py`: those timestamps appear to be UTC
rather than local, so a Friday-evening round on the US west coast carries the
next day's UTC date. At a month boundary that moves a handful of rounds to the
wrong topic. The module states which reading it uses, and the boundary case is
tested either way.

## 3. The packages

| package | what | files |
| --- | --- | --- |
| A `formats-1` | `--format` aware `site` build writing `site/dist-<f>/`; hygiene parity for ld, pf, policy; per-format counts and top 25 in the report | `npdl_elo/cli.py`, `site/build.py`, `site/build_data.js`, `npdl_elo/report.py`, `tests/test_formats.py` |
| B `formats-2` | opencaselist round downloader, `caselist.sqlite`, and a matcher from caselist rounds to Tabroom matches | `npdl_elo/caselist.py`, `tools/fetch_caselist_rounds.py`, `tests/test_caselist.py` |
| C `formats-3` | topic calendar, attribution, skew analysis, `bundle-topics.js` | `npdl_elo/topics.py`, `npdl_elo/bundle.py`, `npdl_elo/enrich.py`, `tools/topic_skew.py`, `tests/test_topics.py` |
| D `formats-4` | independent re-derivation of the per-topic counts with different SQL, and a diff | `tools/verify_topics.py` |

File ownership is disjoint. `site/README.md`, `README.md` and `docs/` are the
orchestrator's; packages report patch text rather than editing them.

## 4. Rules that apply to all of it

- The opencaselist mirror at `~/debate-search` on a6000-box is READ ONLY.
  Anything fetched from the caselist API goes to `~/debate-search-rounds/`.
- The caselist API (`api.opencaselist.com/v1`) is rate limited to ten requests
  per minute, hard, and the downloader is resumable. The stored token expires
  about every two weeks; an expired token stops the fetch and is reported, never
  worked around with a password login.
- Skew is measured against the rating-expected aff rate, not against 50 percent.
  Raw side imbalance mostly measures who drew which side, which the pairing
  algorithm already balances; the residual after the ratings are accounted for
  is the part that belongs to the topic.
- With roughly fifty topics per format, some will clear a 95 percent interval by
  chance. The expected false-positive count is reported beside the list.

## 5. What it found

**Every wave-1 cleaning rule already fires on all three formats.** Measured, not
assumed. The only rule reading zero is `non_format_events_removed`, and that is
because `discover.py` excludes those events at ingest, verified against a
pre-clean `ld.sqlite.built`. Published counts are in `README.md`.

**The caselist needed no fetching.** The mirror already held 564,492 disclosed
rounds, 484,218 of them with a report. The API was unreachable anyway: the
stored credential is a username and password rather than a token, and the one
cached token expired on 2026-08-08. `data/caselist.sqlite` is 339 MB, and the
matcher links 45.7 percent of LD rounds, 49.0 of PF and 30.2 of policy onto
Tabroom matches, with side disagreement at 2.1 to 2.5 percent. A join onto wrong
rows would disagree about half the time, so that number is the evidence the
match is real.

**Tabroom's timestamps are UTC.** A Friday-evening Pacific round is stored under
Saturday, and at a month boundary that files it under the wrong topic.
`data/cache/tourn_timezones.json` carries every tournament's own timezone, and
the date is resolved locally before attribution. Attribution then reaches 99.5
percent for LD, 99.6 for PF and 100 for policy.

**Measuring skew against the ratings found a defect in the ratings.** LD's
shipped `side_adv` of -10 makes the engine predict a 0.4864 aff rate against an
observed 0.5059. That two-point bias showed up as the same false skew on every
LD topic, and would have been published as 39 significantly skewed topics. It is
not a topics bug: it is in every LD win probability the engine produces. The
analysis recalibrates for itself and says so in `meta.calibration`; the
underlying parameters still want a retune, which is roadmap row 2.24.

## 6. Status

See `docs/ROADMAP.md` rows 2.20 to 2.24.
