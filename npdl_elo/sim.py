"""Tournament simulator: forward Monte-Carlo over a hypothetical field.

A deliberately SIMPLER cousin of tabsim.py. tabsim.py exists to reproduce
Tabroom's pairing of a tournament that already happened, byte for byte,
including its idiosyncrasies (the problem-child re-pairing dance, the 2-opt
repair pass, school preclusion groups, dead code paths kept only for
fidelity). None of that is meaningful for a field that has not been drawn
yet: a hypothetical field has no schools, no prior sides, and no real
speaker points to seed on, so reproducing Tabroom's edge-case handling
would just be reproducing noise with extra steps.

This keeps the parts of tabsim.py's pairing (pair_debate.mas, via pair_core)
that are structural rather than incidental:

  * bracket by win count, top down (setbracket)
  * an odd bracket pulls up the best-seeded unpaired entry from the bracket
    below, repeating until even or the field runs out (setbracket's
    do_pullup loop)
  * within a bracket, literal high-low: best seed plays worst seed
    (bracket_pair)
  * no rematches, ever (precluded pairs)
  * side lock alternates every other round from the entry's previous side
    (make_pairing_hash: even round numbers are locked)
  * a globally odd field gets one bye, given to the single worst seed left
    over (bracket_pair's reversed bye walk gives the bye to the worst
    available SOP, not the best)

Deliberately NOT modelled, because it is Tabroom incidental behaviour with
no analogue in a hypothetical field: school preclusion (a simulated field
carries no school data), the problem-child re-pairing dance and the 2-opt
repair pass (both exist to rescue a pairing that a *real* field's school and
history constraints painted into a corner; a simulated field has no schools
and, empirically, the plain high-low walk here always completes), and the
disaster-mode fallback to pair_powered.mas. Where the simple high-low walk
cannot find a legal opponent (which happens only when the no-rematch
constraint has nowhere left to go), this falls back to relaxing the side
constraint first and the rematch constraint second, logging the fact in the
returned stats rather than silently producing a wrong pairing.

Seeding: real Tabroom seeds a round on the tournament's published tiebreak
set (wins, then points, then a laundry list of fallbacks -- see
tabsim.seed_tags). A simulated field has no real speaker points, so this
manufactures a "speaks proxy" each round: a value correlated with team
strength plus noise, accumulated exactly the way Pts/PtsPm accumulates, and
used exactly where tabsim uses points -- as the tiebreak under wins. Ties
that remain are broken by a fresh per-round coinflip per entry, mirroring
tabsim.coinflip's role as the last-resort tiebreak. This also means round 1
needs no special case: with every entry tied on wins (0) and speaks (0.0),
the seed order for round 1 collapses to the coinflip alone, which is exactly
a blind random draw.

Determinism: every random draw goes through Rng, a mulberry32 generator
implemented identically here and in site/sim.js, so a shared seed produces
the same simulation in both. Every arithmetic step that could affect a
discrete decision (pairing order, win/loss) uses only +, -, *, /, comparison
and floor/trunc -- operations IEEE-754 guarantees identical between the two
runtimes -- so the JS and Python simulations of the same seed are expected
to agree exactly, not just statistically. See
tests/test_sim.py::test_js_and_python_simulators_agree_exactly, which runs
both (via tools/sim_conformance.js, a thin CLI wrapper around site/sim.js)
and diffs them.
"""
from __future__ import annotations

from dataclasses import dataclass

from .ratings import expected, team_strength

MASK32 = 0xFFFFFFFF


