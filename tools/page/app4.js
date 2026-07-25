/* p-circuits — community detection, six degrees, bridges, small world.

   Everything here runs on one graph: nodes are debaters with a round in the
   current season scope, edges are pairs that actually met, weighted by how
   often. Building it and measuring it costs about two seconds all in, so the
   work is chunked across ticks the way layoutNet() is and cached per season.
*/

const CIRC = { cache: new Map(), run: null, token: 0, a: null, b: null, key: '' };

/* ---------------- community detection ----------------
   Louvain, multi-level. Exported deliberately: the network tab colours by the
   circuits this finds, so it takes a graph and nothing else — no page state, no
   season, no DOM. n nodes numbered 0..n-1, edges [a, b, weight].
   Self-loops in the input are ignored; isolated nodes come back as singletons.
*/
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
    // A fixed visiting order lets a chain of low-degree nodes absorb each other
    // in index order and reports structure that is really an artefact of the id
    // numbering; a seeded shuffle removes that without making the result vary
    // between two visits to the tab.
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
        tot[ci] -= ki;                       // gains are measured with i removed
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
    if (nc === cn) break;                    // nothing merged: this is the answer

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
  // Modularity is recomputed on the graph as given rather than carried down
  // through the levels, so it can never drift from the labels being returned.
  return { comm, count, modularity: circModularity(n, edges, comm) };
}

/* Modularity of any labelling of the same nodes, so the circuits the algorithm
   finds can be scored against the partitions they are supposed to beat instead
   of merely asserted to. */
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

/* ---------------- graph plumbing ---------------- */
// Seeded so two visits to the tab give the same circuits and the same sampled
// sources — a statistic that moves when you look at it twice is not a statistic.
function circRandom(seed) {
  let a = seed | 0;
  return () => {
    a = a + 0x6D2B79F5 | 0;
    let t = Math.imul(a ^ a >>> 15, 1 | a);
    t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t;
    return ((t ^ t >>> 14) >>> 0) / 4294967296;
  };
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

/* Triangles by the forward algorithm: each is found once, from its
   lowest-degree corner, which turns an O(sum d^2) sweep into O(m^1.5). Without
   it a debater with 300 opponents costs 45,000 pair tests on their own. */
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
  let sum = 0, cnt = 0, paths = 0;
  for (let v = 0; v < n; v++) {
    const d = deg[v];
    paths += d * (d - 1) / 2;
    if (d < 2) continue;
    sum += 2 * tri[v] / (d * (d - 1)); cnt++;
  }
  return { local: cnt ? sum / cnt : 0, transitivity: paths ? 3 * total / paths : 0, triangles: total, rated: cnt };
}

/* Brandes from one source: betweenness contributions plus, for free, the whole
   distance profile out of that source. Exact betweenness is O(V*E) — two
   billion edge visits on this graph — so sources are sampled and everything
   derived from it is labelled an estimate in the UI. */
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
      // Predecessors live in w's own adjacency slots: it can never have more of
      // them than it has neighbours, so no per-source allocation is needed.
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

/* Adjusted Rand index and normalised mutual information between two labellings
   of the same items. Both answer "do these partitions agree" — ARI on pairs,
   NMI on information — and they disagree often enough to be worth both. */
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

/* ---------------- the chunked job ---------------- */
const CIRC_SOURCES = 300;                    // sampled Brandes sources
const CIRC_SCAN = 900;                       // debaters scanned per slice

