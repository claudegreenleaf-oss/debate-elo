/* Build window.CIRC — detected circuits, six degrees, bridge people, small world.

 * site/README.md's job 3, second half. `tools/page/app4.js` (`buildCircuits()`
 * and its helpers) is the browser-side original this ports: it runs live, in
 * the tab, scoped to whichever season is selected, and costs about two
 * seconds of the main thread each time the tab opens. This file runs the same
 * algorithms once, at build time, over the WHOLE career of every debater
 * (all time — the tab does not follow the season control, same reasoning as
 * Rivalries: a community detected on one season's rounds is not a circuit,
 * it is a snapshot), and writes the result the app decodes in `circ()`
 * (`site/src/index.dc.html`, class method) and renders in `circUI()`.
 *
 * The five things app4.js measures are ported near-verbatim (`circRandom`,
 * `circCsr`, `circBfs`, `circComponents`, `circClustering`, `circBrandesFrom`,
 * `circPartitionAgreement`, `circModularity`, `detectCommunities`) — same
 * algorithm, same fixed seeds, so a rerun on an unchanged bundle produces an
 * unchanged file. `site/README.md` is explicit that this is the right bar for
 * Louvain specifically ("mod should land near 0.6007 with about 12
 * communities" rather than the snapshot's exact labels) and the wrong one for
 * everything else here, which is exact arithmetic over a graph, not a
 * heuristic partition.
 *
 * Determinism, beyond the fixed seeds: node index 0..n-1 is assigned by
 * PERSON ID, ascending — not "first touched while scanning", which is what
 * the live in-browser version does (harmless there; the browser decoder
 * never assumes an order). The shipped encoding does assume one: `ids` is
 * delta-encoded ("ids[i] = ids[i-1] + delta[i], accumulated from 0"), which
 * is only a correct round trip if node index is non-decreasing in person id.
 * Sorting the id list is also simply the easiest way to satisfy "sort
 * everything you iterate over before it affects output".
 *
 * Encoding, reverse-engineered from the shipped decoder (`circ()` in
 * index.dc.html) rather than guessed:
 *   - VLQ base64: alphabet 'A'..'Z''a'..'z''0'..'9''+''/' (64 chars), 5 data
 *     bits per character low-to-high, bit 32 (0x20) means "more follows".
 *   - `ids`   delta-encoded, ascending.
 *   - `deg`   forward degree per node (edges to HIGHER-numbered neighbours
 *             only) — not delta-encoded, one value per node, same order as
 *             `ids`.
 *   - `adj`   one gap per forward edge, `cur = i` reset per node, so the
 *             first gap for node i is (first higher neighbour - i).
 *   - `meet`  three base64 characters per forward edge (NOT VLQ — a flat
 *             18-bit value, 6 bits per character, high group first),
 *             packing `(tournIndex<<7)|(roundNum<<3)|(elim<<2)|res`, `res`
 *             being round(score*2) from the LOWER node's own point of view
 *             (0 lost, 1 split, 2 won) — one chunk per entry in `adj`, same
 *             order.
 *   - `comm`  one base64 CHARACTER per node (not VLQ), the community's
 *             SIZE-RANKED slot (0 = biggest circuit) — the app colours by
 *             slot, and `groups[i].slot` must agree with this.
 */
'use strict';

const B64 = 'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/';

// Sampled Brandes sources for betweenness/small-world estimates. Same constant
// app4.js uses (CIRC_SOURCES) — exact betweenness is O(V*E), which is billions
// of edge visits on this graph, so this is a fixed-seed sample rather than an
// approximation that changes on every run.
const BRANDES_SOURCES = 300;
// A region only tells the "cohort not geography" story once it visibly
// dominates more than one detected circuit; below that a single big region
// naming one circuit is not a finding.
const SPLIT_MIN_SIZE = 50;
// "Best known" excludes anyone whose whole reputation is a handful of rounds,
// same floor app4.js uses.
const BEST_MIN_ROUNDS = 20;

