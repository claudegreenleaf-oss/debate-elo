"""A port of Tabroom's seeding and powermatch pairing, for prediction.

Reverse-engineered from the legacy Tabroom source at commit e3f3cd9; every rule
here is cited to file:line in docs/tabroom-pairing.md. The point of the port is
to be *faithful*, not good: where Tabroom is greedy, quantised or arbitrary,
this reproduces that exactly, because a better answer is a wrong answer.

Two layers:

  seeding  - results -> tiebreak values -> seed order.  Validated against the
             seed result sets Tabroom itself published, which is the only
             ground truth available for the intermediate rounds pairing needs.
  pairing  - seeds -> opponent scores -> greedy matching, mirroring
             pair_powered.mas.

Public dumps strip round and event settings, so every *(setting)* in the spec
is assumed at its Tabroom default; `Settings` carries the ones that matter.
"""

from collections import defaultdict
from dataclasses import dataclass, field
import datetime
import re
import os as _os

# PRDEBUG=1 makes pair_round_debate return its internal entry_by_id / opponent /
# preclusion tables in the stats dict, for diagnostics that need to see what the
# engine believed rather than only what it emitted. Off by default; the tables
# are the live objects, so a reader must not mutate them.
_PRDEBUG = bool(_os.environ.get("PRDEBUG"))
# BYEPREC_LOOSE=1 restores the bye preclusion to State.byes (byes + unscored
# forfeits) so the strict/loose pair can be measured from one binary.
_BYEPREC_LOOSE = bool(_os.environ.get("BYEPREC_LOOSE"))
# How many pair_core calls exited the bracket walk on the INVENTED iteration
# bound rather than on the source's own condition. See the deviation note at the
# `guard` site. A nonzero count means those results are truncated, not paired.
pair_core_guard_hits = [0]
# How many rounds real Tabroom would have REFUSED to pair -- `pair_debate.mas`
# `:360-366`, min_possible_opponents == 0 -> disaster mode. See the site.
pair_core_bail_cases = [0]
# pair_debate.mas:1483-1492 sorts the bracket by SOP then `seed` and NOTHING
# ELSE, so an entry pair tied on both falls through to `keys(%bracket)` -- Perl
# hash order, i.e. genuinely nondeterministic. This port appends the entry id as
# a third key, which is an INVENTED determinism, not a transcription. These
# counters measure how much of the fold rides on it:
#   [entries in a (SOP,seed) tie, entries sorted, brackets with >=1 such tie,
#    brackets]
pair_core_sort_ties = [0, 0, 0, 0]
# side_locked detector. `no_side_constraints` and `sidelock_against` are event /
# round settings, stripped from every public dump, and both override the
# `round->name % 2` default at pair_debate.mas:79 -- so side lock is NOT
# readable and has to be inferred from prior rounds' side behaviour.
_SL_OFF = bool(_os.environ.get("SL_OFF"))
_SL_THRESH = float(_os.environ.get("SL_THRESH", "0.75"))
_SL_MIN = int(_os.environ.get("SL_MIN", "10"))
# [even-or-odd rounds paired, rounds where the detector had enough data,
#  even rounds the detector called FREE]
_sl_detector = [0, 0, 0]


# --------------------------------------------------------------------------
# results
# --------------------------------------------------------------------------

def tourn_epoch(dump):
    """The epoch driving the coinflip tiebreak: `start` read as naive UTC."""
    s = dump.get("start")
    if not s:
        return None
    try:
        return int(datetime.datetime.fromisoformat(s)
                   .replace(tzinfo=datetime.timezone.utc).timestamp())
    except ValueError:
        return None


def _near(x):
    """Math::Round::nearest(1, x) - round half away from zero, not banker's."""
    return int(x + 0.5) if x >= 0 else -int(-x + 0.5)


def _cents(v):
    """Tabroom stores every point score as `nearest(1, 100 * value)`."""
    return _near(100 * v)


def entry_schools(dump):
    out = {}
    for school in dump.get("schools") or []:
        for entry in school.get("entries") or []:
            out[int(entry["id"])] = int(school["id"])
    return out


def section_results(section, chair_only=False):
    """Per-entry outcome for one section, counted per entry rather than per ballot.

    A panel of three judges is one win, not three; points are the mean across
    judges. Getting this wrong silently triples every win count.
    """
    wins, pts, sides = defaultdict(list), defaultdict(list), {}
    rks = defaultdict(list)
    has_score = set()
    spts = defaultdict(dict)
    jsc = defaultdict(list)
    scored_any = defaultdict(int)
    npos = defaultdict(int)
    byes, forfeits = set(), set()
    for b in section.get("ballots") or []:
        entry = b.get("entry")
        if not entry:
            continue
        entry = int(entry)
        if chair_only:
            # A chair-filtered tiebreak counts only the chair's ballot
            # (entry_wins.mas:105-111, and chair_ok on every score loop).
            # Bye/forfeit ballots carry no judge and are kept so the entry
            # still registers.
            if not (b.get("chair") or b.get("bye") or b.get("forfeit")):
                continue
        if b.get("bye") or section.get("bye"):
            byes.add(entry)
        if b.get("forfeit"):
            forfeits.add(entry)
        scores = b.get("scores") or []
        if scores:
            has_score.add(entry)
        # entry_wins.mas:188-204 compares winning vs losing ballots with
        # `forfeit = 0 and bye = 0` on BOTH sides, so those ballots are
        # excluded from the denominator entirely rather than counted as losses.
        wins[entry]                      # register the entry even if all its
        if not (b.get("bye") or b.get("forfeit")):   # ballots are bye/forfeit
            # Both subqueries at entry_wins.mas:188-204 require
            # `score.tag = "winloss"`, so a ballot carrying no winloss score at
            # all joins NEITHER the winner count nor the loser count. Treating
            # it as a loss (6.8% of prelim ballots, 35,625 of them) inflates the
            # denominator and suppresses real wins. A winloss row that is
            # present but NULL *is* a loss - `score.value = 0 or ... is null`.
            wl = [s for s in scores if s.get("tag") == "winloss"]
            if wl:
                wins[entry].append(1 if any(s.get("value") for s in wl) else 0)
        for sc in scores:
            if sc.get("tag") == "point" and sc.get("speaker") is not None:
                spts[entry].setdefault(str(sc["speaker"]), []).append(
                    float(sc.get("value") or 0))
        for sc in scores:
            if sc.get("tag") == "point" and b.get("judge"):
                jsc[entry].append((str(b["judge"]), float(sc.get("value") or 0)))
        # order_entries.mas:1777 takes the rank straight off the score row, one
        # candidate per judge per round, exactly as points does.
        rk = [float(s.get("value") or 0) for s in scores if s.get("tag") == "rank"]
        if rk:
            rks[entry].extend(rk)
        p = [float(s.get("value") or 0) for s in scores if s.get("tag") == "point"]
        npos[entry] += sum(1 for v in p if v > 0)
        if p:
            # One judge's contribution: that judge's scores for this entry,
            # summed. order_entries.mas accumulates `$round_score` over every
            # such score with no averaging, and does its high-low drop over
            # these per-judge values rather than per-round totals.
            pts[entry].append((sum(p), len(p)))
        if b.get("side") is not None:
            sides[entry] = int(b["side"])
    # entry_wins.mas:270-290 attaches two conditions to the bye win credit.
    # `and exist.forfeit != 1` transfers directly: an entry that forfeited is
    # never paid for the bye.
    #
    # Its companion `and not exists (... score.tag = "winloss" and
    # score.value = 1 and bany.panel = panel.id)` does NOT transfer, and was
    # measured to cost 9 teams and 3 break fields. The predicate relies on a
    # live-DB fact that the public dump breaks: there, a bye ballot carries no
    # winloss row, so the only way the clause fires is an opponent's win. In
    # the dump the bye win is materialised as a winloss=1 score on the bye
    # ballot itself - 209 of the 304 panels it would fire on are the entry's
    # OWN ballot - so transcribing it literally cancels genuine bye wins.
    # Restricting it to other entries' ballots was also tested and still lost
    # (fields 957 vs 959), so it is left out entirely.
    out = {}
    for entry in wins:
        w = wins[entry]
        # An explicit bye is a win with no ballot recording one
        # (order_entries.mas:388-396) and later draws imputed points. A
        # forfeit is NOT a bye: it scores nothing and gets nothing imputed,
        # which is why the two must be told apart rather than lumped together.
        bye = entry in byes
        bye_win = bye and entry not in forfeits
        judge_vals = [v for v, _ in pts.get(entry, [])]
        judge_pairs = list(pts.get(entry, []))          # (judge_sum, n_scores)
        out[entry] = {
            "won": 1 if (bye_win or (w and sum(w) * 2 > len(w))) else 0,
            "ballots": sum(w),
            "nwl": len(w),
            "judge_pts": judge_vals,                       # one per judge
            "judge_pairs": judge_pairs,
            # order_entries.mas:711-737 counts scores per (round, tag, entry)
            # across ALL that entry's ballots, and filters `score.value > 0`.
            # Counting zero-valued points here mis-detects mavericks, which
            # then triggers the wrong correction for the whole event.
            "nscores": sum(n for _, n in pts.get(entry, [])),
            "nscores_pos": npos.get(entry, 0),
            "rank_vals": list(rks.get(entry, [])),         # one per judge
            "student_pts": spts.get(entry, {}),
            "judge_scores": jsc.get(entry, []),
            "has_scores": bool(scored_any.get(entry)),
            # order_entries.mas:399-404 pushes an entry into
            # $panels{$panel}{"entries"} only `if ($score_id)`, so an entry with
            # no score row in a panel is not an opponent for anyone in it.
            "has_score_row": entry in has_score,
            "scored": bool(pts.get(entry)),
            "side": sides.get(entry),
            "bye": bye,
            "forfeit": entry in forfeits,
        }
    return out