function circStep(st) {
  switch (st.phase) {
    case 0: {                                // who played whom, in scope
      const end = Math.min(st.i + CIRC_SCAN, st.keys.length);
      for (; st.i < end; st.i++) {
        const pid = +st.keys[st.i];
        let a = -1;
        for (const r of D.history[st.keys[st.i]]) {
          if (!inSeasonRound(r)) continue;
          if (a < 0) {
            a = st.idx.get(pid);
            if (a === undefined) { a = st.ids.length; st.idx.set(pid, a); st.ids.push(pid); }
          }
          for (const o of r[5]) {
            let b = st.idx.get(o);
            if (b === undefined) { b = st.ids.length; st.idx.set(o, b); st.ids.push(o); }
            if (a === b) continue;
            const k = a < b ? a * 1e6 + b : b * 1e6 + a;
            st.met.set(k, (st.met.get(k) || 0) + 1);
          }
        }
      }
      st.pct = st.i / st.keys.length * 0.3;
      if (st.i >= st.keys.length) { st.phase = 1; st.note = 'building the graph…'; }
      return;
    }
    case 1: {
      // Every meeting sits in both debaters' histories, so a pair's tally comes
      // back doubled.
      const edges = [];
      for (const [k, c] of st.met) edges.push([Math.floor(k / 1e6), k % 1e6, Math.max(1, Math.round(c / 2))]);
      st.met = null;
      const n = st.ids.length;
      st.G = Object.assign({ n, ids: st.ids, idx: st.idx, edges }, circCsr(n, edges));
      st.phase = 2; st.pct = 0.32; st.note = 'detecting circuits…';
      return;
    }
    case 2:
      st.louvain = detectCommunities(st.G.n, st.G.edges);
      st.phase = 3; st.pct = 0.5; st.note = 'measuring the graph…';
      return;
    case 3:
      st.comp = circComponents(st.G);
      st.clust = circClustering(st.G);
      st.acc = {
        bc: new Float64Array(st.G.n), sources: 0, sumDist: 0, pairs: 0, far: 0,
        hist: new Float64Array(64),
        buf: {
          dist: new Int32Array(st.G.n), sigma: new Float64Array(st.G.n),
          delta: new Float64Array(st.G.n), pcnt: new Int32Array(st.G.n),
          pred: new Int32Array(st.G.off[st.G.n]), q: new Int32Array(st.G.n),
          stack: new Int32Array(st.G.n),
        },
      };
      // Sources without replacement: with it, a source drawn twice would have
      // its own tree counted twice and quietly bias the estimate.
      st.order = Array.from({ length: st.G.n }, (_, i) => i);
      {
        const rnd = circRandom(0x5BD1E995);
        for (let i = st.order.length - 1; i > 0; i--) {
          const j = (rnd() * (i + 1)) | 0, t = st.order[i]; st.order[i] = st.order[j]; st.order[j] = t;
        }
      }
      st.want = Math.min(CIRC_SOURCES, st.G.n);
      st.phase = 4; st.pct = 0.55;
      return;
    case 4:
      if (st.acc.sources >= st.want) { st.phase = 5; st.pct = 0.99; return; }
      circBrandesFrom(st.G, st.order[st.acc.sources], st.acc);
      st.pct = 0.55 + 0.44 * (st.acc.sources / st.want);
      st.note = `sampling shortest paths… ${st.acc.sources} of ${st.want} sources`;
      return;
    default:
      st.result = circSummarise(st);
      st.done = true;
  }
}