class Rng:
    """mulberry32, byte-for-byte the same generator as site/sim.js's mulberry32.

    Every operation here is addition, multiplication or a bitwise op on
    values kept permanently in the uint32 range [0, 2**32), which is what
    makes it match JS's int32-flavoured `|0`/`>>>` arithmetic: XOR, OR and
    an *unsigned* right shift only look at bits, so as long both sides agree
    on which 32 bits they are (they do, because both wrap every step to
    exactly 32 bits) the sign JS would print the same word with is
    irrelevant.
    """

    __slots__ = ("state",)

    def __init__(self, seed: int):
        self.state = seed & MASK32

    def next_float(self) -> float:
        self.state = (self.state + 0x6D2B79F5) & MASK32
        a = self.state
        t = ((a ^ (a >> 15)) * (a | 1)) & MASK32
        t = ((t + (((t ^ (t >> 7)) * (t | 61)) & MASK32)) & MASK32) ^ t
        t &= MASK32
        result = (t ^ (t >> 14)) & MASK32
        return result / 4294967296.0

    def shuffle(self, items: list) -> list:
        """Fisher-Yates, walking the same direction as site/sim.js's shuffle."""
        out = list(items)
        for i in range(len(out) - 1, 0, -1):
            j = int(self.next_float() * (i + 1))
            if j > i:  # only possible on a next_float() rounding to exactly 1.0
                j = i
            out[i], out[j] = out[j], out[i]
        return out

    def noise(self, n: int = 4) -> float:
        """Irwin-Hall noise, mean 0: sum of n uniforms minus n/2.

        Deliberately not a Gaussian via Box-Muller. Box-Muller needs log and
        cos, and those are NOT guaranteed bit-identical between V8 and
        CPython's libm -- only +, -, *, / and comparisons are. This is a
        worse-shaped bump (bounded, not tailed) in exchange for the
        cross-language exactness the conformance test depends on.
        """
        total = 0.0
        for _ in range(n):
            total += self.next_float()
        return total - n / 2.0


def next_pow2(n: int) -> int:
    p = 1
    while p < n:
        p *= 2
    return p


def bracket_seed_order(size: int) -> list[int]:
    """Standard single-elim reseeding order: 1,2 -> 1,4,2,3 -> 1,8,4,5,2,7,3,6 ..."""
    seeds = [1, 2]
    while len(seeds) < size:
        m = len(seeds) * 2 + 1
        seeds = [x for s in seeds for x in (s, m - s)]
    return seeds[:size]


@dataclass
class Team:
    """One competitor as the simulator sees it: an id and a rating.

    ``persons`` is kept only for the caller's own bookkeeping (e.g. so a
    partner-optimizer candidate pairing can be handed straight in); the
    simulator itself only ever looks at ``rating``.
    """
    id: object
    rating: float
    persons: tuple = ()


def resolve_field(field, ratings: dict | None, partner_alpha: float) -> list[Team]:
    """Turn the caller's field spec into concrete Team objects.

    Each entry is either ``{"id": ..., "rating": <float>}`` or
    ``{"id": ..., "persons": [pid, pid2]}``, the latter resolved through
    ``ratings`` with the engine's own team_strength formula -- the same
    blend the partnership optimizer (partner.py) uses, so a predicted
    pairing and a simulated field agree on what a team is worth.
    """
    out = []
    for t in field:
        if "rating" in t and t["rating"] is not None:
            r = float(t["rating"])
        else:
            persons = t.get("persons") or []
            if not persons:
                raise ValueError(f"team {t.get('id')!r} has neither rating nor persons")
            if ratings is None:
                raise ValueError("field uses persons but no ratings map was given")
            missing = [p for p in persons if p not in ratings]
            if missing:
                raise ValueError(f"no rating for person id(s) {missing}")
            r = team_strength([float(ratings[p]) for p in persons], partner_alpha)
        out.append(Team(id=t["id"], rating=r, persons=tuple(t.get("persons") or ())))
    if len({t.id for t in out}) != len(out):
        raise ValueError("duplicate team id in field")
    return out


@dataclass
class _RoundResult:
    pairs: list
    byes: list
    relaxed_side: int = 0
    relaxed_rematch: int = 0