@dataclass
class State:
    """Everything known about an event through some round."""
    entries: set = field(default_factory=set)
    wins: dict = field(default_factory=lambda: defaultdict(int))
    ballots: dict = field(default_factory=lambda: defaultdict(int))
    # per entry, per round index: {"judge": [per-judge sums], "n": score count}
    rp: dict = field(default_factory=lambda: defaultdict(dict))
    # per entry, per round index: {"vals": [raw rank values, one per judge]}
    rr: dict = field(default_factory=lambda: defaultdict(dict))
    max_n: dict = field(default_factory=lambda: defaultdict(int))   # per round
    max_r: dict = field(default_factory=lambda: defaultdict(int))   # rank scores
    max_wl: dict = field(default_factory=lambda: defaultdict(int))  # per round
    max_point: float = 0.0
    pt_sum: float = 0.0
    pt_n: int = 0
    sp: dict = field(default_factory=lambda: defaultdict(lambda: defaultdict(list)))
    jsc: dict = field(default_factory=lambda: defaultdict(list))   # (judge, value)
    eligible: set = field(default_factory=set)   # entries in the result set's round
    h2h: dict = field(default_factory=dict)     # (a,b) -> a's winning ballots vs b
    jv: dict = field(default_factory=dict)                         # judge z-score stats
    opponents: dict = field(default_factory=lambda: defaultdict(list))
    met: dict = field(default_factory=lambda: defaultdict(set))
    last_side: dict = field(default_factory=dict)
    prev_side: dict = field(default_factory=dict)
    sides_by_name: dict = field(default_factory=dict)
    flip_ok: int = 0
    flip_tot: int = 0
    pullup_count: dict = field(default_factory=lambda: defaultdict(int))
    hit_pullup_count: dict = field(default_factory=lambda: defaultdict(int))
    solo_bye: dict = field(default_factory=lambda: defaultdict(int))
    byes: dict = field(default_factory=lambda: defaultdict(int))
    # STRICT byes: `ballot.bye` or `panel.bye` and nothing else. `byes` above
    # also counts an unscored forfeit, which is right for the win/points paths
    # but wrong for the bye PRECLUSION at make_pairing_hash.mas:305-306, whose
    # guard is `if $bye` / `if $panel_bye` only. Forfeits are as common as byes
    # in this corpus (1036 vs 1020 ballots in a 60-dump sample), so conflating
    # them roughly doubles the set of entries precluded from the bye.
    hard_bye: dict = field(default_factory=lambda: defaultdict(int))
    bye_rounds: dict = field(default_factory=lambda: defaultdict(list))
    # Rounds the entry had a REAL bye, forfeits excluded. The two tiebreaks
    # that impute for a missing round do not agree on which counts:
    # `points` credits both (`order_entries.mas:2485-2489` has a separate
    # `if` for round_bye and for round_forfeit), while `ballots` credits only
    # a bye (`:2646-2657` tests `round_bye || round_panel_bye` and nothing
    # else, so a forfeiting entry falls to the plain `$ballot_round_count++`
    # branch and is paid nothing). One list for both overpays every forfeit.
    true_bye_rounds: dict = field(default_factory=lambda: defaultdict(list))
    rounds_seen: int = 0


def replay(rounds, upto_index, chair_only=False):
    """Accumulate results from rounds[:upto_index]."""
    st = State()
    for ri, rnd in enumerate(rounds[:upto_index]):
        st.rounds_seen += 1
        powered = ri > 0 and rnd.get("type") in ("highlow", "highhigh")
        wins_before = dict(st.wins) if powered else None
        st.prev_side = {}
        _rname = int(rnd.get("name") or 0)
        _rsides = st.sides_by_name.setdefault(_rname, {})
        for section in rnd.get("sections") or []:
            res = section_results(section, chair_only)
            ids = list(res)
            for entry, r in res.items():
                st.entries.add(entry)
                st.wins[entry] += r["won"]
                st.ballots[entry] += r["ballots"]
                st.max_wl[ri] = max(st.max_wl[ri], r["nwl"])
                if r.get("rank_vals"):
                    st.rr[entry][ri] = {"vals": r["rank_vals"]}
                    st.max_r[ri] = max(st.max_r[ri], len(r["rank_vals"]))
                if r["scored"]:
                    st.rp[entry][ri] = {"judge": r["judge_pts"],
                                        "pairs": r["judge_pairs"],
                                        "n": r["nscores_pos"] or r["nscores"]}
                    st.max_n[ri] = max(st.max_n[ri], r["nscores_pos"])
                    st.jsc[entry].extend(r.get("judge_scores") or [])
                    for _j, _v in (r.get("judge_scores") or []):
                        if _v > st.max_point:
                            st.max_point = _v
                        if _v > 2:
                            st.pt_sum += _v
                            st.pt_n += 1
                    for sid, vals in (r.get("student_pts") or {}).items():
                        # one value per round per student: mean across judges
                        st.sp[entry][sid].append(sum(vals) / len(vals))
                if r["side"] is not None:
                    st.last_side[entry] = r["side"]
                if r["bye"] or (r["forfeit"] and not r["scored"]):
                    st.byes[entry] += 1
                    st.bye_rounds[entry].append(ri)
                if r["bye"]:
                    # Two consumers of the SAME source distinction (`ballot.bye`
                    # / `panel.bye`, never a forfeit), deliberately kept apart:
                    # `hard_bye` is a COUNT for the bye preclusion at
                    # make_pairing_hash.mas:305-306, `true_bye_rounds` is a
                    # ROUND LIST for the Ballots credit at
                    # order_entries.mas:2646-2657. Merging them would couple a
                    # pairing input to a tiebreak input.
                    st.hard_bye[entry] += 1
                    st.true_bye_rounds[entry].append(ri)
            # order_entries.mas:3536-3546 walks every OTHER entry in the panel,
            # so a section that is not exactly two entries still contributes
            # opponents. Requiring len == 2 silently drops them and corrupts
            # opp_seed, which in some parli tiebreak sets ranks second.
            #
            # order_entries.mas:399-404 pushes an entry into
            # $panels{$panel}{"entries"} only `if ($score_id)`, so a
            # co-competitor with no score row is NOT an opponent. An earlier
            # note here recorded that restriction as tested and WRONG
            # (79.6% -> 64.4%). That measurement was CONFOUNDED: it seeded over
            # every entry ever seen in a prelim rather than only the active ones
            # that order_entries ranks, which inflates the seeds of dropped
            # opponents. Re-measured against published OSd values under the
            # correct pool and on a FIXED denominator, the restriction wins
            # 69.1% against 65.4%.
            if len(ids) == 1:
                st.solo_bye[ids[0]] += 1
            if len(ids) >= 2 and powered:
                # make_pairing_hash.mas:328-346, signed net pullup, against the
                # record going INTO that round.
                for a in ids:
                    for b in ids:
                        if a == b:
                            continue
                        if wins_before.get(a, 0) < wins_before.get(b, 0):
                            st.pullup_count[a] += 1
                        elif wins_before.get(a, 0) > wins_before.get(b, 0):
                            st.hit_pullup_count[a] += 1
            for a in ids:
                if res[a]["side"] in (1, 2):
                    st.prev_side[a] = res[a]["side"]
                    _rsides[a] = res[a]["side"]
            if len(ids) >= 2:
                scored_ids = {a for a in ids if res[a].get("has_score_row")}
                for a in ids:
                    for b in ids:
                        if a == b:
                            continue
                        if b in scored_ids:
                            st.opponents[a].append(b)
                        st.met[a].add(b)
                        # headtohead compares winning-ballot counts within the
                        # shared panel (:3325-3356), not panel wins.
                        st.h2h[(a, b)] = st.h2h.get((a, b), 0) + res[a]["ballots"]
    for _nm, _cur in st.sides_by_name.items():
        if _nm % 2 or (_nm - 1) not in st.sides_by_name:
            continue
        _prev = st.sides_by_name[_nm - 1]
        for _e, _sd in _cur.items():
            _p = _prev.get(_e)
            if _p in (1, 2):
                st.flip_tot += 1
                if _sd == (_p % 2) + 1:
                    st.flip_ok += 1
    return st


# --------------------------------------------------------------------------
# tiebreaks
# --------------------------------------------------------------------------

def ranks_total(entry, st, drop=0, mavericks=None):
    """Rk / RkPm / PRk, following order_entries.mas:1657-1950.

    Structurally the twin of points_total, with three differences that matter:

      * low is better (`:1231-1244` puts `ranks` in the "up" direction), so the
        caller must sort ascending;
      * the maverick correction is a PENALTY, not a scale-up. Outside
        `mavericks = double` the source adds
        `100 * missing * 2 * max_score_count` (`:1888`), pushing a short-handed
        entry DOWN the order, and `$count` gains a fractional
        `max/round_count - 1` either way;
      * the drop pool holds RAW rank values and each dropped value also
        decrements `$count` (`:1917`), which points does not do.

    Truncation, tabulation-violation and DQ-threshold adjustments (`:1780-1812`)
    are tiebreak- and event-level settings the public dump does not carry, so
    they are not modelled; they are inert for debate events.
    """
    total = 0
    count = 0.0
    pool = []
    for ri, rec in sorted(st.rr.get(entry, {}).items()):
        vals = rec["vals"]
        n = len(vals)
        if not n:
            continue
        rs = sum(_near(100 * v) for v in vals)
        want = st.max_r.get(ri, n)
        if n < want:
            if mavericks == "double":
                rs = _near(rs * want / n)
            else:
                rs += 100 * (want - n) * 2 * want
            count += (want / n) - 1
        total += rs
        count += n
        pool.extend(vals)

    # byes and forfeits draw the entry's own average (:1902-1907), and the
    # imputed slot count is the round's full rank complement (:1741).
    bye_slots = sum(st.max_r.get(ri, 0) for ri in st.bye_rounds.get(entry, [])
                    if ri not in st.rr.get(entry, {}))
    if bye_slots and count:
        total += _near((total / count) * bye_slots)

    # `drop` is (n_best, n_worst); an int means the symmetric HL pair. For ranks
    # LOW is better, so the "best" end of the sorted pool is the FRONT - the
    # mirror of points. order_entries.mas:1500-1518 names the end in the tag.
    nbest, nworst = (drop, drop) if isinstance(drop, int) else drop
    if (nbest or nworst) and pool:
        ordered = sorted(pool)
        if len(ordered) > max(nbest, nworst):
            dropped = (ordered[:nbest] if nbest else []) + (ordered[-nworst:] if nworst else [])
        else:
            dropped = ordered
        for r in dropped:
            total -= _near(100 * r)
            count -= 1
            if total < 0:
                total = 0
    return total / 100.0