/* ---------------- summaries ---------------- */
function circSummarise(st) {
  const G = st.G, L = st.louvain, n = G.n;
  const size = new Int32Array(L.count);
  for (let i = 0; i < n; i++) size[L.comm[i]]++;
  // Colour follows size rank, not the arbitrary label Louvain happened to
  // assign, so the biggest circuit is the same colour every time.
  const rank = [...size.keys()].sort((a, b) => size[b] - size[a]);
  const groups = rank.map((c, r) => ({ c, slot: r, size: size[c], members: [],
                                       region: '', regionShare: 0, declared: 0, elo: null }));
  const byComm = new Map(groups.map(g => [g.c, g]));
  for (let i = 0; i < n; i++) {
    const d = byId.get(G.ids[i]);
    if (d) byComm.get(L.comm[i]).members.push(d);
  }
  const med = a => { a.sort((x, y) => x - y); return a.length ? a[a.length >> 1] : 0; };
  for (const g of groups) {
    const freq = new Map(), fs = [], ls = [];
    let eloSum = 0, eloN = 0;
    for (const d of g.members) {
      if (d.region) { freq.set(d.region, (freq.get(d.region) || 0) + 1); g.declared++; }
      if (d.elo != null) { eloSum += d.elo; eloN++; }
      fs.push(d.first_season); ls.push(d.last_season);
    }
    const top = [...freq.entries()].sort((a, b) => b[1] - a[1])[0];
    g.region = top ? top[0] : '';
    g.regionShare = top && g.declared ? top[1] / g.declared : 0;
    g.elo = eloN ? eloSum / eloN : null;
    g.first = med(fs); g.last = med(ls);
    // "Best known" is rating behind a rounds floor, so a two-round debater who
    // happens to sit at 1900 does not stand for a circuit of a thousand people.
    g.members.sort((a, b) => b.elo - a.elo);
    g.best = g.members.filter(d => (d.rounds || 0) >= 20).slice(0, 4);
    if (!g.best.length) g.best = g.members.slice(0, 4);
  }

  const keep = [], sub = [], map = new Int32Array(n).fill(-1);
  for (let i = 0; i < n; i++) {
    const d = byId.get(G.ids[i]);
    if (d && d.region) { map[i] = keep.length; keep.push(i); }
  }
  const agree = circPartitionAgreement(keep.map(i => L.comm[i]),
                                       keep.map(i => byId.get(G.ids[i]).region));
  // Three ways of cutting the same graph, scored on the same subgraph so the
  // numbers are comparable: only the debaters who declare a region, and only
  // the rounds among them.
  for (const [a, b, w] of G.edges) if (map[a] >= 0 && map[b] >= 0) sub.push([map[a], map[b], w]);
  const cohort = keep.map(i => byId.get(G.ids[i]).last_season);
  const rival = {
    found: circModularity(keep.length, sub, keep.map(i => L.comm[i])),
    region: circModularity(keep.length, sub, keep.map(i => byId.get(G.ids[i]).region)),
    cohort: circModularity(keep.length, sub, cohort),
    // Inside one season almost everyone graduates together, so the cohort cut
    // is a single group and its modularity is a meaningless zero. Count the
    // groups so the bar can be dropped rather than shown and explained away.
    cohorts: new Set(cohort).size,
  };
  // A region that dominates more than one circuit is the whole story: it means
  // the split the graph found is not geography.
  const regFreq = new Map();
  for (const g of groups) if (g.region && g.size >= 50) regFreq.set(g.region, [...(regFreq.get(g.region) || []), g]);
  const split = [...regFreq.entries()].filter(([, gs]) => gs.length > 1)
    .sort((a, b) => b[1].length - a[1].length);

  const acc = st.acc, scale = n / acc.sources, norm = (n - 1) * (n - 2);
  const bridges = [];
  for (let i = 0; i < n; i++) {
    if (acc.bc[i] <= 0) continue;
    const d = byId.get(G.ids[i]);
    // Brandes counts every ordered pair, so the undirected share divides by
    // (n-1)(n-2) rather than half of it.
    if (d) bridges.push({ d, i, share: norm > 0 ? acc.bc[i] * scale / norm : 0 });
  }
  bridges.sort((a, b) => b.share - a.share);

  let run = 0, p50 = 0, p90 = 0;
  for (let d = 0; d < acc.hist.length; d++) {
    run += acc.hist[d];
    if (!p50 && run >= acc.pairs * 0.5) p50 = d;
    if (!p90 && run >= acc.pairs * 0.9) p90 = d;
  }
  return { G, L, groups, agree, split, rival, bridges, comp: st.comp, clust: st.clust,
           sources: acc.sources, meanPath: acc.pairs ? acc.sumDist / acc.pairs : 0,
           p50, p90, far: acc.far, regioned: keep.length };
}