/* ---------------- community detection: Louvain, multi-level ----------------
 * Ported from tools/page/app4.js detectCommunities/circModularity/circRandom
 * verbatim (same arithmetic, same seed 0x9E3779B9), because the seed and the
 * algorithm are the contract this file has to keep, not merely inspiration.
 */
function circRandom(seed) {
  let a = seed | 0;
  return () => {
    a = a + 0x6D2B79F5 | 0;
    let t = Math.imul(a ^ a >>> 15, 1 | a);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
}

function circModularity(n, edges, lab) {
  const deg = new Float64Array(n);
  let m2 = 0;
  for (const [a, b, w] of edges) {
    if (a === b) continue;
    deg[a] += w; deg[b] += w; m2 += 2 * w;
  }
  if (!m2) return 0;
  const tot = new Map(), inC = new Map();
  for (let i = 0; i < n; i++) tot.set(lab[i], (tot.get(lab[i]) || 0) + deg[i]);
  for (const [a, b, w] of edges) {
    if (a !== b && lab[a] === lab[b]) inC.set(lab[a], (inC.get(lab[a]) || 0) + 2 * w);
  }
  let Q = 0;
  for (const [k, t] of tot) Q += (inC.get(k) || 0) / m2 - (t / m2) ** 2;
  return Q;
}

function circCsr(n, edges) {
  const off = new Int32Array(n + 1);
  for (const e of edges) { off[e[0] + 1]++; off[e[1] + 1]++; }
  for (let i = 0; i < n; i++) off[i + 1] += off[i];
  const adj = new Int32Array(off[n]), wt = new Float64Array(off[n]), cur = off.slice(0, n);
  for (const [a, b, w] of edges) {
    adj[cur[a]] = b; wt[cur[a]++] = w;
    adj[cur[b]] = a; wt[cur[b]++] = w;
  }
  return { off, adj, wt };
}

function detectCommunities(n, edges) {
  if (!n) return { comm: new Int32Array(0), count: 0, modularity: 0 };
  const map = new Int32Array(n);
  for (let i = 0; i < n; i++) map[i] = i;
  let cn = n, ce = edges.filter(e => e[0] !== e[1]), self = new Float64Array(n);
  const rnd = circRandom(0x9E3779B9);

  for (let level = 0; level < 24; level++) {
    const { off, adj, wt } = circCsr(cn, ce);
    const k = new Float64Array(cn);
    let m2 = 0;
    for (let i = 0; i < cn; i++) {
      let s = self[i] * 2;
      for (let j = off[i]; j < off[i + 1]; j++) s += wt[j];
      k[i] = s; m2 += s;
    }
    if (m2 <= 0) break;

    const comm = new Int32Array(cn), tot = Float64Array.from(k);
    for (let i = 0; i < cn; i++) comm[i] = i;
    const order = new Int32Array(cn);
    for (let i = 0; i < cn; i++) order[i] = i;
    for (let i = cn - 1; i > 0; i--) {
      const j = (rnd() * (i + 1)) | 0, t = order[i]; order[i] = order[j]; order[j] = t;
    }
    const w2c = new Float64Array(cn), touched = new Int32Array(cn);
    for (let pass = 0; pass < 12; pass++) {
      let changed = 0;
      for (let oi = 0; oi < cn; oi++) {
        const i = order[oi], ci = comm[i], ki = k[i];
        let nt = 0;
        for (let j = off[i]; j < off[i + 1]; j++) {
          const c = comm[adj[j]];
          if (w2c[c] === 0) touched[nt++] = c;
          w2c[c] += wt[j];
        }
        tot[ci] -= ki;
        let best = ci, gain = w2c[ci] - tot[ci] * ki / m2;
        for (let t = 0; t < nt; t++) {
          const c = touched[t];
          if (c === ci) continue;
          const g = w2c[c] - tot[c] * ki / m2;
          if (g > gain) { gain = g; best = c; }
        }
        tot[best] += ki; comm[i] = best;
        if (best !== ci) changed++;
        for (let t = 0; t < nt; t++) w2c[touched[t]] = 0;
      }
      if (!changed) break;
    }

    const re = new Int32Array(cn).fill(-1);
    let nc = 0;
    for (let i = 0; i < cn; i++) {
      if (re[comm[i]] < 0) re[comm[i]] = nc++;
      comm[i] = re[comm[i]];
    }
    for (let i = 0; i < n; i++) map[i] = comm[map[i]];
    if (nc === cn) break;

    const nself = new Float64Array(nc);
    for (let i = 0; i < cn; i++) nself[comm[i]] += self[i];
    const agg = new Map();
    for (const [a, b, w] of ce) {
      const ca = comm[a], cb = comm[b];
      if (ca === cb) { nself[ca] += w; continue; }
      const key = ca < cb ? ca * nc + cb : cb * nc + ca;
      agg.set(key, (agg.get(key) || 0) + w);
    }
    const ne = [];
    for (const [key, w] of agg) ne.push([Math.floor(key / nc), key % nc, w]);
    cn = nc; ce = ne; self = nself;
  }

  const seen = new Int32Array(n).fill(-1), comm = new Int32Array(n);
  let count = 0;
  for (let i = 0; i < n; i++) {
    if (seen[map[i]] < 0) seen[map[i]] = count++;
    comm[i] = seen[map[i]];
  }
  return { comm, count, modularity: circModularity(n, edges, comm) };
}

/* ---------------- graph measures: components, clustering, Brandes ---------- */
function circBfs(G, src) {
  const n = G.n, dist = new Int32Array(n).fill(-1), prev = new Int32Array(n).fill(-1);
  const q = new Int32Array(n);
  let h = 0, t = 0;
  dist[src] = 0; q[t++] = src;
  while (h < t) {
    const v = q[h++];
    for (let j = G.off[v]; j < G.off[v + 1]; j++) {
      const u = G.adj[j];
      if (dist[u] < 0) { dist[u] = dist[v] + 1; prev[u] = v; q[t++] = u; }
    }
  }
  return { dist, prev };
}

function circComponents(G) {
  const n = G.n, comp = new Int32Array(n).fill(-1), q = new Int32Array(n), sz = [];
  for (let s = 0; s < n; s++) {
    if (comp[s] >= 0) continue;
    const c = sz.length;
    let h = 0, t = 0, k = 0;
    comp[s] = c; q[t++] = s;
    while (h < t) {
      const v = q[h++]; k++;
      for (let j = G.off[v]; j < G.off[v + 1]; j++) {
        const u = G.adj[j];
        if (comp[u] < 0) { comp[u] = c; q[t++] = u; }
      }
    }
    sz.push(k);
  }
  const big = sz.length ? Math.max(...sz) : 0;
  return { comp, sizes: sz, largest: big, outside: n - big };
}

function circClustering(G) {
  const n = G.n, off = G.off, adj = G.adj;
  const deg = new Int32Array(n);
  for (let i = 0; i < n; i++) deg[i] = off[i + 1] - off[i];
  const order = Array.from({ length: n }, (_, i) => i).sort((a, b) => deg[a] - deg[b] || a - b);
  const rank = new Int32Array(n);
  for (let i = 0; i < n; i++) rank[order[i]] = i;
  const foff = new Int32Array(n + 1);
  for (let v = 0; v < n; v++) {
    let c = 0;
    for (let j = off[v]; j < off[v + 1]; j++) if (rank[adj[j]] > rank[v]) c++;
    foff[v + 1] = c;
  }
  for (let i = 0; i < n; i++) foff[i + 1] += foff[i];
  const fadj = new Int32Array(foff[n]), cur = foff.slice(0, n);
  for (let v = 0; v < n; v++) {
    for (let j = off[v]; j < off[v + 1]; j++) if (rank[adj[j]] > rank[v]) fadj[cur[v]++] = adj[j];
  }
  const tri = new Float64Array(n), mark = new Int32Array(n).fill(-1);
  let total = 0;
  for (let v = 0; v < n; v++) {
    for (let j = foff[v]; j < foff[v + 1]; j++) mark[fadj[j]] = v;
    for (let j = foff[v]; j < foff[v + 1]; j++) {
      const u = fadj[j];
      for (let j2 = foff[u]; j2 < foff[u + 1]; j2++) {
        if (mark[fadj[j2]] === v) { tri[v]++; tri[u]++; tri[fadj[j2]]++; total++; }
      }
    }
  }
  let sum = 0, cnt = 0;
  for (let v = 0; v < n; v++) {
    const d = deg[v];
    if (d < 2) continue;
    sum += 2 * tri[v] / (d * (d - 1)); cnt++;
  }
  return { local: cnt ? sum / cnt : 0, triangles: total };
}

function circBrandesFrom(G, s, acc) {
  const off = G.off, adj = G.adj;
  const { dist, sigma, delta, pcnt, pred, q, stack } = acc.buf;
  dist.fill(-1); sigma.fill(0); delta.fill(0); pcnt.fill(0);
  dist[s] = 0; sigma[s] = 1;
  let h = 0, t = 0, sp = 0;
  q[t++] = s;
  while (h < t) {
    const v = q[h++];
    stack[sp++] = v;
    const dv = dist[v], sv = sigma[v];
    for (let j = off[v]; j < off[v + 1]; j++) {
      const w = adj[j];
      if (dist[w] < 0) { dist[w] = dv + 1; q[t++] = w; }
      if (dist[w] === dv + 1) { sigma[w] += sv; pred[off[w] + pcnt[w]++] = v; }
    }
  }
  for (let i = 1; i < sp; i++) {
    const d = dist[stack[i]];
    acc.sumDist += d; acc.pairs++;
    if (d < acc.hist.length) acc.hist[d]++;
    if (d > acc.far) acc.far = d;
  }
  for (let i = sp - 1; i > 0; i--) {
    const w = stack[i], coef = (1 + delta[w]) / sigma[w];
    for (let p = 0; p < pcnt[w]; p++) { const v = pred[off[w] + p]; delta[v] += sigma[v] * coef; }
    acc.bc[w] += delta[w];
  }
  acc.sources++;
}

function circPartitionAgreement(A, B) {
  const N = A.length;
  if (!N) return { ari: 0, nmi: 0, na: 0, nb: 0 };
  const ia = new Map(), ib = new Map(), ai = new Int32Array(N), bi = new Int32Array(N);
  for (let i = 0; i < N; i++) {
    let x = ia.get(A[i]); if (x === undefined) ia.set(A[i], x = ia.size); ai[i] = x;
    let y = ib.get(B[i]); if (y === undefined) ib.set(B[i], y = ib.size); bi[i] = y;
  }
  const na = ia.size, nb = ib.size;
  const ca = new Float64Array(na), cb = new Float64Array(nb), joint = new Map();
  for (let i = 0; i < N; i++) {
    ca[ai[i]]++; cb[bi[i]]++;
    const k = ai[i] * nb + bi[i];
    joint.set(k, (joint.get(k) || 0) + 1);
  }
  const c2 = x => x * (x - 1) / 2;
  let sij = 0, sa = 0, sb = 0;
  for (const v of joint.values()) sij += c2(v);
  for (const v of ca) sa += c2(v);
  for (const v of cb) sb += c2(v);
  const tot = c2(N), exp = tot ? sa * sb / tot : 0, max = (sa + sb) / 2;
  let Ha = 0, Hb = 0, I = 0;
  for (const v of ca) if (v) Ha -= (v / N) * Math.log(v / N);
  for (const v of cb) if (v) Hb -= (v / N) * Math.log(v / N);
  for (const [k, v] of joint) {
    const p = v / N, pa = ca[Math.floor(k / nb)] / N, pb = cb[k % nb] / N;
    I += p * Math.log(p / (pa * pb));
  }
  return { ari: max > exp ? (sij - exp) / (max - exp) : 0,
           nmi: Ha + Hb > 0 ? 2 * I / (Ha + Hb) : 0, na, nb };
}

/* ---------------- VLQ base64 ---------------- */
// Encoder for the decoder in index.dc.html's circ(): 5 data bits per
// character, low group first, bit 32 (0x20) means "more follows". A single
// non-negative integer per call to keep the delta/plain cases identical here;
// callers delta-encode (or don't) before this.
function vlqEncode(values) {
  let out = '';
  for (let v of values) {
    v = v >>> 0;
    do {
      let d = v & 31;
      v >>>= 5;
      if (v > 0) d |= 32;
      out += B64[d];
    } while (v > 0);
  }
  return out;
}

/* ---------------- the build ---------------- */
function build(J) {
  const hist = J.history;
  const DF = {}; J.debaters.fields.forEach((f, i) => DF[f] = i);
  // Only debaters the bundle can actually render get a node - the same
  // "known" convention build_riv.js uses, for the same reason: the debaters
  // table is open-division only, and naming someone the page cannot look up
  // is the failure that got the original bundle-circ.js dropped in the first
  // place ("11 of 440 person ids are not in this bundle").
  const known = new Map();
  for (const r of J.debaters.rows) known.set(r[DF.person_id], r);

  // ---- 1. the graph: who met whom, all time -------------------------------
  const keys = Object.keys(hist).map(Number).sort((a, b) => a - b);
  const nodeSet = new Set();
  for (const k of keys) {
    if (!known.has(k)) continue;
    for (const r of hist[k]) {
      let touched = false;
      for (const o of r[5]) {
        if (!known.has(o)) continue;
        if (!touched) { nodeSet.add(k); touched = true; }
        nodeSet.add(o);
      }
    }
  }
  const ids = [...nodeSet].sort((a, b) => a - b);
  const idx = new Map(ids.map((id, i) => [id, i]));
  const n = ids.length;

  // Every meeting sits in both debaters' histories, so a pair's raw tally
  // comes back doubled (once from each side) - halved below, floored at 1.
  const met = new Map();
  const BIG = 1e7;
  for (const k of keys) {
    const a = idx.get(k);
    if (a === undefined) continue;
    for (const r of hist[k]) {
      for (const o of r[5]) {
        const b = idx.get(o);
        if (b === undefined || a === b) continue;
        const key = a < b ? a * BIG + b : b * BIG + a;
        met.set(key, (met.get(key) || 0) + 1);
      }
    }
  }
  const edges = [];
  for (const [key, c] of met) {
    edges.push([Math.floor(key / BIG), key % BIG, Math.max(1, Math.round(c / 2))]);
  }
  edges.sort((x, y) => x[0] - y[0] || x[1] - y[1]);

  // ---- 2. Louvain -----------------------------------------------------------
  const L = detectCommunities(n, edges);

  // ---- 3. components, clustering, Brandes betweenness -----------------------
  const G = Object.assign({ n, ids, idx, edges }, circCsr(n, edges));
  const comp = circComponents(G);
  const clust = circClustering(G);

  const acc = {
    bc: new Float64Array(n), sources: 0, sumDist: 0, pairs: 0, far: 0,
    hist: new Float64Array(64),
    buf: {
      dist: new Int32Array(n), sigma: new Float64Array(n), delta: new Float64Array(n),
      pcnt: new Int32Array(n), pred: new Int32Array(G.off[n]),
      q: new Int32Array(n), stack: new Int32Array(n),
    },
  };
  const order = Array.from({ length: n }, (_, i) => i);
  {
    const rnd = circRandom(0x5BD1E995);            // same seed as app4.js
    for (let i = order.length - 1; i > 0; i--) {
      const j = (rnd() * (i + 1)) | 0, t = order[i]; order[i] = order[j]; order[j] = t;
    }
  }
  const want = Math.min(BRANDES_SOURCES, n);
  for (let i = 0; i < want; i++) circBrandesFrom(G, order[i], acc);

  // ---- 4. community summaries -------------------------------------------
  const size = new Int32Array(L.count);
  for (let i = 0; i < n; i++) size[L.comm[i]]++;
  const rankOrder = [...size.keys()].sort((a, b) => size[b] - size[a]);
  const groups = rankOrder.map((c, r) => ({ c, slot: r, size: size[c], members: [] }));
  const byComm = new Map(groups.map(g => [g.c, g]));
  const slotOfComm = new Int32Array(L.count);
  for (const g of groups) slotOfComm[g.c] = g.slot;

  for (let i = 0; i < n; i++) {
    const d = known.get(ids[i]);
    if (d) byComm.get(L.comm[i]).members.push(d);
  }
  const med = a => { a.sort((x, y) => x - y); return a.length ? a[a.length >> 1] : 0; };
  for (const g of groups) {
    const freq = new Map(), fs = [], ls = [];
    let eloSum = 0, eloN = 0;
    for (const d of g.members) {
      const region = d[DF.region];
      if (region) { freq.set(region, (freq.get(region) || 0) + 1); g.declared = (g.declared || 0) + 1; }
      const elo = d[DF.elo];
      if (elo != null) { eloSum += elo; eloN++; }
      fs.push(d[DF.first_season]); ls.push(d[DF.last_season]);
    }
    g.declared = g.declared || 0;
    const top = [...freq.entries()].sort((a, b) => b[1] - a[1])[0];
    g.region = top ? top[0] : '';
    g.regionShare = top && g.declared ? top[1] / g.declared : 0;
    g.elo = eloN ? eloSum / eloN : null;
    g.first = med(fs); g.last = med(ls);
    const sorted = g.members.slice().sort((a, b) => (b[DF.elo] || 0) - (a[DF.elo] || 0));
    let best = sorted.filter(d => (d[DF.rounds] || 0) >= BEST_MIN_ROUNDS).slice(0, 4);
    if (!best.length) best = sorted.slice(0, 4);
    g.best = best.map(d => ({ id: d[DF.person_id], name: d[DF.name], elo: d[DF.elo],
                               title: d[DF.title] || null }));
    delete g.members;
  }

  // ---- 5. agreement with declared region, over the debaters who have one --
  const keep = [], mapKeep = new Int32Array(n).fill(-1);
  for (let i = 0; i < n; i++) {
    const d = known.get(ids[i]);
    if (d && d[DF.region]) { mapKeep[i] = keep.length; keep.push(i); }
  }
  const agree = circPartitionAgreement(
    keep.map(i => L.comm[i]), keep.map(i => known.get(ids[i])[DF.region]));

  const sub = [];
  for (const [a, b, w] of G.edges) if (mapKeep[a] >= 0 && mapKeep[b] >= 0) sub.push([mapKeep[a], mapKeep[b], w]);
  const cohort = keep.map(i => known.get(ids[i])[DF.last_season]);
  const rival = {
    found: circModularity(keep.length, sub, keep.map(i => L.comm[i])),
    region: circModularity(keep.length, sub, keep.map(i => known.get(ids[i])[DF.region])),
    cohort: circModularity(keep.length, sub, cohort),
    cohorts: new Set(cohort).size,
  };

  const regFreq = new Map();
  for (const g of groups) if (g.region && g.size >= SPLIT_MIN_SIZE)
    regFreq.set(g.region, [...(regFreq.get(g.region) || []), g]);
  const circSpan = g => g.first === g.last ? String(g.first) : `${g.first}–${g.last}`;
  const split = [...regFreq.entries()]
    .filter(([, gs]) => gs.length > 1)
    .sort((a, b) => b[1].length - a[1].length)
    .map(([reg, gs]) => ({
      reg, n: gs.length, spans: gs.map(circSpan),
      lastSpread: Math.max(...gs.map(g => g.last)) - Math.min(...gs.map(g => g.last)),
    }));

  // ---- 6. bridge people (Brandes betweenness, top 40) ----------------------
  const scale = n / acc.sources, norm = (n - 1) * (n - 2);
  const bridgesAll = [];
  for (let i = 0; i < n; i++) {
    if (acc.bc[i] <= 0) continue;
    const d = known.get(ids[i]);
    if (!d) continue;
    bridgesAll.push({ id: ids[i], share: norm > 0 ? acc.bc[i] * scale / norm : 0 });
  }
  bridgesAll.sort((a, b) => b.share - a.share);
  const bridges = bridgesAll.slice(0, 40).map((b, i) => ({ rank: i + 1, id: b.id, share: b.share }));

  // ---- 7. small world -------------------------------------------------------
  let run = 0, p50 = 0, p90 = 0;
  for (let d = 0; d < acc.hist.length; d++) {
    run += acc.hist[d];
    if (!p50 && run >= acc.pairs * 0.5) p50 = d;
    if (!p90 && run >= acc.pairs * 0.9) p90 = d;
  }
  const small = {
    meanPath: acc.pairs ? acc.sumDist / acc.pairs : 0, p50, p90, far: acc.far,
    clust: clust.local, triangles: clust.triangles,
    largest: comp.largest, outside: comp.outside, pockets: Math.max(0, comp.sizes.length - 1),
    sources: acc.sources,
  };
  const histTrim = Array.from(acc.hist.slice(0, acc.far + 1)).map(v => Math.round(v));

  // ---- 8. encode: ids (delta), deg, adj (gaps), meet (packed), comm --------
  const idsDelta = ids.map((id, i) => i === 0 ? id : id - ids[i - 1]);
  const TF = {}; J.tournaments.fields.forEach((f, i) => TF[f] = i);
  const tourns = J.tournaments.rows;

  // The round shown for a pair: an elimination round first, then the
  // strongest field they ever met at - tools/page/app4.js circMeeting(),
  // computed here once instead of on every chain query.
  function meeting(idLo, idHi) {
    const rows = (hist[idLo] || []).filter(r => r[5].includes(idHi));
    if (!rows.length) return null;
    const score = r => (r[2] ? 1e6 : 0) + ((tourns[r[0]] || [])[TF.field_top] || 0);
    return rows.reduce((m, r) => score(r) > score(m) ? r : m, rows[0]);
  }
  // The round LABEL is free text ("1".."14", or an elimination round's own
  // name) and the wire format has 4 bits for it. Only the digits are kept,
  // clamped - the exact round number inside an elim bracket is a courtesy
  // ("round 3") and the `elim` bit already says whether it was elimination.
  function roundNum(label) {
    const m = /\d+/.exec(String(label == null ? '' : label));
    return m ? Math.min(15, parseInt(m[0], 10)) : 0;
  }

  const degArr = new Int32Array(n);
  const gapChunks = [];
  const meetChunks = [];
  let maxPack = 0;
  for (let i = 0; i < n; i++) {
    let cur = i, cnt = 0;
    for (let j = G.off[i]; j < G.off[i + 1]; j++) {
      const v = G.adj[j];
      if (v <= i) continue;                       // forward edges only
      cnt++;
      gapChunks.push(v - cur);
      cur = v;
      const idA = ids[i], idB = ids[v];
      const m = meeting(idA, idB);
      let tourn = 0, round = 0, elim = 0, res = 1;
      if (m) {
        const ti = m[0] >= 0 ? m[0] : 0;
        tourn = ti; round = roundNum(m[1]); elim = m[2] ? 1 : 0;
        res = Math.max(0, Math.min(2, Math.round((m[4] == null ? 0.5 : m[4]) * 2)));
      }
      const packed = (tourn << 7) | (round << 3) | (elim << 2) | res;
      if (packed > maxPack) maxPack = packed;
      if (tourn > 2047) {
        throw new Error(`build_circ: tournament index ${tourn} needs more than 11 bits - `
          + 'the meet packing (tourn<<7|round<<3|elim<<2|res) has room for 2048 '
          + 'tournaments. Fix the packing before shipping a corrupted lookup.');
      }
      meetChunks.push(B64[(packed >>> 12) & 63], B64[(packed >>> 6) & 63], B64[packed & 63]);
    }
    degArr[i] = cnt;
  }
  if (maxPack >= 1 << 18) {
    throw new Error('build_circ: packed meet value overflowed 18 bits');
  }

  const commStr = Array.from({ length: n }, (_, i) => B64[slotOfComm[L.comm[i]] % 64]).join('');

  const groupsOut = groups.map(g => ({
    slot: g.slot, size: g.size, elo: g.elo, first: g.first, last: g.last,
    region: g.region, regionShare: g.regionShare, declared: g.declared, best: g.best,
  }));

  const CIRC = {
    n, edges: edges.length, count: L.count, mod: L.modularity,
    ids: vlqEncode(idsDelta), deg: vlqEncode(Array.from(degArr)), adj: vlqEncode(gapChunks),
    meet: meetChunks.join(''), comm: commStr,
    groups: groupsOut, agree, rival, split, regioned: keep.length, bridges,
    small, hist: histTrim, pairs: acc.pairs,
  };
  return {
    CIRC,
    stats: { n, edges: edges.length, communities: L.count, modularity: L.modularity,
             regioned: keep.length, bridges: bridges.length, sources: acc.sources },
  };
}

/* ---------------- decoder (for tests) ---------------------------------
 * A from-scratch port of the shipped decoder, `circ()` in
 * site/src/index.dc.html - independent of the encoder above on purpose, so a
 * test using this catches an encoder bug the encoder's own inverse could
 * never see. Returns a small report rather than the full reconstructed
 * graph; tests/test_site_riv_circ.py checks the invariants that matter.
 */
function vlqDecode(s) {
  const M = {};
  for (let i = 0; i < B64.length; i++) M[B64[i]] = i;
  const out = [];
  let v = 0, sh = 0;
  for (let i = 0; i < s.length; i++) {
    const d = M[s[i]];
    v |= (d & 31) << sh;
    if (d & 32) sh += 5; else { out.push(v); v = 0; sh = 0; }
  }
  return out;
}

function decode(C) {
  const dIds = vlqDecode(C.ids), n = dIds.length;
  const ids = new Array(n);
  for (let i = 0, p = 0; i < n; i++) { p += dIds[i]; ids[i] = p; }
  let idsSorted = true;
  for (let i = 1; i < n; i++) if (ids[i] <= ids[i - 1]) idsSorted = false;

  const deg = vlqDecode(C.deg), gaps = vlqDecode(C.adj);
  let degSum = 0;
  for (const d of deg) degSum += d;

  const fOff = new Array(n + 1).fill(0);
  for (let i = 0; i < n; i++) fOff[i + 1] = fOff[i] + deg[i];
  const fAdj = new Array(gaps.length);
  for (let i = 0, k = 0; i < n; i++) {
    let cur = i;
    for (let j = 0; j < deg[i]; j++) { cur += gaps[k]; fAdj[k] = cur; k++; }
  }
  // Every forward neighbour must be a higher node index, or `adj`'s own
  // premise (gaps to higher-numbered neighbours) is violated.
  let forwardOnly = true;
  for (let i = 0; i < n; i++) {
    for (let j = fOff[i]; j < fOff[i + 1]; j++) if (fAdj[j] <= i) forwardOnly = false;
  }

  return {
    n, edges: fAdj.length, idsSorted, degSum, forwardOnly,
    meetChunks: C.meet.length / 3,
    commLen: C.comm.length,
  };
}

module.exports = { build, decode, BRANDES_SOURCES };