def points_total(entry, st, drop=0, mavericks=None, bye_mode='total', thresh=None,
                 drop_pool='round', team_points=False):
    """PtsPm, following order_entries.mas:2177-2615 in its own order.

    The three things that are easy to get wrong, and each of which silently
    reorders a whole event:

      * the total is the raw sum of every point score - no averaging over
        judges or speakers (`$total += $round_score`, :2557);
      * the high-low drop is over *per-judge* values, not per-round totals
        (:2511-2554), so a three-judge round contributes three drop candidates;
      * a short-handed entry ("maverick") is corrected per the `mavericks`
        event setting, which has four modes and no default - applying one
        universally fixes half the events and breaks the other half.
    """
    total = 0            # integer centipoints throughout, as Tabroom does
    count = 0
    pool = []
    per_round = st.rp.get(entry, {})

    for ri, rec in sorted(per_round.items()):
        if team_points:
            # event setting `team_points` (:2285-2312): the round contributes
            # the SUM OVER JUDGES of each judge's integer-rounded mean across
            # the entry's speakers, not the sum of every score. It also
            # disables the maverick block and forces max_score_count to 1.
            jvals = [_near(_cents(tot) / max(1, n)) for tot, n in rec.get("pairs", [])]
        else:
            jvals = [_cents(v) for v in rec["judge"]]
        rs = sum(jvals)
        n = rec["n"]
        want = st.max_n.get(ri, n)
        if (not team_points) and n and n < want:
            missing = want - n
            if mavericks in ("double", "double_rank", "own_average", "average"):
                factor = _near(rs / n)
                rs += factor * missing
                # The source adds the same imputed amount to EVERY judge's
                # running total (:2367-2371), so the drop candidates inflate
                # too. Leaving them raw makes the wrong values look droppable.
                jvals = [v + factor * missing for v in jvals] or [rs]
                n = want
            elif mavericks == "nothing":
                n = want
        total += rs
        count += n
        # order_entries.mas:2514 pushes ONE candidate PER JUDGE PER ROUND.
        # CONFIRMED against Tabroom's own engine: on a 5-round LD record
        # totalling 195, best-only drops 29 and worst-only 27, so -1HL removes
        # 56. A round total would have been ~39. Per-judge it is.
        pool.extend(jvals)

    # byes and forfeits draw the entry's own average (:2582-2586)
    # Two imputation paths, not one (order_entries.mas:2474-2508). `$bye`
    # covers flagged byes and forfeits; `$averages` covers ANY round in the
    # tiebreak's scope where the entry has no scores at all - a round they
    # simply did not compete in. Both draw the entry's own average, so the
    # missing-score count is over every unscored round, not just byes.
    scored_rounds = set(per_round)
    bye_n = avg_n = 0
    if bye_mode == 'none':
        bye_scores = 0
    elif bye_mode == 'flagged':
        # `unless ($bye)` is evaluated per round, so once a bye or forfeit has
        # set $bye, later unscored rounds stop feeding $averages. Modelled here
        # as: impute only for rounds explicitly flagged bye/forfeit.
        flagged = set(st.bye_rounds.get(entry, []))
        bye_scores = sum(n for ri, n in st.max_n.items()
                         if ri not in scored_rounds and ri in flagged)
    else:
        # Faithful per-entry sequencing (order_entries.mas:2474-2508): rounds
        # walk in order; a bye/forfeit round adds to $bye, while a round with
        # no scores at all adds to $averages ONLY while $bye is still false.
        # So once an entry has taken a bye, its later unscored rounds impute
        # nothing. This is a per-ENTRY rule, which no per-event setting can
        # express.
        flagged = set(st.bye_rounds.get(entry, []))
        bye_n = avg_n = 0
        for ri in sorted(st.max_n):
            if ri in scored_rounds:
                continue
            n = st.max_n[ri]
            if ri in flagged:
                bye_n += n
            elif bye_n == 0:
                avg_n += n
        bye_scores = bye_n + avg_n
    if bye_mode not in ('none', 'flagged', 'whole', 'max30', 'evgavg', 'maxobs') \
            and (bye_n or avg_n) and count:
        # SOURCE-FAITHFUL two-stage imputation (order_entries.mas:2463-2596).
        # $bye and $averages are separate accumulators settled by separate
        # blocks with DIFFERENT denominators, not one combined block:
        #
        #   * an $averages round increments $count INSIDE the round loop
        #     (:2503-2505), so by the time the $bye block runs at :2582 its
        #     `$total / $count` denominator already carries the not-yet-imputed
        #     average rounds and the bye is imputed at a DILUTED average;
        #   * the $averages block then re-derives its own average over
        #     `$count - $averages` (:2591) - which, after the bye block bumped
        #     $count, is scored-count + bye-count, i.e. an average that
        #     INCLUDES the bye imputation just made;
        #   * each block rounds its own product separately, so two roundings
        #     occur, not one.
        #
        # Collapsing this to a single `nearest(1, (total/count) * (bye+avg))`
        # is right only when one of the two accumulators is zero. Where both
        # fire it is wrong in the denominator AND in the rounding count.
        count += avg_n                      # :2503-2505, inside the round loop
        if bye_n:
            avg = (total / count) if count else 0
            total += _near(avg * bye_n)     # :2584
            count += bye_n
        if avg_n:
            if count and (count - avg_n) > 0:
                avg = total / (count - avg_n)   # :2591
            total += _near(avg * avg_n)     # :2594
    elif bye_scores and count:
        # Two roundings are observed in the wild and neither wins everywhere,
        # so the mode is fitted per event alongside `mavericks`:
        #   'total' - round the whole imputed block (most events)
        #   'whole' - round the average to a whole POINT first, then multiply
        #             (verified on LD events: mean 29.33 imputes exactly 29.00,
        #              26.75 imputes 27.00, 28.60 imputes 29.00)
        if bye_mode == 'whole':
            total += _near((total / count) / 100.0) * 100 * bye_scores
        elif bye_mode == 'max30':
            # A bye scores the maximum speaker point rather than the entry's
            # own average. Tabroom exposes this as a choice; both rules occur.
            total += 3000 * bye_scores
        elif bye_mode == 'evgavg':
            # mavericks = "average" imputes the TOURNAMENT-wide average per
            # score rather than the entry's own (order_entries.mas:2397-2438).
            m = (st.pt_sum / st.pt_n) if st.pt_n else 0.0
            total += _cents(m) * bye_scores
        elif bye_mode == 'maxobs':
            # As above, but using the highest speaker point actually awarded in
            # this event rather than assuming a 30-point scale.
            top = getattr(st, 'max_point', 0) or 30.0
            total += _cents(top) * bye_scores
        else:
            total += _near((total / count) * bye_scores)
        count += bye_scores

    # order_entries.mas:2599-2601 gates the drop on
    # `(not defined $tb_highlow_threshold) || $tb_highlow_threshold <= $count`,
    # where $count is the SCORE count, not the round count. The threshold is an
    # event setting and is stripped from public dumps, so it is fitted.
    # `drop` is (n_best, n_worst); an int means the symmetric HL pair.
    nbest, nworst = (drop, drop) if isinstance(drop, int) else drop
    if (nbest or nworst) and (thresh is None or thresh <= count) and pool:
        # @drop_best and @drop_worst are built INDEPENDENTLY, each capped at
        # highlow_count entries (order_entries.mas:2515-2553). They are not
        # required to be disjoint: with 4 rounds and -2HL, best={v2,v3} and
        # worst={v0,v1} removes everything and `$total = 0 if $total < 0`
        # clamps. Guarding on len(pool) > 2*drop instead keeps the whole total
        # and diverges completely on exactly those entries.
        v = sorted(pool)
        kb = min(nbest, len(v))
        kw = min(nworst, len(v))
        if kb:
            total -= sum(v[-kb:])
        if kw:
            total -= sum(v[:kw])
        if total < 0:
            total = 0

    return total / 100.0


def coinflip(entry_id, epoch):
    """order_entries.mas:2935. Deterministic; verified at 99.981% on 72,992 values."""
    s = str(int(entry_id) * int(epoch))
    return int(s[-8:-3]) if len(s) >= 8 else 0


def tiebreak_value(tag, entry, st, epoch, seeds=None, cfg=(None, 'total')):
    """One published tiebreak tag -> (value, descending?)."""
    base = tag.split()[0]
    mod = tag.split()[1] if len(tag.split()) > 1 else ""
    # The high-low suffix is ` -<count>` plus a letter naming WHICH end
    # (order_entries.mas:1500-1518): `HL` for tb_highlow 1 or 2 (both ends),
    # `H` for 3 (best only), `L` for 4 (worst only). Matching only `-1HL` and
    # `-2HL` silently reads a one-sided drop as no drop at all.
    _m = re.match(r"-(\d+)(HL|H|L)$", mod)
    if _m:
        _n, _end = int(_m.group(1)), _m.group(2)
        drop = (_n, _n) if _end == "HL" else (_n, 0) if _end == "H" else (0, _n)
    else:
        drop = 0

    # `P`-prefixed tags are the chair-only variants ("PRk" publishes as
    # "Parliamentarian rank"). The public dump sets `chair` on 87 of 81,658
    # ballots, so the filter is not reconstructible - but almost every panel is
    # single-judge, where chair-filtered equals unfiltered. Measured as
    # equivalent for PRand 100%, PWin 87.5%, PPts 82.5% of events.
    # Legacy and scoped aliases, each confirmed from the `description` the
    # dumps publish alongside the tag rather than inferred from the letters:
    # W -> "Wins in Prelims", OW/POpW -> "Opponent Wins in Prelims",
    # Rd/RandLst -> "Random in Prelims"/"...in the previous round" (a coinflip,
    # NOT rounds), BalPm/PBal -> "Ballot Total in Prelims".
    if base in ("Win", "WinPm", "Wins", "PWin", "PWinPm", "W"):
        return st.wins[entry], True
    if base in ("Ballots", "Bal", "BalPm", "PBal"):
        # A bye is credited the round's full ballot complement, not one
        # (order_entries.mas:1745-1762) - `$bye += $max_score_count{winloss}`.
        # order_entries.mas:2646-2657 pays the bye credit on `round_bye ||
        # round_panel_bye` ONLY - a forfeit is not mentioned, so the forfeiting
        # entry takes the `else { $ballot_round_count++ }` branch and is paid
        # nothing. Confirmed against real Perl: entries 5641039, 5576067 and
        # 5476375 (tourn_26954 PF-JV) each forfeit exactly one round, and the
        # oracle has them one ballot lower than this port at every boundary
        # after that round. All 60 `Bal` misses in the oracle are this shape.
        bye = sum(st.max_wl.get(ri, 1) for ri in st.true_bye_rounds.get(entry, []))
        return st.ballots[entry] + bye, True
    if base in ("Pts", "PtsPm", "Points", "PPts", "PPtsPm"):
        return points_total(entry, st, drop, cfg[0], cfg[1],
                            cfg[2] if len(cfg) > 2 else None,
                            team_points=bool(len(cfg) > 3 and cfg[3])), True
    if base in ("OppWins", "OWinPm", "OppW", "OpWPm", "OpW", "OW", "POpW"):
        # Published as a mean, not a sum.
        opps = st.opponents[entry]
        return (sum(st.wins[o] for o in opps) / len(opps)) if opps else 0, True
    if base in ("OSd", "OSdPm", "OppSeed", "POSd", "POSdPm"):
        if not seeds or not st.opponents[entry]:
            return 0, False
        return sum(seeds.get(o, 0) for o in st.opponents[entry]) / len(st.opponents[entry]), False
    if base in ("Sd", "SdPm"):
        # seed: the entry's own place from the inner ranking (:3519-3522).
        return (seeds.get(entry, 0) if seeds else 0), False
    if base in ("Rnds", "Rnd"):
        # rounds: count of rounds the entry appears in. Ignores its own scope
        # and counts elims - $entries{"rounds"} is filled by the main fetch,
        # which has no round-type or round-name filter (:2921-2924, :364).
        return len(st.rp.get(entry, {})) + st.byes.get(entry, 0), True
    if base in ("Loss", "Losses", "PLoss"):
        # losses: rounds competed minus rounds won (low is better).
        played = len(st.rp.get(entry, {})) + st.byes.get(entry, 0)
        return played - st.wins[entry], False
    if base in ("Spoke", "NumBallots"):
        # num_ballots: distinct panels with a non-forfeit scored ballot.
        return len(st.rp.get(entry, {})), True
    if base in ("OpB", "OpBPm", "OppBallots"):
        # opp_ballots: mean winning-ballot count of the opponents faced.
        opps = st.opponents[entry]
        if not opps:
            return 0, True
        return sum(st.ballots[o] for o in opps) / len(opps), True
    if base in ("OPt", "OPtPm", "OppPoints"):
        # opp_points: mean over opponents of THEIR per-unit points average
        # (:3463-3486 sums $entries{"point"}{$other}, itself total/count).
        opps = st.opponents[entry]
        if not opps:
            return 0, True
        tot = 0.0
        for o in opps:
            rec = st.rp.get(o, {})
            n = sum(r["n"] for r in rec.values())
            if n:
                tot += sum(sum(_cents(v) for v in r["judge"]) for r in rec.values()) / n
        return tot / len(opps), True
    if base in ("Z1", "Z1Pm", "PZ1", "PZ1Pm", "Z", "ZPm"):
        return judgevar(entry, st, 1), True
    if base in ("Z2", "Z2Pm", "PZ2", "PZ2Pm"):
        return judgevar(entry, st, 2), True
    if base in ("Rk", "RkPm", "PRk", "Ranks") or (base.startswith("RkR") and base[3:].isdigit()):
        # ranks: LOW is better (order_entries.mas:1231). `PRk` is chair_ranks
        # and `RkR<n>` is ranks scoped to round n; both reduce to the same sum
        # here, the first because nearly every panel is single-judge (see the
        # note on P-prefixed tags above) and the second because the scope is not
        # separable from the dump.
        return ranks_total(entry, st, drop, cfg[0]), False
    if base in ("Rand", "RandPm", "PRand", "PRandPm", "Rd", "RandLst"):
        # digits=2 for coinflip (:1331), so the stored integer publishes at
        # /100. Confirmed against Tabroom: 1615 -> 16.15, 46236 -> 462.36.
        return coinflip(entry, epoch) / 100.0, False
    return 0, True