/* ---------------- rendering ---------------- */
const circSwatch = s => `<i class="cir-sw" style="background:var(--cc${Math.min(s, 8)})"></i>`;
const circAgreeWord = a => a >= 0.6 ? 'closely' : a >= 0.35 ? 'loosely' : a >= 0.15 ? 'weakly' : 'barely';
// Full years on both ends: "2018–19" is how this site writes a single season,
// and a cohort that spans two of them must not read as one.
const circSpan = g => g.first === g.last ? String(g.first) : `${g.first}–${g.last}`;

function circRenderCommunities(R) {
  const el = document.getElementById('cir-comm');
  if (!el) return;
  const tiles = statGrid([
    ['Circuits found', R.L.count, `${int0(R.G.n)} debaters, ${int0(R.G.edges.length)} pairings`],
    [`Modularity${tip('How much more often people debate inside their own detected circuit than a random graph with the same degrees would predict. Zero is no structure; above 30% is a real split.')}`,
      dec1(R.L.modularity * 100) + '%', 'Louvain, weighted by meetings'],
    [`Rand index${tip('Adjusted Rand index between the detected circuits and the declared NPDL regions, over the debaters who declare one. 100% is identical, 0% is chance.')}`,
      dec1(R.agree.ari * 100) + '%', `against ${R.agree.nb} declared regions`],
    [`Mutual information${tip('Normalised mutual information between the detected circuits and the declared regions. Credits partial agreement that the Rand index misses.')}`,
      dec1(R.agree.nmi * 100) + '%', `${int0(R.regioned)} declare a region`],
  ]);
  let verdict = `Detected circuits track the declared regions <b>${circAgreeWord(R.agree.ari)}</b> — `
    + `Rand ${dec1(R.agree.ari * 100)}%, mutual information ${dec1(R.agree.nmi * 100)}%.`;
  if (R.split.length) {
    const [reg, gs] = R.split[0];
    // The cohort story only holds when those circuits are genuinely different
    // generations. Within one season they are all the same one, and asserting
    // it there would be a story the data does not tell.
    const last = gs.map(g => g.last), era = Math.max(...last) - Math.min(...last) >= 2;
    verdict += ` ${esc(reg)} is the dominant region in ${gs.length} of them, `
      + (era
        ? `separated by cohort rather than by geography (${esc([...new Set(gs.map(circSpan))].join(', '))}): `
          + `a circuit is who was in school at the same time as much as where.`
        : `all active over the same seasons: the graph splits inside a region as readily as between them.`);
  }
  // The same claim, but measured: what modularity do the obvious alternative
  // cuts of this graph score? Bars because three numbers on one scale are read
  // by length faster than by digits.
  const bars = [['detected circuits', R.rival.found, 1], ['declared region', R.rival.region, 0]];
  if (R.rival.cohorts > 2) bars.push(['graduating cohort', R.rival.cohort, 0]);
  const mx = Math.max(...bars.map(b => b[1]), 0.05);
  const cmp = `<div class="cir-bars">${bars.map(([l, v, on]) =>
    `<div class="cir-bar${on ? ' on' : ''}"><span>${l}</span>
      <i style="width:${Math.max(v / mx * 100, 0).toFixed(1)}%"></i><b>${dec1(v * 100)}%</b></div>`).join('')}
    <p class="cir-cap">Modularity of ${bars.length} ways of cutting the same graph, scored over the
      ${int0(R.regioned)} debaters who declare a region and the rounds among them.</p></div>`;

  const rows = R.groups.map((g, i) => Object.assign({ n: i + 1 }, g));
  el.innerHTML = tiles + `<p class="cir-say">${verdict}</p>` + cmp +
    expandable(rows, 8, list => smallTable(list, [
      { t: 'Circuit', f: g => `${circSwatch(g.slot)}<b>#${g.n}</b>` },
      { t: 'Size', n: 1, f: g => int0(g.size) },
      { t: 'Mean Elo', n: 1, f: g => g.elo == null ? '—' : int0(g.elo) },
      { t: 'Seasons', f: g => esc(circSpan(g)) },
      { t: 'Dominant region', f: g => g.region
        ? `<b>${esc(g.region)}</b> ${dec1(g.regionShare * 100)}%<span class="cir-sub">of ${int0(g.declared)} declared</span>`
        : '<span class="muted">none declared</span>' },
      { t: 'Best known', f: g => `<span class="chips">${g.best.map(d =>
          `<button class="chip" data-open="d:${d.person_id}">${badge(d.title)}${esc(short(d.name))} <span>${int0(d.elo)}</span></button>`).join('')}</span>` },
    ]));
  wireOpens();
}

