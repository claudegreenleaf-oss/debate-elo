---
name: reading-tabroom-perl
description: Read Tabroom's Perl/Mason source faithfully and port it without the transcription errors this project keeps hitting. Use when reading any .mas or .pm file under scratchpad/tabroom/, porting engine behaviour into tabsim.py, or building an oracle/diff against real Perl.
---

# Reading Tabroom's Perl faithfully

Tabroom is 2009-era Perl under HTML::Mason. Every transcription defect this project
has hit falls into one of the classes below, and each cost real time. Check against
this list before concluding a port is correct — or that a component is broken.

**The source of truth is `scratchpad/tabroom/`, pinned at `e3f3cd9`.** Spec line
numbers in `docs/tabroom-pairing.md` match that commit and nothing else.

## Prefer extract-and-run over translate

The highest-value instrument on this project is `build_pdfuzz.py`, which **extracts**
Perl subs into a standalone runnable Perl script rather than translating them. A
transcription cannot mistranslate what it never rewrites.

When you need ground truth, reach for the rig (`/home/nvcell/rig/` on a6000-box)
before you reach for reasoning about what the Perl does. Exact diffs against real
Perl have found a real defect **every single time** they have been wired; corpus
statistics correctly eliminated eight hypotheses and could not see the ninth.

If you must hand-port, port a whole block at a clean seam. Hand-picking hunks out of
a diff is how four separate merges silently lost work.

## Perl semantics that bite

**`keys %hash` is randomised per process.** Any tie resolved by hash iteration order
is unreproducible in principle. `pair_debate.mas:881`/`:896` pick "school with most
teams" with a strict `>` — ties fall to hash order, in the *main* path. `:1748` sorts
with no secondary key. Do not model these as deterministic; measure the noise floor
instead.

**`not defined` is not falsiness.** An absence predicate against a dump that
materialises defaults is untrustworthy: the DB row is missing, the dump has `0`.
Check whether the guarded field is ever `delete`d — if it is only ever assigned,
a `not defined` guard is permanently false. `pair_debate.mas:1622-1629` is exactly
this, and the "same-side fall-through" it appears to offer does not exist.

**Sentinels are not answers.** `-999`, `0` and `-1` are control values. When a diff
reports `PERL -> -999`, the instrument failed; it did not observe a disagreement.
Assert both sides of any comparison are legal entries before counting a divergence.

**Display values are not ordering values.** `order_entries.mas:3995-4007` normalises
and rounds `tbs` **after** the sort. `:4009-4013` rounds `tiebreak` to .01
unconditionally. Ordering consumes the **raw integer**. Rounding in the engine to
match a published number manufactures ties the ordering does not have — measured,
that collapsed `OSdPm` from 71.4% to 12.6%. Round at *comparison* time only.

**Two accumulators, two denominators.** `:2582-2586` divides by `$count`;
`:2591` re-derives over `($count - $averages)`. Collapsing them into one block is
wrong even though it usually agrees.

**Which vector does the consumer read?** `seed_order()` returns the *final place* map;
`order_entries.mas:1160-1173` consumes the *seed_skip* ranking. Feeding the wrong one
into a comparison reported `OSd` at 21.2% when it is 71.9%.

## Mason-specific

`.mas` files are templates, not modules — `<%init>`, `<%args>`, `%`-prefixed lines and
`$m->comp` calls. Component dispatch is data, not a static call graph: read
`panel_master.mhtml:974-989` before assuming which engine runs. Everything non-prelim,
**including highlow and highhigh**, goes to `pair_debate.mas`.

`pair_powered.mas` is disaster-mode only; its primary call site is commented out.
**It has misled five separate pieces of work on this project.** The only legitimate
reason to read it is the `:719-736` fallback path.

## Do not invent bounds

The port carries `guard < 4 * (hibracket + 2)` in an outer loop. **That is not in the
source.** It was added as an infinite-loop guard, and it means the port returns a
truncated result where the real engine loops. A faithful transcription *hangs* on at
least one real case — and that hang is information: `:719-736` kicks a failed pairing
to disaster mode, so a round that hangs is probably a round Tabroom paired with a
different engine.

If you add a bound the source does not have, comment it as a deliberate deviation at
the site. Do not describe it as "tighter".

## Validating a port

- **Count branch executions, not outcomes.** A guard that never fires produces zero
  violations, which is indistinguishable from a guard that holds. Report execution
  counts for every conditional you claim to have validated.
- **Capture inputs, never re-derive them.** Re-deriving `sidedue` misses the
  side-evening pass at `:220-266` and cascades — side is a hard constraint, so two
  wrong entries broke 154 of 156 rooms in one case. Use a spy on the real call.
- **Round-trip any hand-off corpus** against the engine that produced it before it
  leaves your workdir.
- **Report the random baseline** next to any accuracy number. A metric that can score
  below chance is a metric that can be silently broken.

## Before concluding a component is broken

Audit the instrument that says so. Five instrument bugs on this project, **all of
which made a working component look broken**: published values are truncated and
cannot see sub-unit error; the value oracle held display values; harnesses fed the
wrong seed vector; a scorer credited ties as zero; an oracle reported its own failure
as the subject's answer.

A hypothesis rejected by measurement is only as good as the instrument that rejected
it. One "settled negative" here was worth +899 rooms when re-run.