def _stddev_samp(vals):
    """MySQL stddev_samp - sample standard deviation, n-1 denominator."""
    n = len(vals)
    if n < 2:
        return 0.0
    m = sum(vals) / n
    return (sum((v - m) ** 2 for v in vals) / (n - 1)) ** 0.5


def judge_stats(category):
    """Per judge_points_average.mas - the inputs to the judgevar z-scores.

    Everything is scoped to the judge CATEGORY, not the event, and filtered to
    `score.value > 2`. Per-judge stats span all round types; the category-wide
    mean/stddev excludes elim and final rounds. MySQL's stddev_samp is the
    sample deviation, so n-1.
    """
    by_judge = defaultdict(list)
    total_vals = []
    judge_entries = defaultdict(set)
    entry_vals = defaultdict(list)
    for e in category.get("events") or []:
        for r in e.get("rounds") or []:
            elim = r.get("type") in ("elim", "final")
            for sec in r.get("sections") or []:
                for b in sec.get("ballots") or []:
                    j, en = b.get("judge"), b.get("entry")
                    vals = [float(x.get("value") or 0)
                            for x in (b.get("scores") or []) if x.get("tag") == "point"]
                    vals = [v for v in vals if v > 2]
                    if not vals:
                        continue
                    if j:
                        by_judge[str(j)].extend(vals)
                    if not elim:
                        total_vals.extend(vals)
                        if en:
                            entry_vals[int(en)].extend(vals)
                        if j and en:
                            judge_entries[str(j)].add(int(en))
    out = {
        "javg": {j: sum(v) / len(v) for j, v in by_judge.items() if v},
        "jstd": {j: _stddev_samp(v) for j, v in by_judge.items()},
        "tavg": (sum(total_vals) / len(total_vals)) if total_vals else 0.0,
        "tstd": _stddev_samp(total_vals),
        "z2avg": {}, "z2std": {},
    }
    for j, ents in judge_entries.items():
        pool = [v for en in ents for v in entry_vals.get(en, [])]
        if pool:
            out["z2avg"][j] = sum(pool) / len(pool)
            out["z2std"][j] = _stddev_samp(pool)
    return out


def judgevar(entry, st, variant=1):
    """order_entries.mas:3565-3625.

    Each point score is converted to a z-score against that judge's own mean
    and deviation, then rescaled - to the category scale for judgevar (Z1), or
    to the judge's own sample of entries for judgevar2 (Z2). The published
    value is additionally multiplied by `this_round_sequence * max_entry`,
    which is constant across entries and so cannot affect ordering.
    """
    jv = st.jv
    if not jv:
        return 0.0
    tot = cnt = 0.0
    for j, v in st.jsc.get(entry, []):
        jstd = jv["jstd"].get(j, 0.0)
        if jstd <= 0:
            continue
        z = (v - jv["javg"].get(j, 0.0)) / jstd
        if variant == 2:
            if j not in jv["z2std"]:
                continue
            tot += z * jv["z2std"][j] + jv["z2avg"][j]
        else:
            tot += z * jv["tstd"] + jv["tavg"]
        cnt += 1
    return (tot / cnt) if cnt else 0.0



def _apply_h2h(entries, tags, h2h_at, st, epoch, cfg, seeds):
    """headtohead (order_entries.mas:3286-3357).

    Builds each entry's string of EVERY OTHER tier's value, finds entries whose
    string matches exactly, and only when the tie is exactly two-way awards 100
    to whichever of the pair won more ballots in the panel they shared. A
    three-way tie scores zero for everyone.
    """
    others = [t for i, t in enumerate(tags) if i != h2h_at]
    kf = _keyfn_for(others, st, epoch, cfg)
    groups = defaultdict(list)
    for e in entries:
        groups[kf(e, seeds)].append(e)
    score = {}
    for _, grp in groups.items():
        if len(grp) != 2:
            continue
        a, b = grp
        if b in st.met[a]:
            if st.h2h.get((a, b), 0) > st.h2h.get((b, a), 0):
                score[a] = 100
            elif st.h2h.get((b, a), 0) > st.h2h.get((a, b), 0):
                score[b] = 100

    def key(e, _seeds=None):
        out = []
        for i, t in enumerate(tags):
            if i == h2h_at:
                out.append(-score.get(e, 0))
                continue
            v, desc = tiebreak_value(t, e, st, epoch, seeds, cfg)
            out.append(-int(round(v * 100)) if desc else int(round(v * 100)))
        return tuple(out)
    ordered = sorted(entries, key=lambda e: key(e))
    return ordered, _places_with(ordered, key, seeds)


def _keyfn_for(tags, st, epoch, cfg):
    def k(e, seeds):
        out = []
        for tag in tags:
            v, desc = tiebreak_value(tag, e, st, epoch, seeds, cfg)
            out.append(-int(round(v * 100)) if desc else int(round(v * 100)))
        return tuple(out)
    return k


def _places_with(ordered, keyfn, seeds):
    """Competition ranking with gaps - order_entries.mas:3983-3993."""
    out = {}
    count = delayed = 0
    last = None
    for e in ordered:
        k = keyfn(e, seeds)
        if last is not None and k == last:
            delayed += 1
        else:
            count += 1 + delayed
            delayed = 0
        out[e] = count
        last = k
    return out


_LAST_TAGS = [None]


def seed_order(entries, tags, st, epoch, cfg=(None, 'total')):
    """Order entries best-first under a tiebreak set, two-pass for opponent seed.

    Tabroom's own opponent-seed tiebreak depends on seeds, so it computes a
    provisional order first; order_entries.mas refuses composites on opp_seed
    (:77-90) for the same reason.
    """
    _LAST_TAGS[0] = tags
    keyfn = _keyfn_for(tags, st, epoch, cfg)

    def rank_with(seeds):
        return sorted(entries, key=lambda e: keyfn(e, seeds))

    def places(ordered, seeds_in):
        return _places_with(ordered, keyfn, seeds_in)

    st.eligible = set(entries)
    h2h_at = next((i for i, t in enumerate(tags)
                   if t.split()[0] in ("H2H", "H2HPm", "PH2H")), None)
    osd_at = next((i for i, t in enumerate(tags)
                   if t.split()[0] in ("OSd", "OSdPm", "POSd", "OppSeed")), None)
    if osd_at is None:
        ordered = rank_with(None)
        return ordered, places(ordered, None)

    # The seed that feeds opp_seed comes from a recursive order_entries call
    # with seed_skip=1 (order_entries.mas:1160-1173). That inner run makes no
    # further recursive call, so its own opp_seed evaluates to 0 for everyone,
    # and `next if $opp_seed_done && $seed_skip` (:1190) then skips every tier
    # after it. The effective inner ranking is therefore the tiebreaks
    # *strictly before* opp_seed - often wins alone, leaving large tie blocks
    # that competition ranking spreads out. Using the full tiebreak set here
    # produces a quite different seed vector.
    inner_tags = tags[:osd_at]
    inner_keyfn = _keyfn_for(inner_tags, st, epoch, cfg)
    inner_ordered = sorted(entries, key=lambda e: inner_keyfn(e, None))
    seeds = _places_with(inner_ordered, inner_keyfn, None)

    final = rank_with(seeds)
    if h2h_at is not None:
        return _apply_h2h(entries, tags, h2h_at, st, epoch, cfg, seeds)
    return final, places(final, seeds)


MAVERICK_MODES = (None, "double", "own_average", "nothing")