// Which round to show for a step. An elimination round is the one people
// remember, and failing that the strongest field the pair met at.
function circMeeting(pa, pb) {
  const rows = (D.history[pa] || []).filter(r => inSeasonRound(r) && r[5].includes(pb));
  if (!rows.length) return null;
  const score = r => (r[2] ? 1e6 : 0) + ((tourns[r[0]] || {}).field_top || 0);
  return { r: rows.reduce((m, r) => score(r) > score(m) ? r : m, rows[0]), n: rows.length };
}
function circChain(R, ai, bi) {
  const G = R.G;
  const { dist, prev } = circBfs(G, ai);
  if (dist[bi] < 0) {
    const pockets = R.comp.sizes.length - 1;
    return `<p class="cir-say">No chain of rounds connects them. ${int0(R.comp.outside)} debaters sit outside
      the main body of ${int0(R.comp.largest)}, in ${int0(pockets)} pocket${pockets === 1 ? '' : 's'} that never met it.</p>`;
  }
  if (ai === bi) return '<p class="cir-say">Same debater.</p>';
  const path = [];
  for (let v = bi; v >= 0; v = prev[v]) path.push(v);
  path.reverse();
  const steps = [];
  for (let i = 0; i + 1 < path.length; i++) {
    const pa = G.ids[path[i]], pb = G.ids[path[i + 1]];
    const da = byId.get(pa), db = byId.get(pb), m = circMeeting(pa, pb);
    if (!m || !da || !db) continue;
    const t = tourns[m.r[0]] || {}, won = m.r[4] > 0.5, split = m.r[4] === 0.5;
    steps.push(`<li class="cir-step">
      <span class="sn">${i + 1}</span>
      <div class="sm">
        <b data-open="d:${pa}">${badge(da.title)}${esc(short(da.name))}</b>
        <em class="${split ? 'sp' : won ? 'wn' : 'ls'}">${split ? 'split with' : won ? 'beat' : 'lost to'}</em>
        <b data-open="d:${pb}">${badge(db.title)}${esc(short(db.name))}</b>
      </div>
      <div class="sx">round ${esc(m.r[1])}${m.r[2] ? ' <span class="elim">elim</span>' : ''} ·
        <span class="tl" data-open="t:${t.tourn_id}">${esc(t.name || 'unknown tournament')}</span>
        ${t.date ? ' · ' + esc(String(t.date).slice(0, 10)) : ''}${m.n > 1 ? ` · met ${m.n} times` : ''}</div>
    </li>`);
  }
  const a = byId.get(G.ids[ai]), b = byId.get(G.ids[bi]);
  return `<p class="cir-say"><b>${esc(short(a.name))}</b> and <b>${esc(short(b.name))}</b> are
    <b>${dist[bi]}</b> round${dist[bi] === 1 ? '' : 's'} apart.</p>` +
    `<ol class="cir-chain">${steps.join('')}</ol>`;
}
function circPaint(R) {
  const out = document.getElementById('cir-path');
  if (!out) return;
  const ai = R.G.idx.get(CIRC.a), bi = R.G.idx.get(CIRC.b);
  if (ai === undefined || bi === undefined) {
    const d = byId.get(ai === undefined ? CIRC.a : CIRC.b);
    out.innerHTML = `<p class="cir-say">${esc(short((d || {}).name || 'That debater'))} has no rounds in this season.</p>`;
    return;
  }
  out.innerHTML = circChain(R, ai, bi);
  wireOpens();
}
function circRenderSix(R) {
  const el = document.getElementById('cir-six');
  if (!el) return;
  // Defaults are computed rather than picked: the strongest debater in scope,
  // and whoever among the strongest 200 sits furthest from them, so the boxes
  // open on a real chain instead of on nothing.
  if (CIRC.key !== R.key || !R.G.idx.has(CIRC.a) || !R.G.idx.has(CIRC.b)) {
    const pool = R.G.ids.map((id, i) => ({ i, d: byId.get(id) })).filter(x => x.d)
      .sort((a, b) => b.d.elo - a.d.elo);
    if (pool.length < 2) { el.innerHTML = '<p class="muted">Not enough debaters in this season.</p>'; return; }
    const a = pool[0], { dist } = circBfs(R.G, a.i);
    let b = null;
    for (const x of pool.slice(0, 200)) {
      if (x === a || dist[x.i] < 0) continue;
      if (!b || dist[x.i] > dist[b.i]) b = x;
    }
    CIRC.a = a.d.person_id; CIRC.b = (b || pool[1]).d.person_id; CIRC.key = R.key;
  }
  const nm = pid => esc(short((byId.get(pid) || {}).name || ''));
  el.innerHTML = `<div class="cir-pick">
      <div class="slot"><input type="search" id="cir-qa" value="${nm(CIRC.a)}" placeholder="a debater…"><div class="ac" id="cir-aca"></div></div>
      <button class="icon" id="cir-swap" title="swap sides">&#8646;</button>
      <div class="slot"><input type="search" id="cir-qb" value="${nm(CIRC.b)}" placeholder="and another…"><div class="ac" id="cir-acb"></div></div>
    </div><div id="cir-path"></div>`;
  for (const [q, ac, side] of [['cir-qa', 'cir-aca', 'a'], ['cir-qb', 'cir-acb', 'b']]) {
    const inp = document.getElementById(q);
    autocomplete(inp, document.getElementById(ac), d => {
      CIRC[side] = d.person_id; inp.value = short(d.name); circPaint(R);
    });
  }
  document.getElementById('cir-swap').onclick = () => {
    const t = CIRC.a; CIRC.a = CIRC.b; CIRC.b = t;
    document.getElementById('cir-qa').value = short((byId.get(CIRC.a) || {}).name || '');
    document.getElementById('cir-qb').value = short((byId.get(CIRC.b) || {}).name || '');
    circPaint(R);
  };
  circPaint(R);
}