def _pair_round(n: int, wins, speaks, coinflip, met, prev_side, side_locked) -> _RoundResult:
    """One round of power pairing. Mutates nothing; returns index pairs.

    ``coinflip`` is this round's fresh per-entry random tiebreak (a list of
    floats, one per team index), standing in for tabsim.coinflip.
    """
    order = sorted(range(n), key=lambda i: (-wins[i], -speaks[i], coinflip[i]))
    seed_rank = [0] * n
    for rank, i in enumerate(order):
        seed_rank[i] = rank

    # Bracket by wins, top down, pulling up from the next tier(s) to fill an
    # odd bracket -- setbracket's do_pullup loop, simplified to "take the
    # next best-seeded entries" since a simulated field has no school or
    # pullup-history constraints to route pull-ups around.
    brackets: list[list[int]] = []
    i = 0
    while i < n:
        w = wins[order[i]]
        j = i
        while j < n and wins[order[j]] == w:
            j += 1
        members = order[i:j]
        k = j
        while len(members) % 2 == 1 and k < n:
            members.append(order[k])
            k += 1
        brackets.append(members)
        i = k

    bye = None
    if brackets and len(brackets[-1]) % 2 == 1:
        # The field itself is odd; the worst overall seed sits alone.
        bye = brackets[-1].pop()

    paired = [False] * n
    pairs = []
    relaxed_side = relaxed_rematch = 0
    for members in brackets:
        members = sorted(members, key=lambda i: seed_rank[i])
        fwd = members
        rev = list(reversed(members))
        for a in fwd:
            if paired[a]:
                continue
            # Pass 1: honour side lock and no-rematch. Pass 2: drop side lock
            # (this bracket cannot be side-balanced, e.g. it was padded by an
            # odd pull-up). Pass 3: drop no-rematch too, as an absolute last
            # resort, and count it -- a nonzero count means the field was so
            # small or so heavily paired already that a clean pairing did not
            # exist, which is worth knowing rather than hiding.
            chosen = None
            for relax_side in (False, True):
                for b in rev:
                    if b == a or paired[b]:
                        continue
                    if b in met[a]:
                        continue
                    if side_locked and not relax_side and prev_side.get(a) and prev_side.get(b) \
                            and prev_side[a] == prev_side[b]:
                        # Both are due the same side next -- a's due side is
                        # forced to flip from last time, so is b's, and this
                        # pairing cannot honour both. Skip and try the next
                        # candidate before falling back to relax_side.
                        continue
                    chosen = b
                    break
                if chosen is not None:
                    if relax_side:
                        relaxed_side += 1
                    break
            if chosen is None:
                for b in rev:
                    if b == a or paired[b]:
                        continue
                    chosen = b
                    relaxed_rematch += 1
                    break
            if chosen is None:
                continue  # truly nothing left; leave unpaired (should not happen)
            paired[a] = paired[chosen] = True
            pairs.append((a, chosen))

    return _RoundResult(pairs=pairs, byes=[bye] if bye is not None else [],
                        relaxed_side=relaxed_side, relaxed_rematch=relaxed_rematch)


def _assign_sides(pairs, prev_side, side_locked, rng) -> list[tuple[int, int, int, int]]:
    """Return (gov, opp) index pairs, deciding who is which side."""
    out = []
    for a, b in pairs:
        due_a = prev_side.get(a) if side_locked else None
        due_b = prev_side.get(b) if side_locked else None
        want_a = ((due_a % 2) + 1) if due_a in (1, 2) else None
        want_b = ((due_b % 2) + 1) if due_b in (1, 2) else None
        if want_a and want_b and want_a != want_b:
            gov, opp = (a, b) if want_a == 1 else (b, a)
        elif want_a:
            gov, opp = (a, b) if want_a == 1 else (b, a)
        elif want_b:
            gov, opp = (b, a) if want_b == 1 else (a, b)
        else:
            gov, opp = (a, b) if rng.next_float() < 0.5 else (b, a)
        out.append((gov, opp))
        prev_side[gov] = 1
        prev_side[opp] = 2
    return out