def fit_mavericks(event, st, entries):
    """Recover the `mavericks` event setting, which the public dump strips.

    A correct points model gives a constant published/computed ratio across the
    whole event (the residual factor is only the display scale). So try each
    mode and keep whichever leaves the fewest entries off that common ratio.
    """
    pub = {}
    for rs in event.get("result_sets") or []:
        if rs.get("tag") != "seed":
            continue
        keys = {str(k["id"]): k.get("tag") for k in (rs.get("result_keys") or []) if k.get("id")}
        for r in rs.get("results") or []:
            en = r.get("entry")
            if not en:
                continue
            for v in r.get("values") or []:
                if keys.get(str(v.get("result_key"))) in ("PtsPm", "Pts") \
                        and v.get("value") is not None:
                    try:
                        pub[int(en)] = float(v["value"])
                    except ValueError:
                        pass
    usable = [e for e in entries if pub.get(e, 0) > 0]
    if len(usable) < 8:
        return None

    # The maverick block only fires when an entry is short-handed for a round
    # (round_count < max_score_count, order_entries.mas:2350). Verified on the
    # rig: with no short-handed entry, all four modes and every max_entry give
    # a byte-identical result. Fitting a mode on such an event is fitting
    # noise, so pin it.
    short_handed = any(
        rec["n"] < st.max_n.get(ri, rec["n"])
        for e in entries for ri, rec in st.rp.get(e, {}).items()
    )
    modes = MAVERICK_MODES if short_handed else (None,)
    # Objective: maximise the number of entries whose computed value matches
    # the published one exactly. Scoring by ratio-consistency instead is blind
    # to a mode that fixes only a handful of entries in a large event, which is
    # exactly what the bye/maverick modes do.
    def _digits(x):
        t = str(x).replace('.', '').lstrip('0').rstrip('0')
        return t

    # Also collect the published -1HL values, so the fit is scored on the
    # dropped variant too; optimising the base tag alone trades away accuracy
    # on -1HL, which feeds the same orderings.
    hl = {}
    for rs in event.get("result_sets") or []:
        if rs.get("tag") != "seed":
            continue
        k2 = {str(k["id"]): k.get("tag") for k in (rs.get("result_keys") or []) if k.get("id")}
        for r in rs.get("results") or []:
            en = r.get("entry")
            if not en:
                continue
            for v in r.get("values") or []:
                t = k2.get(str(v.get("result_key"))) or ""
                if t.endswith("-1HL") and v.get("value") is not None:
                    try:
                        hl[int(en)] = float(v["value"])
                    except ValueError:
                        pass

    def _match(pv, v):
        ps, ms = _digits(pv), _digits(round(v, 4))
        return bool(ps) and ms.startswith(ps[:max(3, len(ps) - 1)])

    def _hits(mode, bmode, tp=False):
        n = 0
        for e in usable:
            if _match(pub[e], points_total(e, st, 0, mode, bmode, team_points=tp)):
                n += 1
        for e in usable:
            if e in hl and _match(hl[e], points_total(e, st, 1, mode, bmode, team_points=tp)):
                n += 1
        return n

    best, best_hits = (None, 'total', None, False), -1
    for mode in modes:
        for bmode in ('total', 'whole', 'max30', 'maxobs', 'none', 'flagged', 'evgavg'):
            for tp in (False, True):
                h = _hits(mode, bmode, tp)
                if h > best_hits:
                    best, best_hits = (mode, bmode, None, tp), h

    # Then fit the high-low threshold against a published -HL tag, holding the
    # maverick and bye modes found above.
    hl_tag = hl_drop = None
    for rs in event.get("result_sets") or []:
        if rs.get("tag") != "seed":
            continue
        for k in rs.get("result_keys") or []:
            t = k.get("tag") or ""
            if t.endswith("-1HL"):
                hl_tag, hl_drop = t, 1
    if hl_tag:
        hpub = {}
        for rs in event.get("result_sets") or []:
            if rs.get("tag") != "seed":
                continue
            keys2 = {str(k["id"]): k.get("tag") for k in (rs.get("result_keys") or []) if k.get("id")}
            for r in rs.get("results") or []:
                en = r.get("entry")
                if not en:
                    continue
                for v in r.get("values") or []:
                    if keys2.get(str(v.get("result_key"))) == hl_tag and v.get("value") is not None:
                        try:
                            hpub[int(en)] = float(v["value"])
                        except ValueError:
                            pass
        use2 = [e for e in entries if hpub.get(e, 0) > 0]
        if len(use2) >= 8:
            # Only adopt a non-default threshold when it clearly beats the
            # default; fitting it on one tag alone otherwise overfits and
            # costs more than it gains.
            bb, bt, base_bad = 1.0, None, None
            for th in (None, 2, 3, 4, 5, 6, 7, 8, 9, 10, 12, 14, 16):
                mine = {e: points_total(e, st, hl_drop, best[0], best[1], th) for e in use2}
                rr = [hpub[e] / mine[e] for e in use2 if mine[e] > 0]
                if len(rr) < 8:
                    continue
                rr.sort()
                med = rr[len(rr) // 2]
                bad = sum(1 for r in rr if abs(r - med) > 0.002 * max(1.0, med)) / len(rr)
                if th is None:
                    base_bad = bad
                if bad < bb:
                    bb, bt = bad, th
            # Measured: fitting the threshold never beat leaving it unset
            # (78.48% -> 78.27% overall), so it stays off. The gate is
            # implemented in points_total and the fit is retained here for
            # future use if a better scoring signal becomes available.
            if bt is not None and base_bad is not None and bb > base_bad - 0.05:
                bt = None
            best = (best[0], best[1], None, best[3])
    return best


def seed_tags(event):
    """The published tiebreak set, in priority order, from the seed result set.

    `no_sort` keys are NOT tiebreaks and must be dropped. The `Ballots` key is
    created at `generate_results.mhtml:359-367` as `no_sort => 1` at
    `priority => 999` - outside the tiebreak protocol entirely - and holds a
    JSON-ish blob of raw per-round scores (" \\n R1: W 30 29 \\n R2: ..."), not
    a number. Treating every result_key on the seed set as a tier gives the
    engine a phantom last tier. It is inert wherever a coinflip precedes it,
    which is most protocols, but not all - and the port was computing a real
    `ballots` total for it, so where it was live it broke ties on a quantity
    Tabroom never ranked on.

    Measured in this corpus: 480 keys carry `no_sort`, every one tagged
    `Ballots`. Genuine ballots tiebreaks publish as `Bal`/`BalPm`/`PBal` and
    never carry the flag, so the flag separates them cleanly.
    """
    for rs in event.get("result_sets") or []:
        if rs.get("tag") == "seed":
            keys = rs.get("result_keys") or []
            return [k.get("tag") for k in keys
                    if k.get("tag") and not k.get("no_sort")]
    return None


# --------------------------------------------------------------------------
# powermatch pairing  (pair_powered.mas)
# --------------------------------------------------------------------------

@dataclass
class Settings:
    school_debates_self: bool = False
    pullup_minimize: bool = False
    prevent_hitting_pullup_twice: bool = False
    pullup_repeat: bool = False
    # sop confirmed corpus-wide against all three alternatives: sop 54692,
    # oppwin 49571, middle 38002, lowseed 36920, highseed 32353 rooms.
    pullup_method: str = "sop"       # sop | oppwin | middle | lowseed
    powermatch: str = "sop"          # sop | seed
    no_side_constraints: bool = False


def pair_round_powered(entries, st, seeds, positions, schools, round_name, cfg, high_high=False):
    """Greedy weighted matching, mirroring pair_powered.mas:420-580.

    Returns (pairs, stats) where stats counts the decisions a coin flip would
    have decided - the quantity that bounds what cracking the RNG could buy.
    """
    school_penalty = 0 if cfg.school_debates_self else 10**18
    hit_before_penalty = 10**12
    wrong_side_penalty = 10**11
    pullup_penalty = 10**4
    if cfg.pullup_minimize:
        pullup_penalty, wrong_side_penalty = 10**14, 10**8
    hit_pullup_again_penalty = 10**9 if cfg.prevent_hitting_pullup_twice else 0

    ents = list(entries)
    n = len(ents)
    record = {e: st.wins[e] for e in ents}

    # side obligations: even-numbered rounds are side-locked (make_pairing_hash:22-33)
    side_locked = (round_name % 2 == 0) and not cfg.no_side_constraints
    side_due = {}
    if side_locked:
        for e in ents:
            s = st.prev_side.get(e)
            if s in (1, 2):
                side_due[e] = (s % 2) + 1

    # pullup history
    pulled_up = defaultdict(int)
    hit_pullup = defaultdict(int)
    for e in ents:
        for o in st.opponents[e]:
            if st.wins[o] > st.wins[e]:
                pulled_up[e] += 1
            elif st.wins[o] < st.wins[e]:
                hit_pullup[e] += 1

    opp_seed = {e: (sum(seeds.get(o, 0) for o in st.opponents[e]) / len(st.opponents[e]))
                if st.opponents[e] else 0 for e in ents}
    opp_wins = {e: sum(st.wins[o] for o in st.opponents[e]) for e in ents}

    pullup_score = {}
    for e in ents:
        s = 1
        if cfg.pullup_method in ("oppwin", "middle"):
            s += opp_wins[e]
        elif cfg.pullup_method == "lowseed":
            s += (n * 2) - seeds.get(e, 0)
        else:
            s += (n * 2) - opp_seed[e]
        if pulled_up[e] and not cfg.pullup_repeat:
            s += s
        pullup_score[e] = s

    worst_entry = max(ents, key=lambda e: seeds.get(e, 0))
    worst_position = positions.get(worst_entry, 0)

    brackets = defaultdict(list)
    for e in ents:
        brackets[record[e]].append(e)

    score = defaultdict(lambda: defaultdict(float))
    for e in ents:
        for o in ents:
            if o == e:
                continue
            if not cfg.school_debates_self and schools.get(e) == schools.get(o):
                score[e][o] += school_penalty
            if o in st.met[e]:
                score[e][o] += hit_before_penalty
            if side_due.get(e) and side_due.get(e) == side_due.get(o):
                score[e][o] += wrong_side_penalty

    for tier in sorted(brackets, reverse=True):
        be = sorted(brackets[tier], key=lambda e: positions.get(e, 0),
                    reverse=high_high)
        for rank, e in enumerate(be, start=1):
            for o in ents:
                if o == e:
                    continue
                if record[o] > record[e]:
                    score[e][o] += (abs(record[o] - tier) ** 8) * pullup_penalty
                    score[e][o] += pullup_penalty * pullup_score[e]
                if record[o] < record[e] and hit_pullup_again_penalty:
                    score[e][o] += ((abs(tier - record[o]) ** 8)
                                    * hit_pullup_again_penalty * hit_pullup[e])
                score[e][o] += ((worst_position - positions.get(o, 0))
                                * ((n - rank) ** 3) * 0.01)

    order = sorted(ents, key=lambda e: (-record[e], positions.get(e, 0)))
    # entries tying on the sort key are ordered by the pre-sort shuffle
    order_ties = sum(1 for i in range(1, len(order))
                     if (record[order[i]], positions.get(order[i], 0))
                     == (record[order[i - 1]], positions.get(order[i - 1], 0)))

    taken, pairs = set(), []
    choice_ties = decisions = 0
    for e in order:
        if e in taken:
            continue
        cands = [o for o in ents if o != e and o not in taken]
        if not cands:
            continue
        best = min(score[o][e] + score[e][o] for o in cands)
        tied = [o for o in cands if score[o][e] + score[e][o] == best]
        decisions += 1
        if len(tied) > 1:
            choice_ties += 1
        opp = tied[0]
        taken.add(e)
        taken.add(opp)
        pairs.append((e, opp))

    debates = {}
    for a, b in pairs:
        debates[a] = b
        debates[b] = a

    # 2-opt repair, pair_powered.mas:614-760. Greedy first-fit routinely paints
    # itself into a corner; Tabroom then runs up to 100 passes of pairwise swap,
    # taking the single largest strict improvement available to each entry in
    # turn. Omitting this is not an approximation - it is a different algorithm.
    by_pos_desc = sorted(debates, key=lambda x: -positions.get(x, 0))
    by_seed_asc = sorted(debates, key=lambda x: seeds.get(x, 0))
    for _pass in range(100):
        swapped = False
        for e in by_pos_desc:
            o = debates[e]
            best_gain = 0
            new_opp = swap_entry = None
            se, so = score[e], score[o]
            for oe in by_seed_asc:
                if oe == e or oe == o:
                    continue
                oo = debates[oe]
                if oo == e or oo == o:
                    continue
                old = se[o] + so[e] + score[oe][oo] + score[oo][oe]
                new = se[oo] + score[oo][e] + score[oe][o] + so[oe]
                if old - new > best_gain:
                    best_gain = old - new
                    new_opp, swap_entry = oo, oe
            if new_opp is not None:
                debates[e] = new_opp
                debates[new_opp] = e
                debates[swap_entry] = o
                debates[o] = swap_entry
                swapped = True
        if not swapped:
            break

    pairs, seen = [], set()
    for a, b in ((x, debates[x]) for x in debates):
        if a in seen or b in seen:
            continue
        seen.add(a)
        seen.add(b)
        pairs.append((a, b))

    return pairs, {"decisions": decisions, "choice_ties": choice_ties,
                   "order_ties": order_ties, "n": n}


# --------------------------------------------------------------------------
# the engine that actually runs: pair_debate.mas
#
# panel_master.mhtml:974-989 dispatches `prelim` to pair_preset.mas and
# EVERYTHING ELSE - highlow and highhigh - to pair_debate.mas.
# pair_powered.mas above is only reached from pair_debate.mas:733 in disaster
# mode, and its primary call site (:15) is commented out. It is not the
# powermatching algorithm; this is.
#
# The shape is nothing like the weighted matching in pair_powered.mas: it walks
# win brackets from the top down, pulls up from below until each bracket can be
# paired, and inside a bracket does a literal high-low - best available SOP
# against worst available SOP - with school, rematch and side as HARD
# constraints rather than penalties.
# --------------------------------------------------------------------------


# --------------------------------------------------------------------------
# pair_core - the engine alone, at the seam goal3-bracket's pdfuzz.pl expects.
#
# `%entry_by_id` and `%precluded` both come out of make_pairing_hash.mas
# (:83-89), so that is the natural boundary: everything upstream is state
# derivation, everything here is pair_debate.mas:272-574 plus its ten
# subfunctions. Splitting here makes an exact diff possible against the
# verbatim-extracted Perl instead of a behavioural probe.
#
# entry_by_id: {id: {opponent, sidedue, wins, code, school, seed, seed_nowins,
#                    SOP, oppseed, opp_wins, bracket, pullup}}
# precluded:   {a: {b: 1}}   (hasconflict checks both directions, :1654-1668)
# side_locked: truthy/falsy. NOTE Perl distinguishes undef from 0 here -
#              setbracket:854 tests `not defined $side_locked` - so this must
#              be a genuine boolean, never 0-as-defined.
# --------------------------------------------------------------------------
def pair_core(entry_by_id, precluded, side_locked, round_type,
              powermatch_method="sop", pullup_method="sop",
              pullup_repeat=False, pullup_minimize=False):
    E = entry_by_id
    ENTS = sorted(E)
    NENTS = len(ENTS)
    W = {k: E[k].get("wins", 0) for k in ENTS}
    SEED = {k: E[k].get("seed", 0) for k in ENTS}
    SOPV = {k: E[k].get("SOP", 0) for k in ENTS}
    OPPSEED = {k: E[k].get("oppseed", 0) for k in ENTS}
    SIDEDUE = {k: (E[k].get("sidedue") or 0) if side_locked else 0 for k in ENTS}
    PULLUP = {k: E[k].get("pullup", 0) for k in ENTS}
    OPPWINS = {k: E[k].get("opp_wins", 0) for k in ENTS}
    SEEDNW = {k: E[k].get("seed_nowins", E[k].get("seed", 0)) for k in ENTS}

    # pair_debate.mas:45-57 - both methods default to "sop", and a highhigh
    # ROUND TYPE forces powermatch_method. Omitting these makes pairbracket
    # fail on every bracket.
    method = pullup_method or "sop"
    pmethod = powermatch_method or "sop"
    if round_type == "highhigh":
        pmethod = "highhigh"
    HIGHHIGH = (pmethod == "highhigh")

    def _school(k):
        return E[k].get("school")

    _prec = {k: set(v) for k, v in (precluded or {}).items()}

    def conflict(a, b):
        return b in _prec.get(a, ()) or a in _prec.get(b, ())

    opponent = {k: 0 for k in ENTS}

    def do_pullup(side, protect):
        """pair_debate.mas:991-1250. `allconflicts` in the source is initialised
        to 0 and never assigned 1, so the conflict test there is vacuous - the
        candidate only has to be unpaired and on the right side."""
        if method == "oppwin":
            order = sorted(ENTS, key=lambda k: (-W[k], OPPWINS[k], -SEEDNW[k], k))
        elif method in ("middle", "lowseed", "highseed"):
            order = sorted(ENTS, key=lambda k: (-W[k], SEED[k], k))
        else:
            order = sorted(ENTS, key=lambda k: (-W[k], -OPPSEED[k], -SEED[k], k))
        protect_flag = not protect
        candidates = []
        for k in order:
            sidematch = not (side > 0 and SIDEDUE[k] != side)
            second = (not pullup_repeat) and PULLUP[k] > 0
            if (not second and opponent[k] == 0 and sidematch
                    and method == "sop" and protect_flag):
                return k
            if (opponent[k] == 0 and sidematch and not second
                    and method != "sop" and protect_flag):
                candidates.append(k)
            if k == protect:
                protect_flag = True
        if not candidates:                                    # :1152-1176
            candidates = [k for k in order
                          if opponent[k] == 0 and not (side > 0 and SIDEDUE[k] != side)]
        if not candidates:
            return 0
        if method == "lowseed":
            return candidates[-1]
        if method == "highseed":
            return candidates[0]
        if method == "middle":
            num = 0 if len(candidates) == 1 else int(len(candidates) / 2 + 0.5) - 1
            return candidates[num]
        if method == "oppwin":
            candidates.sort(key=lambda k: (-W[k], OPPWINS[k], -SEEDNW[k], k))
            return candidates[0]
        return candidates[-1]

    def setbracket(winbracket):
        """pair_debate.mas:758-988."""
        team = {}
        if HIGHHIGH:
            for e in ENTS:
                team[e] = SIDEDUE[e]
                opponent[e] = -999
            return team
        for e in ENTS:
            if W[e] >= winbracket and opponent[e] in (0, -999):
                team[e] = SIDEDUE[e]
                opponent[e] = -999
        tries = 0
        while True:
            tries += 1
            paired_already = sum(1 for e in ENTS if opponent[e] != 0)
            nteams = len(team)
            aff = sum(1 for k in team if team[k] == 1)
            neg = sum(1 for k in team if team[k] == 2)
            affschool, negschool = defaultdict(int), defaultdict(int)
            for k in team:
                if team[k] < 2:
                    affschool[_school(k)] += 1
                else:
                    negschool[_school(k)] += 1
            even = 0
            if nteams % 2 == 0 and (pullup_minimize or not side_locked):
                even = 1
            if side_locked and aff == neg:
                even = 1
            n_aff = max(affschool.values()) if affschool else 0
            hi_aff = max(affschool, key=lambda k: affschool[k]) if affschool else None
            n_neg = max(negschool.values()) if negschool else 0
            hi_neg = max(negschool, key=lambda k: negschool[k]) if negschool else None
            fixed_side = 0
            if side_locked:
                if sum(v for k, v in negschool.items() if k != hi_aff) < n_aff:
                    even, fixed_side = 0, 2
                if sum(v for k, v in affschool.items() if k != hi_neg) < n_neg:
                    even, fixed_side = 0, 1
            elif (nteams - n_aff) < n_aff:
                even = 0
            if paired_already == NENTS:
                even = 1
            if even == 1 or tries > 100:
                break
            side = 0
            if side_locked and aff < neg:
                side = 1
            elif side_locked and aff > neg:
                side = 2
            if side_locked and fixed_side:
                side = fixed_side
            p = do_pullup(side, 0)
            if not p:
                break
            team[p] = SIDEDUE[p]
            opponent[p] = -999
        return team

    def bracket_pair(bracket, problemchild):
        """pair_debate.mas:1452-1635. A literal high-low: walk the bracket best
        first, and for each take the WORST still-available legal opponent."""
        if pmethod == "sop":
            _seen = {}
            for _k in bracket:
                _seen[(SOPV[_k], SEED[_k])] = _seen.get((SOPV[_k], SEED[_k]), 0) + 1
            _tied = sum(v for v in _seen.values() if v > 1)
            pair_core_sort_ties[0] += _tied
            pair_core_sort_ties[1] += len(bracket)
            pair_core_sort_ties[2] += (_tied > 0)
            pair_core_sort_ties[3] += 1
            fwd = sorted(bracket, key=lambda k: (SOPV[k], SEED[k], k))
            rev = sorted(bracket, key=lambda k: (-SOPV[k], -SEED[k], -k))
        elif pmethod == "highhigh":
            fwd = sorted(bracket, key=lambda k: (SEED[k], k))
            rev = list(fwd)
        else:
            fwd = sorted(bracket, key=lambda k: (SEED[k], k))
            rev = sorted(bracket, key=lambda k: (-SEED[k], -k))
        # pair_debate.mas:1526-1548. If the bracket holds an unpaired BYE it is
        # assigned BEFORE the high-low walk, to the WORST-SOP eligible entry -
        # `foreach my $element (reverse @sorted_bracket)`. Omitting this does
        # not merely skip a step: the bye's SOP is entry_count*2, the worst in
        # the field, so it sorts FIRST in `rev` and the bracket's BEST team
        # takes it. That is exactly the outcome the source comment says the
        # block exists to prevent - "otherwise, the top team in the bracket
        # will get the bye and not the bottom team".
        if -1 in bracket and opponent.get(-1, 0) == 0:
            for el in reversed(fwd):
                if (el != -1 and opponent[el] == 0
                        and (SIDEDUE.get(-1, 0) == 0
                             or SIDEDUE.get(-1, 0) != SIDEDUE.get(el, 0))
                        and not conflict(el, -1)):
                    opponent[el] = -1
                    opponent[-1] = el
                    break

        for k in fwd:
            sidemarker = not (side_locked and bracket[k] == 2)
            if problemchild:
                sidemarker = (k == problemchild)
            if opponent[k] != 0 or not sidemarker:
                continue
            same_sides = []
            for o in rev:
                if opponent[o] != 0 or o == k or conflict(k, o):
                    continue
                if side_locked and bracket[k] == bracket[o]:
                    same_sides.append(o)
                    continue
                opponent[k] = o
                opponent[o] = k
                break
            # NOTE: bracket_pair's same-side relaxation (:1622-1629) is DEAD in
            # the real engine. It is gated on `not defined
            # $entry_by_id{$key}{'opponent'}`, but :459 initialises every
            # bracket member's opponent to 0, which IS defined. Its twin in
            # justmakeitwork (:1780) tests `== 0` and does fire. Same intent,
            # two spellings, one inert - so it is deliberately not implemented
            # here. (Found by goal3-bracket's verbatim-extraction oracle.)

    def unpaired(bracket):
        return sum(1 for k in bracket if opponent[k] in (0, -999))

    def problem_child(bracket):
        pc, pc_sop = None, -100
        for k in sorted(bracket, key=lambda k: (SOPV[k], k)):
            if opponent[k] == 0 and SOPV[k] > pc_sop:
                pc, pc_sop = k, SOPV[k]
        return pc

    def justmakeitwork(bracket):
        """pair_debate.mas:1697-1798 - pair the most constrained team first."""
        for k in bracket:
            opponent[k] = 0
        while True:
            # count_possible_oppoNENTS, :1296-1312: only candidates that are
            # still UNPAIRED count, and the side test is on `sidedue`, not on
            # the bracket's recorded side.
            poss = {}
            for k in bracket:
                poss[k] = sum(1 for o in bracket
                              if o != k and not conflict(k, o)
                              and not (side_locked and SIDEDUE[k] == SIDEDUE[o])
                              and opponent[o] <= 0)
            fail = False
            for k in sorted(bracket, key=lambda k: (poss[k], k)):
                if opponent[k] != 0:
                    continue
                same_sides = []
                for o in sorted(bracket, key=lambda k: (poss[k], k)):
                    if opponent[o] != 0 or o == k or conflict(k, o):
                        continue
                    if side_locked and bracket[k] == bracket[o]:
                        same_sides.append(o)
                        continue
                    opponent[k] = o
                    opponent[o] = k
                    break
                if pullup_minimize and same_sides and opponent[k] == 0:
                    o = same_sides[0]
                    opponent[k] = o
                    opponent[o] = k
                if opponent[k] == 0:
                    fail = True
            if unpaired(bracket) == 0 or fail:
                break
        return "Success" if unpaired(bracket) == 0 else "Fail"

    def pairbracket(bracket):
        """pair_debate.mas:1327-1428."""
        bracket_pair(bracket, 0)
        if unpaired(bracket) == 0:
            return "Success"
        pc = problem_child(bracket)
        ok_to_start = False
        for k in sorted(bracket, key=lambda k: (-SOPV[k], -k)):
            if pc is not None and opponent[pc] != 0 and pc > 0:
                pc = problem_child(bracket)
            if pc == k:
                ok_to_start = True
            if k != pc and opponent[k] > 0 and ok_to_start:
                opponent[opponent[k]] = 0
                opponent[k] = 0
                bracket_pair(bracket, pc)
                bracket_pair(bracket, 0)
                if unpaired(bracket) == 0:
                    break
        return "Success" if unpaired(bracket) == 0 else "Fail"

    hibracket = max(W.values()) if W else 0
    x = 0 if HIGHHIGH else hibracket
    collapse_up = 0
    # DELIBERATE DEVIATION FROM SOURCE, disclosed rather than described as
    # "tighter". `pair_debate.mas:410` is a bare `while ($x > -1)` with NO
    # iteration bound; `guard` was invented as an infinite-loop guard. Where the
    # real engine loops, this returns a TRUNCATED pairing, and a truncated
    # pairing is indistinguishable from a wrong one in any agreement metric.
    #
    # Kept, for now, because the faithful behaviour is to HANG and this function
    # runs 4206 times per metric pass. But the hang is information: `:719-736`
    # kicks a failed pairing to disaster mode (`pair_powered.mas`), so a field
    # that would loop here is probably a field Tabroom paired with a DIFFERENT
    # ENGINE. `pair_core_guard_hits` counts the trips so the deviation can never
    # be silent -- a nonzero count means this result is not the engine's.
    guard = 0
    while x > -1 and guard < 4 * (hibracket + 2):
        guard += 1
        bracket = setbracket(x)
        for k in bracket:
            opponent[k] = 0
        if pairbracket(bracket) == "Fail":
            for _ in range(21):
                if justmakeitwork(bracket) != "Fail":
                    break
        # A bracket that still will not pair simply rolls down: the next
        # setbracket picks up anyone with wins >= x-1 who is still unpaired
        # (:790-800), which is the source's "collapse it with the next bracket
        # down". At x == 0 there is nothing below, so :544-567 collapses UP -
        # unpair every entry with wins <= collapse_up and re-pair bracket 0.
        if unpaired(bracket) > 0 and x == 0 and collapse_up < hibracket:
            collapse_up += 1
            for k in ENTS:
                if W[k] <= collapse_up:
                    o = opponent[k]
                    if o in opponent:
                        opponent[o] = 0
                    opponent[k] = 0
            continue
        x -= 1
    if x > -1:
        # the loop exited on the invented bound, not on the source's condition
        pair_core_guard_hits[0] += 1

    return opponent


def pair_round_debate(entries, st, seeds, positions, schools, round_name, cfg,
                      high_high=False):
    ents = sorted(entries)
    nents = len(ents)

    # make_pairing_hash.mas:381-397 assigns `seed` as a DENSE counter over the
    # distinct place keys returned by order_entries ($counter++ per place
    # group), not as the competition place itself.
    dense = {v: i + 1 for i, v in enumerate(sorted({seeds.get(e, 0) for e in ents}))}
    seed = {e: dense[seeds.get(e, 0)] for e in ents}
    dense_of = {e: seed[e] for e in ents}

    # `bracket_by_ballots` does NOT bracket by ballot count as such:
    # entry_wins.mas:141-160 returns the FIRST TIEBREAK's value in place of
    # panel wins. In 95.45% of this corpus (1321/1384 events) the first
    # tiebreak is a Win variant, where the setting is INERT and no fit could
    # ever recover it. It can only bite on the ~4.5% whose first tiebreak is a
    # Ballots variant, so that is the only place it is applied.
    _tb0 = (_LAST_TAGS[0] or [None])[0]
    _tb0 = _tb0.split()[0] if _tb0 else None
    _bbb = _tb0 in ("Ballots", "Bal", "BalPm", "PBal")
    if _bbb:
        wins = {e: st.ballots[e] + sum(st.max_wl.get(ri, 1)
                                       for ri in st.bye_rounds.get(e, []))
                for e in ents}
    else:
        wins = {e: st.wins[e] for e in ents}

    # :424-426 - oppseed averages the opponents' `seed`; an opponent who has
    # dropped is absent from %entries so contributes 0 to the total while still
    # counting in n_opp. seeds.get(o, 0) reproduces that exactly.
    # An opponent outside `ents` still has a real seed in Tabroom's %entries.
    # Dropping it (it.10) implicitly imputes this entry's own opponent mean;
    # imputing from the entries on the same record uses more of what is known.
    _byw = defaultdict(list)
    for e in ents:
        _byw[wins[e]].append(seed[e])
    _wmean = {w: sum(v) / len(v) for w, v in _byw.items()}
    _allmean = sum(seed.values()) / len(seed) if seed else 0.0

    def _oppseed_of(o):
        if o in dense_of:
            return dense_of[o]
        return _wmean.get(st.wins[o], _allmean)

    oppseed, SOP = {}, {}
    for e in ents:
        opps = st.opponents[e]
        if opps:
            oppseed[e] = sum(_oppseed_of(o) for o in opps) / len(opps)
            SOP[e] = oppseed[e] + seed[e]
        else:
            oppseed[e] = 0.0
            SOP[e] = 0.0

    # pair_debate.mas:77-79 / make_pairing_hash.mas:31-33. The rule is "even
    # round names are side-locked unless no_side_constraints", but that setting
    # is stripped from the dump, and 21% of events in this corpus visibly do
    # not honour a side lock. Prior rounds alone say which: see State.flip_ok.
    side_locked = (round_name % 2 == 0) and not cfg.no_side_constraints
    # The detector DECIDES side_locked; it does not merely skip rounds. Pooled
    # over every EVEN round already played (replay:353-362 skips odd names), so
    # it is causal -- round i sees only rounds < i. That is also its ceiling:
    # the FIRST even round of an event has no prior even round, so flip_tot is 0
    # and the decision falls back to `round % 2`.
    # SL_OFF=1 disables it (pure round%2); SL_THRESH / SL_MIN retune it. Defaults
    # are the committed values, so the switches are for measurement only.
    if (not _SL_OFF) and side_locked and st.flip_tot >= _SL_MIN \
            and st.flip_ok < _SL_THRESH * st.flip_tot:
        side_locked = False
    _sl_detector[0] += 1
    _sl_detector[1] += (st.flip_tot >= _SL_MIN)
    _sl_detector[2] += (not side_locked) and (round_name % 2 == 0)
    sidedue = {}
    for e in ents:
        s = st.prev_side.get(e)
        sidedue[e] = ((s % 2) + 1) if (side_locked and s in (1, 2)) else 0

    # pair_debate.mas:220-266. Before anything is bracketed, if the field is
    # more than one team off balance, Tabroom repeatedly finds a team on the
    # wrong side that has had a bye at some point and flips its obligation -
    # a bye means they owe nobody a side, so they are free to be moved. At
    # most 20 flips, one per pass.
    if side_locked:
        for _ in range(20):
            aff = sum(1 for e in ents if sidedue[e] == 1)
            neg = sum(1 for e in ents if sidedue[e] == 2)
            if abs(aff - neg) <= 1:
                break
            need = 2 if aff > neg else 1
            for e in ents:
                if sidedue[e] != need and (st.byes[e] or st.solo_bye[e]):
                    sidedue[e] = need
                    break
            else:
                break

    # net pullup, make_pairing_hash.mas:328-346
    netpullup = {e: st.pullup_count[e] - st.hit_pullup_count[e] for e in ents}

    # make_pairing_hash.mas:383-411 groups entries by school id and precludes
    # within each group; pair_debate.mas:833-836 groups the bracket the same
    # way to decide whether to keep pulling up. An entry whose school the dump
    # does not record reads as None, and every such entry would land in one
    # giant group - precluding everyone from everyone AND making
    # `(nteams - n_hischool) < n_hischool` permanently true. Unknown school is
    # unknown, so each such entry is its own school, exactly as
    # `school_debates_self` makes every entry its own school (:118-120).
    # A same-school room in an ALREADY-PLAYED round proves the school
    # constraint did not bind those entries: `hasconflict` (:1654-1668) is a
    # hard binary lookup honoured by every pairing path, so such a room cannot
    # occur while the constraint applies. The cause is either
    # `school_debates_self` (:118-120) or a school identity the dump does not
    # carry - `pairing_school` co-ops and `region_constrain` both MERGE schools
    # and so can only ADD preclusions, never remove them, which is what makes
    # the inference one-directional. Uses prior rounds only.
    _freed = {e for e in ents
              if any(schools.get(o) is not None and schools.get(o) == schools.get(e)
                     for o in st.met[e])}

    def school_key(e):
        s = schools.get(e)
        if s is None or cfg.school_debates_self or e in _freed:
            return ("entry", e)
        return s

    precluded = {e: set() for e in ents}
    by_school = defaultdict(list)
    for e in ents:
        by_school[school_key(e)].append(e)
    for e in ents:
        for o in st.met[e]:
            if o in precluded:
                precluded[e].add(o)
    for group in by_school.values():
        for a in group:
            for b in group:
                if a != b:
                    precluded[a].add(b)

    def conflict(a, b):
        return b in precluded[a] or a in precluded[b]

    entry_by_id = {}
    for e in ents:
        entry_by_id[e] = {
            "opponent": 0,
            "sidedue": sidedue[e],
            "wins": wins[e],
            "code": str(e),
            "school": school_key(e),
            "seed": seed[e],
            "seed_nowins": seed[e],   # order_entries with skip_wins is not
                                      # computed by this port; only consulted
                                      # when powermatch = "seed".
            "SOP": SOP[e],
            "oppseed": oppseed[e],
            "opp_wins": sum(st.wins[o] for o in st.opponents[e]),
            "bracket": wins[e],
            "pullup": netpullup[e],
        }
    prec = {a: {b: 1 for b in bs} for a, bs in precluded.items() if bs}

    # ---- pair_debate.mas:272-328, BYE PROCESSING -----------------------------
    # `$entry_count` is `keys %entry_by_id` at :167 -- the field BEFORE the bye
    # is inserted -- and every field the bye carries is derived from it.
    # pair_core already knows how to ASSIGN a -1 (:1318-1326); what was missing
    # is anything that ever CREATES one, because goals.py only ever handed this
    # function an even field. See ITERATIONS batch 20.
    bye_added = False
    entry_count = len(ents)
    if entry_count % 2:
        bye_added = True
        # :278-285 / :301-304. $top_ofer_seed starts at 999 and is only lowered
        # inside `if ($round->type eq "highlow")`, so under highhigh the bye
        # keeps seed = entry_count + 1 (the worst) and under highlow it takes
        # the best seed in the field minus one.
        if high_high:
            bseed = entry_count + 1
        else:
            # :278 initialises $top_ofer_seed to 999 and only ever lowers it, so
            # the literal is a CEILING, not just a starting value. Dense seeds
            # begin at 1 so it never binds here, but transcribing `min(seeds)`
            # alone would drop a bound the source has.
            bseed = min([999] + [seed[e] for e in ents]) - 1
        bsidedue = 0
        if side_locked:
            # :308-323. The aff/neg census runs over %entry_by_id, which at that
            # point contains -1 with an undef sidedue, so -1 does not count
            # itself. Default 2, flipped to 1 only when aff < neg.
            _aff = sum(1 for e in ents if sidedue[e] == 1)
            _neg = sum(1 for e in ents if sidedue[e] == 2)
            bsidedue = 1 if _aff < _neg else 2
        entry_by_id[-1] = {
            "opponent": 0,
            "sidedue": bsidedue,
            "wins": 0,
            "code": "Bye",
            # undef in the Perl. Every real entry carries a school id, so the
            # bye is the only member of the undef group; a unique sentinel
            # reproduces that without colliding with school_key's ("entry", e).
            "school": ("bye", -1),
            "seed": bseed,
            "seed_nowins": bseed,
            # :295-299, "these two prevent the bye from being pulled up unless
            # all else is bad bad bad".
            "oppseed": 1,
            "opp_wins": entry_count + 1,
            "SOP": entry_count * 2,          # :306, the worst SOP in the field
            "bracket": 0,
            "pullup": 0,                     # undef in the Perl -> 0 numerically
        }
        # make_pairing_hash.mas:302-306. An entry that has already had a bye is
        # precluded from it. Note the guard is on `$bye`/`$panel_bye` only: the
        # `not defined $opponent` arm of :302 enters the branch but sets NO
        # preclusion, so st.solo_bye must NOT be used here.
        _byeprec = st.byes if _BYEPREC_LOOSE else st.hard_bye
        for e in ents:
            if _byeprec[e]:
                prec.setdefault(e, {})[-1] = 1

    # ---- pair_debate.mas:335-366. Before pairing anything, the engine counts
    # each entry's possible opponents (`count_possible_opponents:1276-1324`,
    # called at :346 over a %bracket that :341-344 has filled with EVERY key
    # including the bye) and, if ANY entry has zero, it does not pair at all --
    # it prints "This can't be paired by normal means" and exits to disaster
    # mode. Counted, not acted on: routing to pair_round_powered here is a
    # behaviour change of unknown sign and wants its own measurement. A nonzero
    # count means we are confidently answering a question Tabroom declines.
    _pids = list(entry_by_id)
    _minposs = 999
    for _a in _pids:
        _c = 0
        for _b in _pids:
            if _a == _b:
                continue
            if _b in prec.get(_a, ()) or _a in prec.get(_b, ()):
                continue
            if side_locked and (entry_by_id[_a]["sidedue"]
                                == entry_by_id[_b]["sidedue"]):
                continue
            _c += 1
        if _c < _minposs:
            _minposs = _c
    if _minposs == 0:
        pair_core_bail_cases[0] += 1

    opponent = pair_core(
        entry_by_id, prec, side_locked,
        "highhigh" if high_high else "highlow",
        powermatch_method=cfg.powermatch or "sop",
        pullup_method=cfg.pullup_method or "sop",
        pullup_repeat=bool(cfg.pullup_repeat) or _bbb,   # pair_debate.mas:36
        pullup_minimize=bool(cfg.pullup_minimize),
    )

    pairs, seen = [], set()
    bye_to = None
    for e in ents:
        o = opponent[e]
        if o == -1:
            bye_to = e
            continue
        if o in (0, -999) or e in seen or o in seen or o not in opponent:
            continue
        seen.add(e)
        seen.add(o)
        pairs.append((e, o))
    out = {"decisions": len(pairs), "choice_ties": 0,
           "order_ties": 0, "n": nents,
           "bye_added": bye_added, "bye": bye_to}
    if _PRDEBUG:
        out["ebi"] = entry_by_id
        out["opp"] = opponent
        out["prec"] = prec
    return pairs, out


pair_round = pair_round_debate


def bracket_size(n):
    """Round a field up to the next power of two (break_debate.mhtml:810-821).

    Returns None for n <= 1, matching the Perl's bare `return`.
    """
    if n <= 1:
        return None
    counter = 1
    while counter < n:
        counter *= 2
    return counter


def break_field(order, start=1, end=None, ineligible=()):
    """Cut an ordered entry list down to {seed: entry} (break_debate.mhtml:226-240).

    Seeds are a dense counter, not the entry's prelim place: `$breaks{$count}`
    at :234, with `next if $ineligibles->{$entry}` (:232) skipping entries that
    carry the `no_elims` setting *before* the counter is touched, so a team that
    declines elims does not consume a seed.
    """
    ineligible = set(ineligible)
    breaks = {}
    count = 1
    for entry in order:
        if entry in ineligible:
            continue
        if count > (end if end is not None else len(order)):
            break
        if count >= start:
            breaks[count] = entry
        count += 1
    return breaks


def elim_bracket(breaks):
    """Pair a seeded field into an elim round (break_debate.mhtml:352-398).

    `breaks` maps seed -> entry. For the first elim those seeds come from
    break_field; elim to elim they are the inherited `panel.bracket` of the
    debate each winner won (:244-273), which is why they are passed in rather
    than recomputed.

    Returns (debates, byes):
      debates  {bracket: (aff, neg)} - bracket is min(seed, opponent) per :380,
               and aff is the *worse* seed because :385-386 stores the entry
               reached first (the better seed, since we walk seeds ascending)
               in slot 1 and its opponent in slot 0, which :579-580 reads as
               aff = slot 0. round_elim_dueaff may then swap them.
      byes     {bracket: entry} - seeds whose complement does not exist. They
               are the top seeds, since their complements are the missing low
               ones.
    """
    num_winners = len(breaks)
    target_bracket = bracket_size(num_winners)
    if not target_bracket:
        return {}, {}
    master_seed = target_bracket + 1

    debates, byes, done = {}, {}, set()
    for seed in sorted(breaks):
        entry = breaks[seed]
        if entry in done:
            continue
        done.add(entry)
        target = master_seed - seed
        debate_seed = min(seed, target)
        if breaks.get(target) is not None and target != seed:
            debates[debate_seed] = (breaks[target], entry)
            done.add(breaks[target])
        else:
            if debate_seed < 1:
                debate_seed = seed
            byes[debate_seed] = entry
    return debates, byes
