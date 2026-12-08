/* Build window.RIV — the rivalry boards, upsets and giant killers.
 *
 * site/README.md's job 3, half of it. Both RIV and CIRC shipped as frozen
 * extracts from the design and were carried through unchanged, so those two
 * sections showed August 2026 while every other section moved; once the
 * database stopped being the scoped 12,388-debater one they carried person ids
 * this bundle does not have, and the build started dropping them rather than
 * naming the wrong pair with a straight face. Empty is honest, but it is still
 * empty.
 *
 * The README calls the blocker "round identity", and it is right that
 * `D.history` has none: a round is stored per PERSON, so a debater's partner is
 * not in their own row. It is recoverable, though, and exactly rather than
 * approximately — see `sides()` below. Where it is not, those rounds are
 * skipped and counted, not guessed at.
 *
 * What is NOT attempted here is reproducing the shipped snapshot. That was the
 * frame the README was written in — matching `sn` at 192 schools and `sp` at
 * 936 pairs — and it is the wrong bar for a regeneration: the snapshot
 * describes a different, smaller archive. What has to carry over is the RULES,
 * and the parameters the app prints in its own footnote (150-point upsets, a
 * 40-round gate, 12 chances to make the conversion board) are those rules.
 */
'use strict';

// The app prints these in its own explanatory footer, so they are the contract
// with the reader, not tunables: "upsets are 150+ points against · gated at 40
// rounds, and the conversion board also needs 12 chances".
const GIANT = 150;       // rating points against, for a round to be an upset
const GATE = 40;         // career rounds before a debater can make the boards
const CONV_MIN = 12;     // chances before a conversion RATE is worth printing
const SCHOOL_MIN = 20;   // meetings before a school pair is worth a cell
const MAX_SCHOOLS = 300; // sn is indexed as i*1024+j in `mx`; stay well under
const BOARD_KEEP = 400;  // pairs kept for the board; it shows at most 50

/** Which rounds each person played, as (tournament, label, opponent set). */
function roundKey(r) {
  return r[0] + '|' + r[1] + '|' + [...r[5]].sort((a, b) => a - b).join(',');
}

/* A round's two sides.
 *
 * Every round sits in each participant's history, and a person's own row names
 * their OPPONENTS but never their partner. Two people on the same side of the
 * same round therefore share a tournament, a round label and an opponent set —
 * that triple is the round's identity, and the people holding it are the side.
 *
 * The README's worry is real and is handled rather than ignored: the key loses
 * a pair who meet twice in the same round slot, which shows up here as three or
 * more people sharing one key. Those are dropped and counted, so a number that
 * cannot be trusted is never printed as though it could.
 */
function sides(history) {
  const byKey = new Map();
  for (const pid of Object.keys(history)) {
    const id = +pid;
    for (const r of history[pid]) {
      const k = roundKey(r);
      let a = byKey.get(k);
      if (!a) byKey.set(k, a = []);
      a.push(id);
    }
  }
  let ambiguous = 0;
  for (const [k, ids] of byKey) {
    if (ids.length > 2) { byKey.delete(k); ambiguous++; }
  }
  return { byKey, ambiguous };
}