function circRenderBridges(R) {
  const el = document.getElementById('cir-bridge');
  if (!el) return;
  if (!R.bridges.length) { el.innerHTML = '<p class="muted">Nothing connects to anything in this scope.</p>'; return; }
  const rows = R.bridges.slice(0, 40).map((x, i) => Object.assign({ n: i + 1 }, x));
  const cost = R.G.n * R.G.edges.length;
  const big = cost >= 1e9 ? dec1(cost / 1e9) + ' billion' : cost >= 1e6 ? int0(cost / 1e6) + ' million' : int0(cost);
  el.innerHTML = `<p class="cir-say">Betweenness centrality: the share of all shortest chains between two debaters
    that run through one person. Estimated by Brandes' algorithm from <b>${int0(R.sources)}</b> randomly chosen
    sources of ${int0(R.G.n)} — every source is a full sweep, and doing all of them is ${esc(big)} edge visits.
    The top few are stable; below that read the ordering as approximate.</p>` +
    expandable(rows, 12, list => smallTable(list, [
      { t: '#', n: 1, f: x => int0(x.n) },
      { t: 'Debater', f: x => nameCell(x.d) },
      { t: `Paths through${tip('Estimated share of all shortest chains between two debaters that pass through this person. Sampled, so read it as a magnitude rather than an exact figure.')}`,
        n: 1, f: x => (x.share * 100).toFixed(2) + '%' },
      { t: 'Rounds', n: 1, f: x => int0(x.d.rounds) },
      { t: 'Elo', n: 1, f: x => int0(x.d.elo) },
      { t: 'Region', f: x => esc(x.d.region || '—') },
      { t: 'School', f: x => esc(x.d.school_c || x.d.school || '') },
    ], x => 'd:' + x.d.person_id));
  wireOpens();
}