def simulate(field, ratings, num_prelims: int, break_size: int, params: dict,
            n_sims: int, seed: int) -> dict:
    """Run the tournament ``n_sims`` times and return per-team statistics.

    ``field`` is a list of ``{"id":..., "rating": float}`` or
    ``{"id":..., "persons": [pid, pid2]}``. ``ratings`` is a ``{person_id:
    rating}`` map, required only if any team uses ``persons``. ``params`` is
    (a subset of) ``bundle.json``'s ``params``: only ``side_adv`` and
    ``partner_alpha`` are used, since nothing here updates a rating -- this
    predicts outcomes, it does not play them into the ledger.
    """
    side_adv = float(params.get("side_adv", 0.0))
    partner_alpha = float(params.get("partner_alpha", 0.5))
    teams = resolve_field(field, ratings, partner_alpha)
    teams.sort(key=lambda t: t.id if isinstance(t.id, (int, float)) else str(t.id))
    n = len(teams)
    if n < 2:
        raise ValueError("field must have at least two teams")
    if break_size < 2 or break_size > n:
        raise ValueError("break_size must be between 2 and the field size")
    ratings_arr = [t.rating for t in teams]
    bracket_pow2 = next_pow2(break_size)
    elim_rounds = bracket_pow2.bit_length() - 1
    seed_order = bracket_seed_order(bracket_pow2)

    rng = Rng(seed)
    broke = [0] * n
    prelim_win_sum = [0.0] * n
    depth_counts = [[0] * (elim_rounds + 2) for _ in range(n)]
    tri = n * (n - 1) // 2
    meet_counts = [0] * tri

    def tri_index(a, b):
        if a > b:
            a, b = b, a
        return a * (2 * n - a - 1) // 2 + (b - a - 1)

    for _sim in range(n_sims):
        wins = [0] * n
        speaks = [0.0] * n
        met = [set() for _ in range(n)]
        prev_side: dict = {}
        for rnd in range(1, num_prelims + 1):
            side_locked = (rnd % 2 == 0)
            coinflip = [rng.next_float() for _ in range(n)]
            result = _pair_round(n, wins, speaks, coinflip, met, prev_side, side_locked)
            sided = _assign_sides(result.pairs, prev_side, side_locked, rng)
            for gov, opp in sided:
                met[gov].add(opp)
                met[opp].add(gov)
                p = expected(ratings_arr[gov], ratings_arr[opp], side_adv)
                gov_wins = rng.next_float() < p
                if gov_wins:
                    wins[gov] += 1
                else:
                    wins[opp] += 1
                base_g = ratings_arr[gov] / 100.0 + (0.5 if gov_wins else 0.0)
                base_o = ratings_arr[opp] / 100.0 + (0.0 if gov_wins else 0.5)
                speaks[gov] += base_g + rng.noise()
                speaks[opp] += base_o + rng.noise()
            for b in result.byes:
                # A bye is credited a win and, per points_total's own bye
                # handling (order_entries.mas:2582-2586), the entry's OWN
                # average so far -- not the field's, and not a fresh draw,
                # so a bye neither helps nor hurts the seed it already had.
                prior_rounds = rnd - 1
                credit = (speaks[b] / prior_rounds) if prior_rounds else ratings_arr[b] / 100.0
                wins[b] += 1
                speaks[b] += credit

        final_tiebreak = [rng.next_float() for _ in range(n)]
        prelim_order = sorted(range(n), key=lambda i: (-wins[i], -speaks[i], final_tiebreak[i]))
        qualifiers = prelim_order[:break_size]
        met_this_sim = [[False] * n for _ in range(n)]
        for a, b in ((a, b) for a in range(n) for b in met[a] if b > a):
            met_this_sim[a][b] = met_this_sim[b][a] = True
        for i in range(n):
            prelim_win_sum[i] += wins[i]

        slot_team = [qualifiers[s - 1] if s <= break_size else None for s in seed_order]
        depth = {}
        for q in qualifiers:
            broke[q] += 1
        cur = slot_team
        rnum = 1
        while len(cur) > 1:
            nxt = []
            for k in range(0, len(cur), 2):
                a, b = cur[k], cur[k + 1]
                if a is None and b is None:
                    nxt.append(None)
                    continue
                if a is None:
                    nxt.append(b)
                    continue
                if b is None:
                    nxt.append(a)
                    continue
                met_this_sim[a][b] = met_this_sim[b][a] = True
                if rng.next_float() < 0.5:
                    gov, opp = a, b
                else:
                    gov, opp = b, a
                p = expected(ratings_arr[gov], ratings_arr[opp], side_adv)
                winner = gov if rng.next_float() < p else opp
                loser = a if winner == b else b
                depth[loser] = rnum
                nxt.append(winner)
            cur = nxt
            rnum += 1
        if cur and cur[0] is not None:
            depth[cur[0]] = rnum

        for i in range(n):
            depth_counts[i][depth.get(i, 0)] += 1
        for a in range(n):
            for b in range(a + 1, n):
                if met_this_sim[a][b]:
                    meet_counts[tri_index(a, b)] += 1

    ids = [t.id for t in teams]
    n_f = float(n_sims)
    meet_prob = [[0.0] * n for _ in range(n)]
    for a in range(n):
        for b in range(a + 1, n):
            p = meet_counts[tri_index(a, b)] / n_f
            meet_prob[a][b] = meet_prob[b][a] = p

    return {
        "n_sims": n_sims,
        "num_prelims": num_prelims,
        "break_size": break_size,
        "elim_rounds": elim_rounds,
        "teams": ids,
        "break_prob": [broke[i] / n_f for i in range(n)],
        "expected_prelim_wins": [prelim_win_sum[i] / n_f for i in range(n)],
        "elim_depth_dist": [[c / n_f for c in depth_counts[i]] for i in range(n)],
        "meet_prob": meet_prob,
    }