function build(J) {
  const F = {}; J.debaters.fields.forEach((f, i) => F[f] = i);
  const S = {}; J.schools.fields.forEach((f, i) => S[f] = i);
  const T = {}; J.tournaments.fields.forEach((f, i) => T[f] = i);
  const hist = J.history;

  // Only people the page can actually resolve. The debaters table is filtered
  // to open division, so history carries person ids that have no row to render
  // - and naming someone the bundle cannot look up is the exact failure that
  // got the old snapshot dropped ("11 of 440 person ids are not in this
  // bundle"). Every id this file emits is checked against `known`.
  const known = new Set(J.debaters.rows.map(r => r[F.person_id]));
  const schoolOf = new Map();
  for (const r of J.debaters.rows) schoolOf.set(r[F.person_id], r[F.school] || '');
  const tourns = J.tournaments.rows;
  const { byKey, ambiguous } = sides(hist);

  /* ---- person pairs, upsets and giant-killing, in one pass -------------- */
  // A meeting appears in both participants' histories, so it is counted from
  // the lower id only — the same rule netEdges and AGG.rivalries already use.
  const pairs = new Map();
  const killer = new Map();          // pid -> [rounds, chances, kills]
  const ups = [];

  for (const pidStr of Object.keys(hist)) {
    const pid = +pidStr;
    const mine = killer.get(pid) || [0, 0, 0];
    for (const r of hist[pidStr]) {
      const opp = r[5] || [];
      const before = r[6], theirs = r[10], won = r[4] > 0.5;
      mine[0]++;
      // "Against" is the gap the debater faced, measured on the day.
      if (theirs - before >= GIANT) {
        mine[1]++;
        if (won) {
          mine[2]++;
          const side = byKey.get(roundKey(r));
          if (side && side.every(x => known.has(x)) && opp.every(x => known.has(x))) {
            const t = r[0] >= 0 ? tourns[r[0]] : null;
            ups.push([t ? t[T.date] : '', t ? t[T.name] : '', r[1], r[2] ? 1 : 0,
                      side.slice().sort((a, b) => a - b), opp.slice(),
                      Math.round(before), Math.round(theirs),
                      Math.round(theirs - before), Math.round(r[7] * 10) / 10]);
          }
        }
      }
      for (const o of opp) {
        if (pid >= o) continue;                 // count each meeting once
        if (!known.has(pid) || !known.has(o)) continue;
        const k = pid * 1e7 + o;
        let e = pairs.get(k);
        if (!e) pairs.set(k, e = { a: pid, b: o, n: 0, w: 0, s0: 9999, s1: 0, at: new Map() });
        e.n++; e.w += r[4];
        const t = r[0] >= 0 ? tourns[r[0]] : null;
        if (t) {
          const s = t[T.season];
          if (s < e.s0) e.s0 = s;
          if (s > e.s1) e.s1 = s;
          e.at.set(t[T.name], (e.at.get(t[T.name]) || 0) + 1);
        }
      }
    }
    killer.set(pid, mine);
  }

  // Upsets: biggest gap first. The app reads ups[0][8] as the scale maximum.
  ups.sort((x, y) => y[8] - x[8] || y[9] - x[9]);

  const gateCounts = {};
  for (const n of [3, 4, 5, 6, 8]) gateCounts[n] = 0;
  const pairRows = [];
  for (const e of pairs.values()) {
    for (const n of [3, 4, 5, 6, 8]) if (e.n >= n) gateCounts[n]++;
    if (e.n < 3) continue;
    let bestName = '', bestN = 0;
    for (const [name, c] of e.at) if (c > bestN) { bestN = c; bestName = name; }
    pairRows.push([e.a, e.b, Math.round(e.w * 10) / 10, e.n,
                   e.s0 === 9999 ? 0 : e.s0, e.s1, bestName, bestN]);
  }
  pairRows.sort((x, y) => y[3] - x[3] || x[0] - y[0]);
  const board = pairRows.slice(0, BOARD_KEEP);

  const killers = [];
  for (const [pid, k] of killer) {
    if (k[0] >= GATE && k[2] > 0 && known.has(pid))
      killers.push([pid, k[0], k[1], k[2]]);
  }
  killers.sort((a, b) => b[3] - a[3] || b[2] - a[2]);

  /* ---- schools -------------------------------------------------------- */
  // sn is the index space for `mx`, so it is bounded; the pools below only ever
  // draw from the strongest few dozen anyway.
  const schools = J.schools.rows
    .slice()
    .sort((a, b) => (b[S.rounds] || 0) - (a[S.rounds] || 0))
    .slice(0, MAX_SCHOOLS);
  const sn = schools.map(r => r[S.school]);
  const sr = schools.map(r => Math.round(r[S.rounds] || 0));
  const sIdx = new Map(sn.map((n, i) => [n, i]));

  /* School versus school, counted in ROUNDS and measured in ELO.
   *
   * Two things the first version got wrong, both caught in review.
   *
   * A 2v2 round makes FOUR person-pairs, so accumulating those made every cell
   * about four times the rounds actually debated - and the page prints the
   * number as rounds. Rounds are counted here instead, one per round, off the
   * same side reconstruction the upsets use.
   *
   * And `net` is what the matrix's "Elo flow" mode renders, so it has to be
   * rating rather than win margin. It is the rating the lower-indexed school's
   * debaters took out of those rounds - the sum of their per-round deltas -
   * which is what "flow" means and what rivVals' 90th-percentile scale expects.
   */
  const spMap = new Map();
  const seenRound = new Set();
  for (const pidStr of Object.keys(hist)) {
    for (const r of hist[pidStr]) {
      const key = roundKey(r);
      const side = byKey.get(key);
      const opp = r[5] || [];
      if (!side || !opp.length || seenRound.has(key)) continue;
      // Once per round, from whichever side holds the lowest id in it.
      if (Math.min(...side) > Math.min(...opp)) continue;
      seenRound.add(key);

      const mine = new Set(side.map(x => sIdx.get(schoolOf.get(x)))
                               .filter(x => x !== undefined));
      const theirs = new Set(opp.map(x => sIdx.get(schoolOf.get(x)))
                                .filter(x => x !== undefined));
      // A round is evidence about a school PAIR only when each side is one
      // school; a mixed entry says nothing clean about either.
      if (mine.size !== 1 || theirs.size !== 1) continue;
      const A = [...mine][0], B = [...theirs][0];
      if (A === B) continue;

      const flip = A > B;
      const [i, j] = flip ? [B, A] : [A, B];
      const score = flip ? 1 - r[4] : r[4];
      const delta = flip ? -(r[7] || 0) : (r[7] || 0);
      const k = i * 1024 + j;
      let c = spMap.get(k);
      if (!c) spMap.set(k, c = { i, j, n: 0, w: 0, net: 0 });
      c.n++; c.w += score; c.net += delta;
    }
  }

  const sp = [], mx = [];
  for (const c of spMap.values()) {
    const net = Math.round(c.net);            // rating, not wins
    const w = Math.round(c.w * 10) / 10;
    mx.push([c.i, c.j, c.n, w, net]);
    if (c.n >= SCHOOL_MIN) {
      // z of the win share against a coin flip, which is how the imbalance
      // board sorts: a lopsided 200-round rivalry outranks a lopsided 20.
      const z = c.n ? Math.round((2 * c.w - c.n) / Math.sqrt(c.n) * 10) / 10 : 0;
      sp.push([c.i, c.j, c.n, w, net, z]);
    }
  }
  sp.sort((a, b) => b[2] - a[2]);
  mx.sort((a, b) => a[0] - b[0] || a[1] - b[1]);

  const top = (key, n) => schools
    .map((r, i) => [i, r[key] || 0])
    .sort((a, b) => b[1] - a[1])
    .slice(0, n)
    .map(x => x[0]);
  const pools = { rounds: top(S.rounds, 40), elo: top(S.top5_elo, 40),
                  deb: top(S.debaters, 40) };

  return {
    RIV: { giant: GIANT, schoolMin: SCHOOL_MIN, gate: GATE, convMin: CONV_MIN,
           gateCounts, pairs: board, sn, sr, pools, mx, sp,
           ups: ups.slice(0, 60), killers: killers.slice(0, 120) },
    stats: { pairs: pairs.size, board: board.length, ups: ups.length,
             killers: killers.length, schools: sn.length, sp: sp.length,
             mx: mx.length, ambiguousRounds: ambiguous },
  };
}

module.exports = { build, GIANT, GATE, CONV_MIN, SCHOOL_MIN };
