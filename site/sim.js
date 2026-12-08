/* NPDLSim -- tournament simulator and partner optimizer, running in the browser.

   This is the JS twin of npdl_elo/sim.py and npdl_elo/partner.py. Read the long
   comment at the top of sim.py first; it explains WHY the pairing here is a
   simplified cousin of tabsim.py rather than a port of it, and why every random
   draw goes through the same mulberry32 generator instead of Math.random. This
   file changes nothing about that design -- it exists only because the browser
   cannot run sim.py, and every difference from it is a bug, not a choice.

   Dependency-free on purpose: this loads on the tournament and roster panels
   the same way search.js loads on every panel, a plain <script> before the app
   boots, so it cannot pull in a bundler or an npm package. See site/README.md.

   node tools/sim_conformance.js reads this file with `global.window = {}` and
   diffs it against sim.py -- see that file for how to run it directly.
*/
(function () {
  'use strict';
  var MASK32 = 0xFFFFFFFF;

  // ---- mulberry32, identical to npdl_elo.sim.Rng -----------------------------
  function Rng(seed) {
    this.state = seed >>> 0;
  }
  Rng.prototype.nextFloat = function () {
    this.state = (this.state + 0x6D2B79F5) >>> 0;
    var a = this.state;
    var t = Math.imul(a ^ (a >>> 15), a | 1);
    t = (t + Math.imul(t ^ (t >>> 7), t | 61)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  Rng.prototype.shuffle = function (items) {
    var out = items.slice();
    for (var i = out.length - 1; i > 0; i--) {
      var j = Math.floor(this.nextFloat() * (i + 1));
      if (j > i) j = i;
      var tmp = out[i]; out[i] = out[j]; out[j] = tmp;
    }
    return out;
  };
  Rng.prototype.noise = function (n) {
    n = n || 4;
    var total = 0.0;
    for (var i = 0; i < n; i++) total += this.nextFloat();
    return total - n / 2.0;
  };

  // ---- the engine's own formulas, inlined (ratings.py: expected, team_strength) --
  var SCALE = 400.0;
  var EXP_LIMIT = 300.0;

  function expected(ratingGov, ratingOpp, sideAdv) {
    var d = (ratingOpp - ratingGov - sideAdv) / SCALE;
    if (d >= EXP_LIMIT) return 0.0;
    if (d <= -EXP_LIMIT) return 1.0;
    return 1.0 / (1.0 + Math.pow(10.0, d));
  }

  function teamStrength(ratingsList, alpha) {
    var n = ratingsList.length;
    if (n === 2) {
      var a = ratingsList[0], b = ratingsList[1];
      return a >= b ? alpha * a + (1.0 - alpha) * b : alpha * b + (1.0 - alpha) * a;
    }
    if (n === 1) return ratingsList[0];
    var sum = 0.0;
    for (var i = 0; i < n; i++) sum += ratingsList[i];
    return sum / n;
  }

  function nextPow2(n) {
    var p = 1;
    while (p < n) p *= 2;
    return p;
  }

  function bracketSeedOrder(size) {
    var seeds = [1, 2];
    while (seeds.length < size) {
      var m = seeds.length * 2 + 1;
      var next = [];
      for (var i = 0; i < seeds.length; i++) { next.push(seeds[i]); next.push(m - seeds[i]); }
      seeds = next;
    }
    return seeds.slice(0, size);
  }

  // ---- field resolution: {id, rating} or {id, persons:[pid,pid2]} ------------
  function resolveField(field, ratings, partnerAlpha) {
    var out = [];
    var seen = {};
    for (var i = 0; i < field.length; i++) {
      var t = field[i];
      var r;
      if (t.rating !== undefined && t.rating !== null) {
        r = Number(t.rating);
      } else {
        var persons = t.persons || [];
        if (!persons.length) throw new Error('team ' + t.id + ' has neither rating nor persons');
        if (!ratings) throw new Error('field uses persons but no ratings map was given');
        var vals = [];
        for (var k = 0; k < persons.length; k++) {
          var pid = persons[k];
          if (!(pid in ratings)) throw new Error('no rating for person id ' + pid);
          vals.push(Number(ratings[pid]));
        }
        r = teamStrength(vals, partnerAlpha);
      }
      if (seen[t.id]) throw new Error('duplicate team id in field: ' + t.id);
      seen[t.id] = true;
      out.push({ id: t.id, rating: r, persons: t.persons || [] });
    }
    return out;
  }

  // ---- one round of power pairing --------------------------------------------
  // Mirrors npdl_elo.sim._pair_round exactly: bracket by wins (pulling up from
  // below to fill an odd bracket), literal high-low within a bracket, no
  // rematches ever, side lock relaxed only as a last resort. See sim.py's
  // module docstring for what real tabsim.py has that this deliberately drops.
  function pairRound(n, wins, speaks, coinflip, met, prevSide, sideLocked) {
    var order = [];
    for (var i = 0; i < n; i++) order.push(i);
    order.sort(function (x, y) {
      if (wins[x] !== wins[y]) return wins[y] - wins[x];
      if (speaks[x] !== speaks[y]) return speaks[y] - speaks[x];
      return coinflip[x] - coinflip[y];
    });
    var seedRank = new Array(n);
    for (var r = 0; r < n; r++) seedRank[order[r]] = r;

    var brackets = [];
    var idx = 0;
    while (idx < n) {
      var w = wins[order[idx]];
      var j = idx;
      while (j < n && wins[order[j]] === w) j++;
      var members = order.slice(idx, j);
      var k = j;
      while (members.length % 2 === 1 && k < n) { members.push(order[k]); k++; }
      brackets.push(members);
      idx = k;
    }

    var bye = null;
    if (brackets.length && brackets[brackets.length - 1].length % 2 === 1) {
      bye = brackets[brackets.length - 1].pop();
    }

    var paired = new Array(n).fill(false);
    var pairs = [];
    var relaxedSide = 0, relaxedRematch = 0;
    for (var bi = 0; bi < brackets.length; bi++) {
      var mem = brackets[bi].slice().sort(function (x, y) { return seedRank[x] - seedRank[y]; });
      var fwd = mem;
      var rev = mem.slice().reverse();
      for (var fi = 0; fi < fwd.length; fi++) {
        var a = fwd[fi];
        if (paired[a]) continue;
        var chosen = null;
        for (var pass = 0; pass < 2 && chosen === null; pass++) {
          var relaxSide = pass === 1;
          for (var ri = 0; ri < rev.length; ri++) {
            var b = rev[ri];
            if (b === a || paired[b]) continue;
            if (met[a].has(b)) continue;
            if (sideLocked && !relaxSide && prevSide[a] && prevSide[b] && prevSide[a] === prevSide[b]) continue;
            chosen = b;
            break;
          }
          if (chosen !== null && relaxSide) relaxedSide++;
        }
        if (chosen === null) {
          for (var ri2 = 0; ri2 < rev.length; ri2++) {
            var b2 = rev[ri2];
            if (b2 === a || paired[b2]) continue;
            chosen = b2;
            relaxedRematch++;
            break;
          }
        }
        if (chosen === null) continue;
        paired[a] = paired[chosen] = true;
        pairs.push([a, chosen]);
      }
    }
    return { pairs: pairs, byes: bye === null ? [] : [bye], relaxedSide: relaxedSide, relaxedRematch: relaxedRematch };
  }

  function assignSides(pairs, prevSide, sideLocked, rng) {
    var out = [];
    for (var i = 0; i < pairs.length; i++) {
      var a = pairs[i][0], b = pairs[i][1];
      var dueA = sideLocked ? prevSide[a] : undefined;
      var dueB = sideLocked ? prevSide[b] : undefined;
      var wantA = (dueA === 1 || dueA === 2) ? ((dueA % 2) + 1) : null;
      var wantB = (dueB === 1 || dueB === 2) ? ((dueB % 2) + 1) : null;
      var gov, opp;
      if (wantA && wantB && wantA !== wantB) {
        if (wantA === 1) { gov = a; opp = b; } else { gov = b; opp = a; }
      } else if (wantA) {
        if (wantA === 1) { gov = a; opp = b; } else { gov = b; opp = a; }
      } else if (wantB) {
        if (wantB === 1) { gov = b; opp = a; } else { gov = a; opp = b; }
      } else {
        if (rng.nextFloat() < 0.5) { gov = a; opp = b; } else { gov = b; opp = a; }
      }
      out.push([gov, opp]);
      prevSide[gov] = 1;
      prevSide[opp] = 2;
    }
    return out;
  }

  // ---- the public entry point -------------------------------------------------
  function simulate(field, ratings, numPrelims, breakSize, params, nSims, seed) {
    var sideAdv = Number((params && params.side_adv) || 0.0);
    var partnerAlpha = params && params.partner_alpha !== undefined ? Number(params.partner_alpha) : 0.5;
    var teams = resolveField(field, ratings, partnerAlpha);
    teams.sort(function (x, y) {
      if (typeof x.id === 'number' && typeof y.id === 'number') return x.id - y.id;
      return String(x.id) < String(y.id) ? -1 : String(x.id) > String(y.id) ? 1 : 0;
    });
    var n = teams.length;
    if (n < 2) throw new Error('field must have at least two teams');
    if (breakSize < 2 || breakSize > n) throw new Error('break_size must be between 2 and the field size');
    var ratingsArr = teams.map(function (t) { return t.rating; });
    var bracketPow2 = nextPow2(breakSize);
    var elimRounds = Math.round(Math.log2(bracketPow2));
    var seedOrder = bracketSeedOrder(bracketPow2);

    var rng = new Rng(seed);
    var broke = new Array(n).fill(0);
    var prelimWinSum = new Array(n).fill(0.0);
    var depthCounts = [];
    for (var i0 = 0; i0 < n; i0++) depthCounts.push(new Array(elimRounds + 2).fill(0));
    var tri = (n * (n - 1)) / 2;
    var meetCounts = new Array(tri).fill(0);
    function triIndex(a, b) {
      if (a > b) { var tmp = a; a = b; b = tmp; }
      return a * (2 * n - a - 1) / 2 + (b - a - 1);
    }

    for (var s = 0; s < nSims; s++) {
      var wins = new Array(n).fill(0);
      var speaks = new Array(n).fill(0.0);
      var met = [];
      for (var mi = 0; mi < n; mi++) met.push(new Set());
      var prevSide = {};

      for (var rnd = 1; rnd <= numPrelims; rnd++) {
        var sideLocked = (rnd % 2 === 0);
        var coinflip = [];
        for (var ci = 0; ci < n; ci++) coinflip.push(rng.nextFloat());
        var result = pairRound(n, wins, speaks, coinflip, met, prevSide, sideLocked);
        var sided = assignSides(result.pairs, prevSide, sideLocked, rng);
        for (var pi = 0; pi < sided.length; pi++) {
          var gov = sided[pi][0], opp = sided[pi][1];
          met[gov].add(opp);
          met[opp].add(gov);
          var p = expected(ratingsArr[gov], ratingsArr[opp], sideAdv);
          var govWins = rng.nextFloat() < p;
          if (govWins) wins[gov] += 1; else wins[opp] += 1;
          var baseG = ratingsArr[gov] / 100.0 + (govWins ? 0.5 : 0.0);
          var baseO = ratingsArr[opp] / 100.0 + (govWins ? 0.0 : 0.5);
          speaks[gov] += baseG + rng.noise();
          speaks[opp] += baseO + rng.noise();
        }
        for (var byi = 0; byi < result.byes.length; byi++) {
          var bteam = result.byes[byi];
          var priorRounds = rnd - 1;
          var credit = priorRounds ? (speaks[bteam] / priorRounds) : (ratingsArr[bteam] / 100.0);
          wins[bteam] += 1;
          speaks[bteam] += credit;
        }
      }

      var finalTiebreak = [];
      for (var fi2 = 0; fi2 < n; fi2++) finalTiebreak.push(rng.nextFloat());
      var prelimOrder = [];
      for (var pi2 = 0; pi2 < n; pi2++) prelimOrder.push(pi2);
      prelimOrder.sort(function (x, y) {
        if (wins[x] !== wins[y]) return wins[y] - wins[x];
        if (speaks[x] !== speaks[y]) return speaks[y] - speaks[x];
        return finalTiebreak[x] - finalTiebreak[y];
      });
      var qualifiers = prelimOrder.slice(0, breakSize);
      var metThisSim = [];
      for (var mj = 0; mj < n; mj++) metThisSim.push(new Array(n).fill(false));
      for (var a0 = 0; a0 < n; a0++) {
        met[a0].forEach(function (b0) {
          if (b0 > a0) { metThisSim[a0][b0] = true; metThisSim[b0][a0] = true; }
        });
      }
      for (var wi = 0; wi < n; wi++) prelimWinSum[wi] += wins[wi];

      var slotTeam = seedOrder.map(function (sd) { return sd <= breakSize ? qualifiers[sd - 1] : null; });
      var depth = {};
      for (var qi = 0; qi < qualifiers.length; qi++) broke[qualifiers[qi]] += 1;
      var cur = slotTeam;
      var rnum = 1;
      while (cur.length > 1) {
        var nxt = [];
        for (var mk = 0; mk < cur.length; mk += 2) {
          var ea = cur[mk], eb = cur[mk + 1];
          if (ea === null && eb === null) { nxt.push(null); continue; }
          if (ea === null) { nxt.push(eb); continue; }
          if (eb === null) { nxt.push(ea); continue; }
          metThisSim[ea][eb] = true; metThisSim[eb][ea] = true;
          var gov2, opp2;
          if (rng.nextFloat() < 0.5) { gov2 = ea; opp2 = eb; } else { gov2 = eb; opp2 = ea; }
          var p2 = expected(ratingsArr[gov2], ratingsArr[opp2], sideAdv);
          var winner = rng.nextFloat() < p2 ? gov2 : opp2;
          var loser = winner === ea ? eb : ea;
          depth[loser] = rnum;
          nxt.push(winner);
        }
        cur = nxt;
        rnum++;
      }
      if (cur.length && cur[0] !== null) depth[cur[0]] = rnum;

      for (var di = 0; di < n; di++) {
        var d = depth.hasOwnProperty(di) ? depth[di] : 0;
        depthCounts[di][d] += 1;
      }
      for (var ma = 0; ma < n; ma++) {
        for (var mb = ma + 1; mb < n; mb++) {
          if (metThisSim[ma][mb]) meetCounts[triIndex(ma, mb)] += 1;
        }
      }
    }

    var ids = teams.map(function (t) { return t.id; });
    var nF = nSims;
    var meetProb = [];
    for (var mr = 0; mr < n; mr++) meetProb.push(new Array(n).fill(0.0));
    for (var pa = 0; pa < n; pa++) {
      for (var pb = pa + 1; pb < n; pb++) {
        var pv = meetCounts[triIndex(pa, pb)] / nF;
        meetProb[pa][pb] = pv; meetProb[pb][pa] = pv;
      }
    }

    return {
      n_sims: nSims,
      num_prelims: numPrelims,
      break_size: breakSize,
      elim_rounds: elimRounds,
      teams: ids,
      break_prob: broke.map(function (c) { return c / nF; }),
      expected_prelim_wins: prelimWinSum.map(function (c) { return c / nF; }),
      elim_depth_dist: depthCounts.map(function (row) { return row.map(function (c) { return c / nF; }); }),
      meet_prob: meetProb
    };
  }

  // ---- partner optimizer -------------------------------------------------------
  // Predicted team rating for a candidate pair. tools/partner_synergy_check.py
  // measured whether a pair's own historical synergy (their partnership
  // rating minus what team_strength of their two individuals predicts)
  // forecasts anything about the NEXT season for that same pair: r = 0.040
  // over 342 observations, 95% CI [-0.065, 0.139] -- includes zero. That is
  // noise, not signal, so `synergy` defaults to 0 here and callers building
  // the optimizer's weight function should leave it at 0. Synergy is still
  // worth SHOWING for a pair that already exists (see npdl_elo/partner.py's
  // pair_synergy) -- it just should not steer which pairing gets recommended.
  function predictPairRating(ratingA, ratingB, partnerAlpha, synergy) {
    return teamStrength([ratingA, ratingB], partnerAlpha) + (synergy || 0.0);
  }

  // Exact max-weight matching by bitmask DP, honouring forced pairs and a
  // forbidden set -- the twin of npdl_elo.partner._best_matching. O(n * 2^n):
  // exact for a roster up to about 20 instantly, and up to the stated ceiling
  // of 30 in a few seconds -- see partner.py's module docstring for the
  // complexity bound and why Blossom was not implemented (a roster is a
  // complete graph, every pair is a legal candidate, so there are no
  // forbidden edges for Blossom's odd-cycle handling to earn its keep over a
  // plain DP).
  function canon(a, b) { return a < b ? a + ',' + b : b + ',' + a; }

  function bestMatching(ids, weightFn, forced, forbidden) {
    forced = forced || [];
    forbidden = forbidden || {};
    var forcedPeople = {};
    for (var fi = 0; fi < forced.length; fi++) { forcedPeople[forced[fi][0]] = true; forcedPeople[forced[fi][1]] = true; }
    var free = ids.filter(function (i) { return !forcedPeople[i]; });
    var n = free.length;
    if (n === 0) return { freeTotal: 0.0, pairs: forced.slice(), leftover: null };
    function w(a, b) { return forbidden[canon(a, b)] ? -Infinity : weightFn(a, b); }
    var full = (1 << n) - 1;
    var dp = new Array(1 << n).fill(-Infinity);
    var choice = new Array(1 << n).fill(null);
    dp[0] = 0;
    for (var mask = 0; mask <= full; mask++) {
      if (dp[mask] === -Infinity) continue;
      var i = -1;
      for (var b = 0; b < n; b++) { if (!(mask & (1 << b))) { i = b; break; } }
      if (i === -1) continue;
      for (var j = i + 1; j < n; j++) {
        if (mask & (1 << j)) continue;
        var wt = w(free[i], free[j]);
        if (wt === -Infinity) continue;
        var nmask = mask | (1 << i) | (1 << j);
        var cand = dp[mask] + wt;
        if (cand > dp[nmask]) { dp[nmask] = cand; choice[nmask] = [i, j]; }
      }
      if (n % 2 === 1) {
        var nmask2 = mask | (1 << i);
        if (dp[mask] > dp[nmask2]) { dp[nmask2] = dp[mask]; choice[nmask2] = [i, i]; }
      }
    }
    if (dp[full] === -Infinity) return null;
    var pairs = forced.slice();
    var leftover = null;
    var m = full;
    while (m) {
      var c = choice[m];
      var i2 = c[0], j2 = c[1];
      if (i2 === j2) leftover = free[i2]; else pairs.push([free[i2], free[j2]]);
      m &= ~((1 << i2) | (1 << j2));
    }
    return { freeTotal: dp[full], pairs: pairs, leftover: leftover };
  }

  function solve(ids, weightFn, forced, forbidden) {
    var r = bestMatching(ids, weightFn, forced, forbidden);
    if (r === null) return null;
    var forcedTotal = 0;
    for (var i = 0; i < forced.length; i++) forcedTotal += weightFn(forced[i][0], forced[i][1]);
    return { total: r.freeTotal + forcedTotal, pairs: r.pairs, leftover: r.leftover };
  }

  function sortedPairs(pairs) {
    return pairs.map(function (p) { return p[0] < p[1] ? p : [p[1], p[0]]; })
      .sort(function (a, b) { return a[0] - b[0] || a[1] - b[1]; });
  }

  function optimalPairing(rosterIds, weightFn) {
    var r = solve(rosterIds, weightFn, [], {});
    if (r === null) return { total: null, pairs: [], unpaired: rosterIds.slice() };
    return { total: r.total, pairs: sortedPairs(r.pairs), unpaired: r.leftover === null ? [] : [r.leftover] };
  }

  // Murty's ranking algorithm on top of the DP: the true top-K distinct
  // matchings, not a greedy approximation. Mirrors npdl_elo.partner.top_k_pairings.
  function topKPairings(rosterIds, weightFn, k) {
    k = k || 5;
    var heap = []; // simple array; k and the branching factor are small enough not to need a real heap
    var seen = {};
    var results = [];
    function sig(pairs) { return sortedPairs(pairs).map(function (p) { return p[0] + ':' + p[1]; }).join('|'); }
    function push(forced, forbidden) {
      var r = solve(rosterIds, weightFn, forced, forbidden);
      if (r === null) return;
      heap.push({ total: r.total, forced: forced, forbidden: forbidden, pairs: r.pairs, leftover: r.leftover, sig: sig(r.pairs) });
    }
    push([], {});
    while (heap.length && results.length < k) {
      heap.sort(function (a, b) { return b.total - a.total; });
      var top = heap.shift();
      if (seen[top.sig]) continue;
      seen[top.sig] = true;
      results.push({ total: top.total, pairs: sortedPairs(top.pairs), unpaired: top.leftover === null ? [] : [top.leftover] });
      var forcedSet = {};
      for (var fi2 = 0; fi2 < top.forced.length; fi2++) forcedSet[canon(top.forced[fi2][0], top.forced[fi2][1])] = true;
      var newly = top.pairs.filter(function (p) { return !forcedSet[canon(p[0], p[1])]; });
      newly = sortedPairs(newly);
      var prefix = top.forced.slice();
      for (var ni = 0; ni < newly.length; ni++) {
        var p = newly[ni];
        var childForbidden = {};
        for (var key in top.forbidden) childForbidden[key] = true;
        childForbidden[canon(p[0], p[1])] = true;
        push(prefix.slice(), childForbidden);
        prefix.push(p);
      }
    }
    return results;
  }

  var NPDLSim = {
    Rng: Rng,
    expected: expected,
    teamStrength: teamStrength,
    nextPow2: nextPow2,
    bracketSeedOrder: bracketSeedOrder,
    resolveField: resolveField,
    pairRound: pairRound,
    assignSides: assignSides,
    simulate: simulate,
    predictPairRating: predictPairRating,
    optimalPairing: optimalPairing,
    topKPairings: topKPairings
  };

  if (typeof window !== 'undefined') window.NPDLSim = NPDLSim;
  if (typeof module !== 'undefined' && module.exports) module.exports = NPDLSim;
})();