function circRenderSmall(R) {
  const el = document.getElementById('cir-small');
  if (!el) return;
  const pockets = R.comp.sizes.length - 1;
  el.innerHTML = statGrid([
    [`Mean distance${tip('Mean number of rounds in the shortest chain between two debaters, over every pair reachable from the sampled sources.')}`,
      dec1(R.meanPath), `sampled from ${int0(R.sources)} sources`],
    [`Effective diameter${tip('The 90th percentile of shortest chain lengths. Reported instead of the true diameter because a single remote pair stretches a diameter without saying anything about the graph.')}`,
      int0(R.p90), `median ${int0(R.p50)} · longest seen ${int0(R.far)}`],
    [`Clustering${tip('Mean local clustering coefficient: of all the pairs of opponents one debater has faced, the share that have also faced each other. A random graph this sparse would be near zero.')}`,
      dec1(R.clust.local * 100) + '%', `${int0(R.clust.triangles)} triangles`],
    ['Main body', dec1(R.G.n ? R.comp.largest / R.G.n * 100 : 0) + '%', `${int0(R.comp.largest)} of ${int0(R.G.n)} debaters`],
    ['Outside it', int0(R.comp.outside), `${int0(pockets)} disconnected pocket${pockets === 1 ? '' : 's'}`],
  ]) + `<p class="cir-say">Any two NPDL debaters are on average <b>${dec1(R.meanPath)}</b> rounds apart, and
    nine in ten are within <b>${int0(R.p90)}</b>. ` +
    (R.comp.outside ? `${int0(R.comp.outside)} never met anyone who met the rest.`
                    : 'Everyone is reachable from everyone.') + '</p>';
}

function circRender(R) {
  const p = document.getElementById('cir-prog');
  if (p) p.textContent = `${int0(R.G.n)} debaters · ${int0(R.G.edges.length)} pairings that met · `
    + `${int0(R.L.count)} circuits · modularity ${dec1(R.L.modularity * 100)}%`;
  circRenderCommunities(R);
  circRenderSix(R);
  circRenderBridges(R);
  circRenderSmall(R);
}

function buildCircuits() {
  const el = document.getElementById('p-circuits');
  clearInterval(CIRC.run); CIRC.run = null;
  const token = ++CIRC.token, key = SEASON;
  el.innerHTML = `<div class="count" id="cir-prog">reading rounds…</div>
    <h3 class="cir-h">Detected circuits${tip('Louvain community detection on the who-played-whom graph, edges weighted by how often a pair met. Nothing about a debater goes in — only who they faced.')}</h3>
    <div id="cir-comm" class="cir-wait"></div>
    <h3 class="cir-h">Six degrees</h3>
    <div id="cir-six" class="cir-wait"></div>
    <h3 class="cir-h">Bridge people</h3>
    <div id="cir-bridge" class="cir-wait"></div>
    <h3 class="cir-h">Small world</h3>
    <div id="cir-small" class="cir-wait"></div>`;

  const cached = CIRC.cache.get(key);
  if (cached) { circRender(cached); return; }

  const st = { key, phase: 0, pct: 0, note: 'reading rounds…',
               keys: Object.keys(D.history), i: 0, met: new Map(), ids: [], idx: new Map() };
  const prog = document.getElementById('cir-prog');
  // Roughly one frame of work per tick, so the rest of the page stays live.
  CIRC.run = setInterval(() => {
    if (token !== CIRC.token) { clearInterval(CIRC.run); CIRC.run = null; return; }
    const t0 = performance.now();
    do { circStep(st); } while (!st.done && performance.now() - t0 < 13);
    if (st.done) {
      clearInterval(CIRC.run); CIRC.run = null;
      st.result.key = key;
      CIRC.cache.set(key, st.result);
      circRender(st.result);
      return;
    }
    prog.textContent = `${st.note} ${Math.round(st.pct * 100)}%`;
  }, 16);
}
