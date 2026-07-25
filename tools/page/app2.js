/* tabs, tables, head-to-head, network — part two */

/* ---------------- generic table ---------------- */
function table(host, get, cols, opts = {}) {
  const el = typeof host === 'string' ? document.getElementById(host) : host;
  let sortKey = opts.sort || cols[0].k, desc = opts.desc !== false, q = '';
  el.innerHTML = `<div class="controls"><input type="search" placeholder="${opts.ph || 'filter…'}">
    ${opts.extra || ''}</div>
    <div class="scroll"><table><thead><tr>${cols.map(c =>
      `<th class="${c.n ? 'num' : ''}" data-k="${c.k}" title="${c.h || ''}">${c.t}</th>`).join('')}</tr></thead>
    <tbody></tbody></table></div><div class="count"></div>`;
  const inp = el.querySelector('input'), tb = el.querySelector('tbody'), cnt = el.querySelector('.count');
  let readFilters = () => [];
  if (opts.ranges) readFilters = filterBar(el.querySelector('.controls'), opts.ranges, () => draw());
  function draw() {
    let r = get();
    if (q) r = filterRows(r, q, opts.searchIn || ['name']);
    const fs = readFilters();
    if (fs.length) r = r.filter(x => passesFilters(x, fs));
    r = [...r].sort((a, b) => {
      const x = a[sortKey], y = b[sortKey];
      if (x == null) return 1; if (y == null) return -1;
      return (typeof x === 'number' ? x - y : String(x).localeCompare(String(y))) * (desc ? -1 : 1);
    });
    tb.innerHTML = r.slice(0, 250).map((x, i) =>
      `<tr class="row" style="--i:${Math.min(i, 24)}" ${opts.open ? `data-open="${opts.open(x)}"` : ''}>` +
      cols.map(c => `<td class="${c.n ? 'num' : ''}">${c.f ? c.f(x) : esc(x[c.k] ?? '')}</td>`).join('') + '</tr>').join('');
    wireOpens();
    el.querySelectorAll('th').forEach(th => {
      if (th.dataset.k === sortKey) th.setAttribute('aria-sort', desc ? 'descending' : 'ascending');
      else th.removeAttribute('aria-sort');
    });
    cnt.textContent = `${r.length.toLocaleString()} rows${r.length > 250 ? ' — showing first 250' : ''}`;
  }
  // Sorting the whole table and writing 250 rows of HTML costs more than the
  // filter does, so a fast typist gets one redraw per frame rather than one per
  // key. Only the last keystroke's state is ever drawn.
  let pending = 0;
  const redraw = () => {
    if (pending) return;
    pending = requestAnimationFrame(() => { pending = 0; draw(); });
  };
  inp.addEventListener('input', () => { q = inp.value.trim(); redraw(); });
  el.querySelectorAll('th').forEach(th => th.onclick = () => {
    const k = th.dataset.k; if (k === sortKey) desc = !desc; else { sortKey = k; desc = true; } draw();
  });
  el._draw = draw; draw();
}

/* ---------------- panels ---------------- */
function buildDebaters() {
  table('p-debaters', currentDebaters, [
    { k: 'rank', t: '#', n: 1, f: d => int0(d.rank) },
    { k: 'name', t: 'Debater', f: nameCell },
    { k: 'school_c', t: 'School', f: d => esc(d.school_c || d.school || '') },
    { k: 'region', t: 'Region' },
    { k: 'elo', t: 'Elo', n: 1, h: D.notes.elo, f: d => ranked(d.elo, d.rank, null) },
    { k: 'peak_elo', t: 'Peak', n: 1, h: D.notes.peak_elo, f: d => int0(d.peak_elo) },
    { k: 'perf', t: 'Perf', n: 1, h: D.notes.perf, f: d => int0(d.perf) },
    { k: 'sos', t: 'Opp faced', n: 1, h: D.notes.sos, f: d => int0(d.sos) },
    { k: 'form', t: 'Form', n: 1, h: D.notes.form, f: d => d.form == null ? '' : `<span class="${d.form >= 0 ? 'up' : 'dn'}">${signed(d.form)}</span>` },
    { k: 'percentile', t: 'Pct', n: 1, h: D.notes.percentile, f: d => dec1(d.percentile) },
    { k: 'rounds', t: 'Rounds', n: 1, f: d => int0(d.rounds) },
    { k: 'win_pct', t: 'Win %', n: 1, h: D.notes.win_pct, f: d => dec1(d.win_pct) },
    { k: 'z_adj_mean', t: 'Speaks', n: 1, h: D.notes.z_adj_mean, f: d => dec1(d.z_adj_mean) },
    { k: 'last_season', t: 'Last', n: 1 },
  ], { sort: 'elo', ph: 'filter debaters…', searchIn: ['name', 'school_c', 'school', 'region'],
       open: d => 'd:' + d.person_id,
       ranges: [{ k: 'elo', t: 'Elo' }, { k: 'rounds', t: 'Rounds' },
                { k: 'win_pct', t: 'Win %' }, { k: 'peak_elo', t: 'Peak' },
                { k: 'z_adj_mean', t: 'Speaks', step: 0.1 }, { k: 'sos', t: 'Opp faced' }] });
}
function buildTeams() {
  table('p-teams', () => teams, [
    { k: 'team', t: 'Partnership' }, { k: 'school', t: 'School' },
    { k: 'pair_elo', t: 'Pair Elo', n: 1,
      h: 'The partnership rated as its own competitor: it starts at 1500 and earns its rating from the pair\u2019s results, inheriting nothing from either member.',
      f: t => ranked(t.pair_elo, rankIn(teams, 'pair_elo', t.pair_elo), null) },
    { k: 'pair_peak', t: 'Pair peak', n: 1, f: t => int0(t.pair_peak) },
    { k: 'team_elo', t: 'Members', n: 1, h: 'Mean of the two individual ratings, for comparison.', f: t => int0(t.team_elo) },
    { k: 'synergy', t: 'Together', n: 1,
      h: 'Pair rating minus the mean of its members. Positive means the two are worth more together than apart.',
      f: t => t.synergy == null ? '' : `<span class="${t.synergy >= 0 ? 'up' : 'dn'}">${signed(t.synergy)}</span>` },
    { k: 'rounds', t: 'Rounds', n: 1, f: t => int0(t.rounds) },
    { k: 'win_pct', t: 'Win %', n: 1, f: t => dec1(t.win_pct) },
    { k: 'seasons', t: 'Seasons' },
  ], { sort: 'pair_elo', ph: 'filter partnerships…', searchIn: ['team', 'school'],
       open: t => 'd:' + t.person_a,
       ranges: [{ k: 'pair_elo', t: 'Pair Elo' }, { k: 'synergy', t: 'Together' },
                { k: 'rounds', t: 'Rounds' }, { k: 'win_pct', t: 'Win %' }] });
}
function buildSchools() {
  table('p-schools', () => schools, [
    { k: 'school', t: 'School' }, { k: 'region', t: 'Region' },
    { k: 'avg_elo', t: 'Mean Elo', n: 1, h: 'mean of rated debaters' },
    { k: 'top5_elo', t: 'Top 5', n: 1, h: 'mean rating of the best five — depth of programme' },
    { k: 'best_elo', t: 'Best ever', n: 1 },
    { k: 'best_name', t: 'Best debater' },
    { k: 'titled', t: 'Titled', n: 1, h: 'debaters holding a title', f: s => int0(s.titled) },
    { k: 'debaters', t: 'Debaters', n: 1, f: s => int0(s.debaters) },
    { k: 'win_pct', t: 'Win %', n: 1, f: s => dec1(s.win_pct) },
    { k: 'rounds', t: 'Rounds', n: 1, f: s => int0(s.rounds) },
  ], { sort: 'top5_elo', ph: 'filter schools…', searchIn: ['school', 'region'], open: s => 's:' + s.school,
       ranges: [{ k: 'top5_elo', t: 'Top 5' }, { k: 'debaters', t: 'Debaters' }, { k: 'win_pct', t: 'Win %' }] });
}
function buildTourns() {
  table('p-tournaments', () => (SEASON === 'all' ? tourns : tourns.filter(t => t.season === +SEASON)), [
    { k: 'date', t: 'Date', f: t => esc(String(t.date || '').slice(0, 10)) },
    { k: 'name', t: 'Tournament' }, { k: 'season', t: 'Season', n: 1 },
    { k: 'state', t: 'State' },
    { k: 'field_top', t: 'Top field', n: 1, h: 'mean rating of the strongest 16 entrants — how hard it was to win' },
    { k: 'field_elo', t: 'Field', n: 1, h: 'mean rating of everyone entered' },
    { k: 'debaters', t: 'Debaters', n: 1, f: t => int0(t.debaters) },
    { k: 'matches', t: 'Debates', n: 1, f: t => int0(t.matches) },
  ], { sort: 'field_top', ph: 'filter tournaments…', searchIn: ['name', 'state'], open: t => 't:' + t.tourn_id,
       ranges: [{ k: 'field_top', t: 'Top field' }, { k: 'debaters', t: 'Debaters' }, { k: 'matches', t: 'Debates' }] });
}
function buildJudges() {
  table('p-judges', () => judges, [
    { k: 'name', t: 'Judge' },
    { k: 'ballots', t: 'Ballots', n: 1, f: j => int0(j.ballots) },
    { k: 'tournaments', t: 'Tourns', n: 1, f: j => int0(j.tournaments) },
    { k: 'gov_rate', t: 'Gov %', n: 1, h: 'share of decisions for government', f: j => j.gov_rate == null ? '' : dec1(j.gov_rate * 100) },
    { k: 'dissent', t: 'Dissent %', n: 1, h: 'how often they voted against the panel majority', f: j => j.dissent == null ? '' : dec1(j.dissent * 100) },
    { k: 'generosity', t: 'Speaks', n: 1, h: 'speaker points awarded, z against the field', f: j => j.generosity == null ? '' : signed(j.generosity) },
    { k: 'elim_share', t: 'Elim %', n: 1, h: 'share of their ballots in elimination rounds', f: j => dec1(j.elim_share * 100) },
    { k: 'last_season', t: 'Last', n: 1 },
  ], { sort: 'ballots', ph: 'filter judges…', searchIn: ['name'], open: j => 'j:' + j.judge_id,
       ranges: [{ k: 'ballots', t: 'Ballots' }, { k: 'gov_rate', t: 'Gov rate', step: 0.01 },
                { k: 'dissent', t: 'Dissent', step: 0.01 }] });
}

/* ---------------- head to head ---------------- */
const picked = { gov: [], opp: [] };
function slots(side) {
  const el = document.getElementById(side + '-slots'); el.innerHTML = '';
  picked[side].forEach((d, i) => {
    const div = document.createElement('div'); div.className = 'chosen';
    div.innerHTML = `<span>${badge(d.title)}<b>${esc(short(d.name))}</b> <span class="r">${esc(d.school_c || d.school || '')}</span></span>
      <span class="r">${d.elo}${d.glicko2_rd ? ` <span class="rd">±${Math.round(d.glicko2_rd)}</span>` : ''}</span>`;
    const b = document.createElement('button'); b.textContent = '×'; b.title = 'remove';
    b.onclick = () => { picked[side].splice(i, 1); slots(side); predict(); };
    div.appendChild(b); el.appendChild(div);
  });
  if (picked[side].length < 2) {
    const wrap = document.createElement('div'); wrap.className = 'slot';
    const inp = document.createElement('input'); inp.type = 'search';
    inp.placeholder = picked[side].length ? 'add partner…' : 'search a debater…';
    const ac = document.createElement('div'); ac.className = 'ac';
    wrap.append(inp, ac); el.appendChild(wrap);
    autocomplete(inp, ac, d => { picked[side].push(d); slots(side); predict(); });
  }
}
function autocomplete(inp, ac, pick) {
  let idx = -1, cur = [];
  inp.addEventListener('input', () => {
    const q = inp.value.trim();
    if (q.length < 2) { ac.classList.remove('on'); return; }
    // Same index as the front search, restricted to people, then re-read
    // through the season lens so a season view offers only that season's field.
    cur = searchAll(q, 30, 'debater').map(r => debaterView(r.o)).filter(Boolean);
    ac.innerHTML = cur.map((d, i) => `<div data-i="${i}">${badge(d.title)}<b>${esc(short(d.name))}</b>
      <span class="m">${esc(d.school_c || d.school || '')} · ${d.elo} · ${d.rounds}r</span></div>`).join('')
      || '<div class="m">no match</div>';
    ac.classList.add('on'); idx = -1;
  });
  ac.addEventListener('click', e => {
    const c = e.target.closest('[data-i]');
    if (c) { pick(cur[+c.dataset.i]); ac.classList.remove('on'); inp.value = ''; }
  });
  inp.addEventListener('keydown', e => {
    const items = [...ac.children].filter(c => c.dataset.i !== undefined);
    if (e.key === 'ArrowDown') { e.preventDefault(); idx = Math.min(idx + 1, items.length - 1); }
    else if (e.key === 'ArrowUp') { e.preventDefault(); idx = Math.max(idx - 1, 0); }
    else if (e.key === 'Enter') { e.preventDefault(); const i = idx < 0 ? 0 : idx; if (cur[i]) { pick(cur[i]); ac.classList.remove('on'); inp.value = ''; } return; }
    else return;
    items.forEach(c => c.classList.remove('sel')); if (items[idx]) items[idx].classList.add('sel');
  });
  inp.addEventListener('blur', () => setTimeout(() => ac.classList.remove('on'), 160));
}
const teamStrength = rs => rs.length === 1 ? rs[0] :
  rs.length !== 2 ? rs.reduce((a, b) => a + b, 0) / rs.length :
  P.partner_alpha * Math.max(...rs) + (1 - P.partner_alpha) * Math.min(...rs);
const expectedScore = (g, o) => 1 / (1 + Math.pow(10, (o - g - P.side_adv) / SCALE));

function predict() {
  const v = document.getElementById('verdict');
  if (!picked.gov.length || !picked.opp.length) { v.className = 'verdict empty'; v.innerHTML = ''; return; }
  const g = teamStrength(picked.gov.map(d => d.elo)), o = teamStrength(picked.opp.map(d => d.elo));
  const p = expectedScore(g, o), pg = Math.round(p * 1000) / 10;
  let met = { n: 0, w: 0 };
  for (const a of picked.gov) for (const b of picked.opp) {
    const k = a.person_id < b.person_id ? a.person_id + '|' + b.person_id : b.person_id + '|' + a.person_id;
    const r = h2h.get(k); if (r) { met.n += r[0]; met.w += (a.person_id < b.person_id) ? r[1] : r[0] - r[1]; }
  }
  v.className = 'verdict';
  v.innerHTML = `<div class="bar"><span class="g" style="width:${pg}%">${pg > 14 ? pg.toFixed(1) + '%' : ''}</span>
    <span class="o" style="width:${100 - pg}%">${pg < 86 ? (100 - pg).toFixed(1) + '%' : ''}</span></div>
    <div class="bar-note"><span>${esc(picked.gov.map(d => short(d.name)).join(' & '))}</span>
    <span>${esc(picked.opp.map(d => short(d.name)).join(' & '))}</span></div>` +
    statGrid([
      ['Government', Math.round(g), picked.gov.map(d => d.elo).join(' / ')],
      ['Opposition', Math.round(o), picked.opp.map(d => d.elo).join(' / ')],
      ['Gap', (g - o >= 0 ? '+' : '') + Math.round(g - o), ''],
      ['Met before', met.n ? `${met.w}–${met.n - met.w}` : '—', met.n ? 'government side' : ''],
    ]);
}

/* ---------------- network ----------------
   Every debater in the current view, laid out in three dimensions by who they
   actually played. A true force simulation on 12,000 nodes is too slow for a
   page like this, so this runs a few hundred iterations of a cheap
   spring/repulsion model over a grid-bucketed neighbour list, then relaxes the
   result until no two spheres intersect at all. Clusters are circuits that play
   each other; distance is roughly how far apart two debaters sit in the fixture
   graph. Colour is rating, volume is rounds played.

   On "no overlap": every pair is separated in space, so no debater is ever
   buried inside another and the final count below the canvas says so. Spheres
   do still pass in front of one another on screen — that is what makes a
   projection read as depth — so the nearer one is drawn over the farther with a
   ring of background colour to keep the boundary clean.
*/
// Tuned by sweeping against two measures on the real graph: mean edge length
// over mean pairwise distance (does the layout keep who-played-whom together)
// and the same for same-school pairs. Packing tighter than this makes a
// handsomer solid but smears the structure — edge/all went 0.38 -> 0.71 at the
// densest setting tried — so this sits at the knee: about 6% of the volume
// filled, with the graph still legible.
const NET_GAP = 1, NET_REST = 14, NET_CELL = 24, NET_REP = 12, NET_PULL = 0.003;
const NET_BINS = 256;
const NET = {
  nodes: [], edges: [], run: null, built: '', bucket: null, focus: null,
  yaw: 0.6, pitch: -0.3, dist: 1400, focal: 900, ox: 0, oy: 0, radius: 400,
  spin: false, moving: false, raf: 0, idle: 0,
  mark: null, focusIdx: -1, focusEdges: null, baseInfo: '',
};

/* Highlighting one debater: they turn the accent colour, everyone they have
   actually met keeps their rating colour, and the rest of the field drops to
   grey so the shape of one person's circuit stands out of the cloud. The bright
   lines are exactly the edges that produced the opponent set, so what is drawn
   and what is highlighted can never disagree. */
function netFocus(pid) {
  NET.focus = pid; NET.mark = null; NET.focusEdges = null; NET.focusIdx = -1;
  const info = document.getElementById('net-info');
  if (pid == null) {
    if (info && NET.baseInfo) info.textContent = NET.baseInfo;
    drawNet(); return;
  }
  const i = NET.nodes.findIndex(n => n.id === pid);
  if (i < 0) {
    if (info) info.textContent = `${short((byId.get(pid) || {}).name || 'that debater')} is not in this view — lower the rounds filter`;
    drawNet(); return;
  }
  const mark = new Uint8Array(NET.nodes.length), es = [];
  for (let e = 0; e < NET.edges.length; e++) {
    const a = NET.edges[e][0], b = NET.edges[e][1];
    if (a === i) { mark[b] = 1; es.push(e); }
    else if (b === i) { mark[a] = 1; es.push(e); }
  }
  mark[i] = 2;
  NET.mark = mark; NET.focusIdx = i; NET.focusEdges = es;
  if (info) info.textContent = `${short(NET.nodes[i].d.name)} — ${es.length.toLocaleString()} opponents shown, `
    + `${NET.nodes.length.toLocaleString()} debaters in view`;
  drawNet();
}

function buildNetwork() {
  const el = document.getElementById('p-network');
  el.innerHTML = `<div class="controls">
      <div class="slot" style="flex:1 1 220px"><input type="search" id="net-q"
        placeholder="find a debater to highlight…"><div class="ac" id="net-ac"></div></div>
      <select id="net-min"><option value="30">30+ rounds</option><option value="15">15+ rounds</option>
        <option value="8" selected>8+ rounds</option><option value="4">4+ rounds</option>
        <option value="1">everyone</option></select>
      <button class="icon" id="net-spin" aria-pressed="false">&#9673; spin</button>
      <button class="icon" id="net-fit">fit</button>
    </div>
    <div id="net-wrap"><canvas id="net"></canvas>
      <div class="net-legend"><span class="ramp"></span><span>lower rated</span>
      <span style="margin-left:auto">higher rated</span></div>
      <div class="net-hint">drag to orbit · shift-drag to pan · scroll to zoom · click a debater to open them</div>
    </div><div class="count" id="net-info"></div>`;
  const q = document.getElementById('net-q');
  autocomplete(q, document.getElementById('net-ac'), d => { q.value = short(d.name); netFocus(d.person_id); });
  q.addEventListener('input', () => { if (!q.value.trim()) netFocus(null); });
  q.addEventListener('keydown', e => { if (e.key === 'Escape') { q.value = ''; netFocus(null); } });
  document.getElementById('net-min').onchange = () => { NET.built = ''; layoutNet(); };
  document.getElementById('net-fit').onclick = () => { fitNet(); drawNet(); };
  document.getElementById('net-spin').onclick = e => {
    NET.spin = !NET.spin;
    e.currentTarget.setAttribute('aria-pressed', String(NET.spin));
    spinNet();
  };
  layoutNet();
}

/* --- spatial grid. Cells are wider than the largest sphere, so every pair that
   could touch shares one of the 27 cells around it. The key wraps at 1024 cells
   per axis; a wrapped collision is thrown out by the distance test anyway. --- */
const netKey = (gx, gy, gz) => ((gx & 1023) * 1024 + (gy & 1023)) * 1024 + (gz & 1023);
function netGrid(nodes) {
  const g = new Map();
  for (const n of nodes) {
    const k = netKey(Math.round(n.x / NET_CELL), Math.round(n.y / NET_CELL), Math.round(n.z / NET_CELL));
    const b = g.get(k); if (b) b.push(n); else g.set(k, [n]);
  }
  return g;
}
function netNeighbours(grid, n, fn) {
  const gx = Math.round(n.x / NET_CELL), gy = Math.round(n.y / NET_CELL), gz = Math.round(n.z / NET_CELL);
  for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) for (let dz = -1; dz <= 1; dz++) {
    const b = grid.get(netKey(gx + dx, gy + dy, gz + dz));
    if (b) for (const m of b) if (m !== n) fn(m);
  }
}

function netForces(nodes, edges, k) {
  const grid = netGrid(nodes), lim = NET_CELL * NET_CELL * 2.25;
  for (const n of nodes) netNeighbours(grid, n, m => {
    const ax = n.x - m.x, ay = n.y - m.y, az = n.z - m.z;
    const d2 = ax * ax + ay * ay + az * az;
    if (d2 === 0 || d2 > lim) return;
    const dist = Math.sqrt(d2), want = n.r + m.r + NET_GAP;
    const f = dist < want ? (want - dist) / dist * 0.5 : NET_REP / d2;
    n.vx += ax * f; n.vy += ay * f; n.vz += az * f;
  });
  // Spring pull is divided by the square root of a debater's total meetings.
  // Without that a debater with forty opponents feels forty times the force of a
  // debater with one, and at this graph's mean degree of 42 the model detonates —
  // radius went from 400 to 7e10 inside twenty iterations. Dividing by the
  // degree itself is stable too but flattens the clustering (edge/all 0.38 ->
  // 0.45), so the square root is the one that keeps the shape.
  for (const [a, b, w] of edges) {
    const n = nodes[a], m = nodes[b];
    const dx = m.x - n.x, dy = m.y - n.y, dz = m.z - n.z;
    const dist = Math.sqrt(dx * dx + dy * dy + dz * dz) || 1;
    // Two levers, because one is not enough: a rematch pulls harder (force
    // scales with w) and also wants to sit closer (the rest length shrinks).
    const f = (dist - NET_REST / Math.sqrt(w)) / dist * 0.15 * w;
    const fn = f * n.inv, fm = f * m.inv;
    n.vx += dx * fn; n.vy += dy * fn; n.vz += dz * fn;
    m.vx -= dx * fm; m.vy -= dy * fm; m.vz -= dz * fm;
  }
  for (const n of nodes) {
    n.vx -= n.x * NET_PULL; n.vy -= n.y * NET_PULL; n.vz -= n.z * NET_PULL;   // pull to centre
    // Nothing may travel more than one grid cell per iteration. That is what
    // makes the layout unconditionally stable, and it also keeps the neighbour
    // buckets honest, since a node can never skip past the cells around it.
    const v = Math.sqrt(n.vx * n.vx + n.vy * n.vy + n.vz * n.vz);
    if (v > NET_CELL) { const c = NET_CELL / v; n.vx *= c; n.vy *= c; n.vz *= c; }
    n.x += n.vx * k; n.y += n.vy * k; n.z += n.vz * k;
    n.vx *= 0.82; n.vy *= 0.82; n.vz *= 0.82;
  }
}

/* Springs leave spheres intersecting, so once the shape has settled this pushes
   every overlapping pair apart by half the penetration each, repeatedly, until
   the deepest overlap left is nothing. Positions move as it goes, which makes
   it converge faster than a synchronous pass would. Returns that deepest one. */
function netSeparate(nodes) {
  const grid = netGrid(nodes);
  let worst = 0;
  for (const n of nodes) netNeighbours(grid, n, m => {
    let ax = n.x - m.x, ay = n.y - m.y, az = n.z - m.z;
    const want = n.r + m.r + NET_GAP;
    let d2 = ax * ax + ay * ay + az * az;
    if (d2 >= want * want) return;
    let dist = Math.sqrt(d2);
    if (dist < 1e-4) {                       // exactly coincident: pick a direction
      ax = Math.random() - 0.5; ay = Math.random() - 0.5; az = Math.random() - 0.5;
      dist = Math.sqrt(ax * ax + ay * ay + az * az) || 1;
    }
    const over = want - dist;
    if (over > worst) worst = over;
    const p = over / dist * 0.5;
    n.x += ax * p; n.y += ay * p; n.z += az * p;
    m.x -= ax * p; m.y -= ay * p; m.z -= az * p;
  });
  return worst;
}
function netOverlaps(nodes) {
  const grid = netGrid(nodes);
  let n2 = 0;
  for (const n of nodes) netNeighbours(grid, n, m => {
    const ax = n.x - m.x, ay = n.y - m.y, az = n.z - m.z;
    const want = n.r + m.r;                  // touching is fine; intersecting is not
    if (ax * ax + ay * ay + az * az < want * want) n2++;
  });
  return n2 / 2;                             // every pair is seen from both ends
}

function layoutNet() {
  const minR = +(document.getElementById('net-min') || { value: 8 }).value;
  const key = SEASON + '|' + minR;
  if (NET.built === key) { drawNet(); return; }
  NET.built = key;
  const info = document.getElementById('net-info');
  info.textContent = 'laying out…';

  const pool = currentDebaters().filter(d => (d.rounds || 0) >= minR);
  const idx = new Map(pool.map((d, i) => [d.person_id, i]));
  const spread = 8 * Math.cbrt(Math.max(pool.length, 1));
  const nodes = pool.map(d => ({
    id: d.person_id, d, r: Math.max(2, Math.sqrt(d.rounds) * 0.62),
    x: (Math.random() - 0.5) * spread, y: (Math.random() - 0.5) * spread,
    z: (Math.random() - 0.5) * spread, vx: 0, vy: 0, vz: 0, deg: 1, inv: 1,   // deg = total meetings
  }));
  // Each meeting is counted, not just each pair: two debaters who have hit each
  // other five times pull five times as hard, so repeat opponents end up close.
  // Every round is recorded from both debaters' histories, hence the halving.
  const met = new Map();
  for (const d of pool) {
    for (const row of (D.history[d.person_id] || [])) {
      if (SEASON !== 'all' && !(tourns[row[0]] && tourns[row[0]].season === +SEASON)) continue;
      const a = idx.get(d.person_id);
      for (const o of row[5]) {
        const b = idx.get(o);
        if (b === undefined || a === b) continue;
        const k = a < b ? a * 1e6 + b : b * 1e6 + a;
        met.set(k, (met.get(k) || 0) + 1);
      }
    }
  }
  const edges = [];
  for (const [k, n] of met) edges.push([Math.floor(k / 1e6), k % 1e6, Math.max(1, Math.round(n / 2))]);
  for (const [a, b, w] of edges) { nodes[a].deg += w; nodes[b].deg += w; }
  for (const n of nodes) n.inv = 1 / Math.sqrt(n.deg);
  NET.nodes = nodes; NET.edges = edges;
  NET.bucket = new Uint8Array(nodes.length);
  for (let i = 0; i < nodes.length; i++) {
    const t = Math.max(0, Math.min(1, (nodes[i].d.elo - 1350) / 500));
    NET.bucket[i] = Math.round(t * (NET_RAMP - 1));
  }

  let step = 0, sep = 0, done = false;
  const total = nodes.length > 4000 ? 130 : 240, SEP_MAX = 320;
  clearInterval(NET.run);
  NET.run = setInterval(() => {
    // Roughly one frame of work per tick, so the rest of the page stays live.
    const t0 = performance.now();
    do {
      if (step < total) netForces(nodes, edges, 1 - step++ / total);
      else if (sep < SEP_MAX) { if (netSeparate(nodes) < 0.02) sep = SEP_MAX; else sep++; }
      else done = true;
    } while (!done && performance.now() - t0 < 14);

    if (done) {
      clearInterval(NET.run); NET.run = null;
      let cx = 0, cy = 0, cz = 0;
      for (const n of nodes) { cx += n.x; cy += n.y; cz += n.z; }
      cx /= nodes.length; cy /= nodes.length; cz /= nodes.length;
      let rad = 0;
      for (const n of nodes) {
        n.x -= cx; n.y -= cy; n.z -= cz;
        rad = Math.max(rad, Math.hypot(n.x, n.y, n.z) + n.r);
      }
      NET.radius = rad || 400;
      const left = netOverlaps(nodes);
      NET.baseInfo = `${nodes.length.toLocaleString()} debaters, ${edges.length.toLocaleString()} pairings that met — `
        + (left ? `${left.toLocaleString()} pairs still intersect` : 'no two overlap');
      info.textContent = NET.baseInfo;
      // Spinning 12,000 spheres is not free, so it starts only on a small field.
      NET.spin = nodes.length <= 4000;
      const btn = document.getElementById('net-spin');
      if (btn) btn.setAttribute('aria-pressed', String(NET.spin));
      fitNet(); netFocus(NET.focus); spinNet();
      return;
    }
    drawNet();
    info.textContent = step < total
      ? `laying out ${nodes.length.toLocaleString()} debaters… ${Math.round(step / total * 100)}%`
      : `separating… ${Math.round(sep / SEP_MAX * 100)}%`;
  }, 16);
  fitNet();
}

function fitNet() {
  const cv = document.getElementById('net'); if (!cv || !NET.nodes.length) return;
  const W = cv.parentElement.clientWidth, H = 560;
  let rad = 0;
  for (const n of NET.nodes) rad = Math.max(rad, Math.hypot(n.x, n.y, n.z) + n.r);
  NET.radius = rad || 400;
  // Far enough back that the whole cloud fits the smaller screen axis, and
  // never so close that a node ends up behind the camera.
  NET.dist = Math.max(NET.radius * 1.7, NET.radius * NET.focal / (0.44 * Math.min(W, H)));
  NET.ox = 0; NET.oy = 0;
}

/* Colours are built once per frame, not once per node: the old code called
   getComputedStyle 12,000 times a draw. Rating picks the ramp step, depth picks
   how far it has faded into the background. */
const NET_RAMP = 24, NET_FOG = 6, NET_HALF = 24 * 6;
let NET_TABLE = null, NET_TABLE_KEY = '';
function netPalette() {
  const css = getComputedStyle(document.documentElement);
  const h = css.getPropertyValue('--h').trim() || 152;
  const dark = document.documentElement.getAttribute('data-theme') === 'dark'
    || (!document.documentElement.getAttribute('data-theme') && matchMedia('(prefers-color-scheme: dark)').matches);
  const key = h + '|' + dark;
  if (NET_TABLE_KEY === key) return NET_TABLE;
  NET_TABLE_KEY = key;
  const back = dark ? 14 : 99;
  // First half is in colour, second half the same steps drained to grey and
  // pushed further toward the background: that is the unhighlighted field.
  const table = new Array(2 * NET_HALF);
  for (let f = 0; f < NET_FOG; f++) {
    const fog = f / (NET_FOG - 1);
    for (let k = 0; k < NET_RAMP; k++) {
      const t = k / (NET_RAMP - 1);
      const l = (dark ? 30 + t * 45 : 78 - t * 46);
      table[f * NET_RAMP + k] =
        `hsl(${h} ${((12 + t * 58) * (1 - fog * 0.55)).toFixed(0)}% ${(l + (back - l) * fog * 0.6).toFixed(0)}%)`;
      table[NET_HALF + f * NET_RAMP + k] =
        `hsl(${h} 0% ${(l + (back - l) * (0.5 + fog * 0.35)).toFixed(0)}%)`;
    }
  }
  return (NET_TABLE = table);
}

function netScratch(n) {
  if (NET.px && NET.px.length === n) return;
  NET.px = new Float32Array(n); NET.py = new Float32Array(n);
  NET.pr = new Float32Array(n); NET.pf = new Uint8Array(n);
  NET.pb = new Uint8Array(n); NET.order = new Int32Array(n);
  NET.bins = new Int32Array(NET_BINS + 1);
}

function drawNet() {
  const cv = document.getElementById('net'); if (!cv || !NET.nodes.length) return;
  const W = cv.parentElement.clientWidth, H = 560, dpr = devicePixelRatio || 1;
  if (cv.width !== Math.round(W * dpr)) {
    cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
  }
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const css = getComputedStyle(document.documentElement);
  const surface = css.getPropertyValue('--surface').trim();
  ctx.fillStyle = surface; ctx.fillRect(0, 0, W, H);

  const nodes = NET.nodes, N = nodes.length;
  netScratch(N);
  const px = NET.px, py = NET.py, pr = NET.pr, pf = NET.pf, pb = NET.pb, order = NET.order;

  // Yaw about the vertical, then pitch, then a perspective divide. The camera
  // sits at +dist looking back at the origin, so larger z is nearer.
  const cy = Math.cos(NET.yaw), sy = Math.sin(NET.yaw);
  const cp = Math.cos(NET.pitch), sp = Math.sin(NET.pitch);
  const F = NET.focal, DIST = NET.dist, CX = W / 2 + NET.ox, CY = H / 2 + NET.oy;
  const near = Math.max(DIST - NET.radius, 1), span = 2 * NET.radius || 1;
  const bins = NET.bins; bins.fill(0);
  for (let i = 0; i < N; i++) {
    const n = nodes[i];
    const x1 = n.x * cy + n.z * sy, z1 = n.z * cy - n.x * sy;
    const y2 = n.y * cp - z1 * sp, z2 = z1 * cp + n.y * sp;
    const denom = DIST - z2;
    const s = denom > 1 ? F / denom : 0;      // behind the camera: not drawn
    px[i] = s ? CX + x1 * s : -1e4; py[i] = s ? CY + y2 * s : -1e4; pr[i] = n.r * s;
    const depth = Math.max(0, Math.min(0.999, (denom - near) / span));
    pf[i] = Math.min(NET_FOG - 1, (depth * NET_FOG) | 0);
    const bin = (depth * NET_BINS) | 0;
    pb[i] = bin; bins[bin]++;                // counting sort, far bins first
  }
  // Painter's algorithm wants far to near. A 256-bin counting sort is O(n), and
  // the order inside a bin is invisible at this scale.
  let run = 0;
  for (let b = NET_BINS - 1; b >= 0; b--) { const c = bins[b]; bins[b] = run; run += c; }
  for (let i = 0; i < N; i++) order[bins[pb[i]]++] = i;

  const table = netPalette();
  const accent = css.getPropertyValue('--accent2').trim();
  const edges = NET.edges, mark = NET.mark;
  if (edges.length) {
    // Drawing the full 178,000 edges costs ~58 ms, which is a visible hitch the
    // moment you let go of a drag. Sampled, both budgets stay inside a frame.
    const budget = NET.moving ? 12000 : 24000;
    const skip = Math.max(1, Math.ceil(edges.length / budget));
    ctx.strokeStyle = css.getPropertyValue('--line').trim();
    ctx.globalAlpha = mark ? 0.05 : (skip > 1 ? 0.22 : 0.14);
    ctx.lineWidth = 0.7;
    ctx.beginPath();
    for (let i = 0; i < edges.length; i += skip) {
      const a = edges[i][0], b = edges[i][1];
      ctx.moveTo(px[a], py[a]); ctx.lineTo(px[b], py[b]);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
  // Drawn between the two node passes below: on top of the grey field, under
  // the people it connects. Painted with the edges it would vanish beneath six
  // thousand grey spheres.
  const focusEdges = () => {
    if (!NET.focusEdges || !NET.focusEdges.length) return;
    ctx.strokeStyle = accent; ctx.globalAlpha = 0.8;
    // Two passes so a rematch reads as a heavier line; width cannot vary inside
    // one path.
    for (const [repeat, width] of [[false, 1.3], [true, 2.6]]) {
      ctx.lineWidth = width;
      ctx.beginPath();
      let any = false;
      for (const e of NET.focusEdges) {
        if ((edges[e][2] > 1) !== repeat) continue;
        const a = edges[e][0], b = edges[e][1];
        ctx.moveTo(px[a], py[a]); ctx.lineTo(px[b], py[b]); any = true;
      }
      if (any) ctx.stroke();
    }
    ctx.globalAlpha = 1;
  };

  ctx.strokeStyle = surface; ctx.lineWidth = 0.8;
  const spheres = only => {
    let cur = -1;
    for (let k = 0; k < N; k++) {
      const i = order[k];
      if (only !== null && (mark[i] > 0) !== only) continue;
      const r = pr[i], x = px[i], y = py[i];
      if (r < 0.3 || x < -r || x > W + r || y < -r || y > H + r) continue;
      const ci = (mark && !mark[i] ? NET_HALF : 0) + pf[i] * NET_RAMP + NET.bucket[i];
      if (ci !== cur) { ctx.fillStyle = table[ci]; cur = ci; }
      if (r < 1.5) { ctx.fillRect(x - r, y - r, r + r, r + r); continue; }
      ctx.beginPath(); ctx.arc(x, y, r, 0, 6.284); ctx.fill();
      if (r > 3) ctx.stroke();               // background ring, so depth reads cleanly
    }
  };
  if (mark) { spheres(false); focusEdges(); spheres(true); }
  else spheres(null);

  if (NET.focusIdx >= 0) {
    const i = NET.focusIdx, r = Math.max(pr[i], 5);
    ctx.beginPath(); ctx.arc(px[i], py[i], r + 2.5, 0, 6.284);
    ctx.fillStyle = surface; ctx.fill();       // a gap, so the lines don't merge into them
    ctx.beginPath(); ctx.arc(px[i], py[i], r, 0, 6.284);
    ctx.fillStyle = accent; ctx.fill();
    ctx.beginPath(); ctx.arc(px[i], py[i], r + 6, 0, 6.284);
    ctx.strokeStyle = accent; ctx.lineWidth = 2; ctx.stroke();
  }
  // Labels on the nearest, biggest spheres only, and never overlapping.
  if (!NET.moving) {
    const placed = [];
    ctx.font = '600 11px ' + css.getPropertyValue('--body');
    ctx.fillStyle = css.getPropertyValue('--ink').trim(); ctx.textAlign = 'center';
    if (NET.focusIdx >= 0) {                   // the highlighted one is always named
      const i = NET.focusIdx;
      placed.push({ x: px[i], y: py[i], w: short(nodes[i].d.name).length * 5.4 });
      ctx.fillText(short(nodes[i].d.name), px[i], py[i] - Math.max(pr[i], 5) - 9);
    }
    for (let k = N - 1; k >= 0 && placed.length < (mark ? 50 : 120); k--) {
      const i = order[k], r = pr[i], x = px[i], y = py[i];
      if (mark ? (!mark[i] || r < 3) : r < 9) continue;
      if (x < -40 || x > W + 40 || y < -20 || y > H + 20) continue;
      const label = short(nodes[i].d.name), wdt = label.length * 5.4;
      if (placed.some(p => Math.abs(p.x - x) < (p.w + wdt) / 2 && Math.abs(p.y - y) < 13)) continue;
      placed.push({ x, y, w: wdt });
      ctx.fillText(label, x, y - r - 4);
    }
  }
  wireNetPointer(cv);
}

/* A slow orbit is what makes the projection read as three-dimensional at a
   glance. It stops whenever the tab is not on screen or the user takes over. */
function spinNet() {
  cancelAnimationFrame(NET.raf); NET.raf = 0;
  if (!NET.spin) { if (NET.moving) settleNet(); return; }
  const tick = () => {
    const on = document.getElementById('p-network');
    if (!NET.spin || !on || !on.classList.contains('on')) { NET.raf = 0; NET.moving = false; drawNet(); return; }
    NET.yaw += 0.0024;
    NET.moving = true;
    drawNet();
    NET.raf = requestAnimationFrame(tick);
  };
  NET.raf = requestAnimationFrame(tick);
}
// While the view is moving, fewer edges are drawn. This puts the full set back
// once it stops.
function settleNet() {
  clearTimeout(NET.idle);
  NET.idle = setTimeout(() => { NET.moving = false; drawNet(); }, 180);
}

let NET_WIRED = false;
function wireNetPointer(cv) {
  if (NET_WIRED) return; NET_WIRED = true;
  let drag = null;
  cv.addEventListener('pointerdown', e => {
    drag = { x: e.clientX, y: e.clientY, yaw: NET.yaw, pitch: NET.pitch,
             ox: NET.ox, oy: NET.oy, pan: e.shiftKey || e.button > 0, moved: 0 };
    NET.spin = false;
    const btn = document.getElementById('net-spin');
    if (btn) btn.setAttribute('aria-pressed', 'false');
    cancelAnimationFrame(NET.raf); NET.raf = 0;
  });
  addEventListener('pointerup', e => {
    if (drag && drag.moved < 4) {
      const bb = cv.getBoundingClientRect(), mx = e.clientX - bb.left, my = e.clientY - bb.top;
      // Nearest sphere under the pointer, front-most first.
      let hit = -1;
      for (let k = NET.order.length - 1; k >= 0; k--) {
        const i = NET.order[k], r = Math.max(NET.pr[i], 4) + 3;
        if (Math.abs(NET.px[i] - mx) < r && Math.hypot(NET.px[i] - mx, NET.py[i] - my) < r) { hit = i; break; }
      }
      if (hit >= 0) openDebater(NET.nodes[hit].id);
    }
    if (drag) { drag = null; settleNet(); }
  });
  addEventListener('pointermove', e => {
    if (!drag) return;
    drag.moved += Math.abs(e.movementX) + Math.abs(e.movementY);
    NET.moving = true;
    if (drag.pan) {
      NET.ox = drag.ox + (e.clientX - drag.x); NET.oy = drag.oy + (e.clientY - drag.y);
    } else {
      NET.yaw = drag.yaw + (e.clientX - drag.x) * 0.006;
      NET.pitch = Math.max(-1.45, Math.min(1.45, drag.pitch + (e.clientY - drag.y) * 0.006));
    }
    drawNet();
  });
  cv.addEventListener('wheel', e => {
    e.preventDefault();
    NET.moving = true;
    const f = Math.exp(e.deltaY * 0.0016);
    NET.dist = Math.max(NET.radius * 0.5, Math.min(NET.radius * 14, NET.dist * f));
    drawNet(); settleNet();
  }, { passive: false });
}

/* ---------------- front search ---------------- */
function buildSearch() {
  const inp = document.getElementById('q'), res = document.getElementById('results');
  let cur = [], idx = -1;
  const run = () => {
    cur = searchAll(inp.value.trim()); idx = -1;
    res.innerHTML = cur.map((r, i) =>
      `<button class="res" data-i="${i}" style="--i:${Math.min(i, 18)}">${resultRow(r)}</button>`).join('');
  };
  // One delegated handler instead of re-binding forty of them per keystroke.
  res.addEventListener('click', e => {
    const b = e.target.closest('.res');
    if (b) openResult(cur[+b.dataset.i]);
  });
  // The index answers in about a millisecond, so there is nothing to debounce.
  inp.addEventListener('input', run);
  inp.addEventListener('keydown', e => {
    if (e.key === 'Enter') { e.preventDefault(); if (cur.length) openResult(cur[idx < 0 ? 0 : idx]); return; }
    if (e.key !== 'ArrowDown' && e.key !== 'ArrowUp') return;
    e.preventDefault(); idx = e.key === 'ArrowDown' ? Math.min(idx + 1, cur.length - 1) : Math.max(idx - 1, 0);
    res.querySelectorAll('.res').forEach((b, i) => b.classList.toggle('sel', i === idx));
    res.querySelectorAll('.res')[idx]?.scrollIntoView({ block: 'nearest' });
  });
  inp.focus();
}

/* ---------------- chrome ---------------- */
const TABS = [['search', 'Search'], ['debaters', 'Debaters'], ['h2h', 'Head to head'],
  ['teams', 'Partnerships'], ['schools', 'Schools'], ['tournaments', 'Tournaments'],
  ['judges', 'Judges'], ['network', 'Network']];
const nav = document.getElementById('tabs');
nav.innerHTML = TABS.map(([k, t], i) => `<button data-k="${k}" aria-selected="${i === 0}">${t}</button>`).join('');
const built = new Set();
function showTab(k) {
  nav.querySelectorAll('button').forEach(b => b.setAttribute('aria-selected', b.dataset.k === k));
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('on', p.id === 'p-' + k));
  if (!built.has(k)) {
    built.add(k);
    ({ debaters: buildDebaters, teams: buildTeams, schools: buildSchools,
       tournaments: buildTourns, judges: buildJudges, network: buildNetwork }[k] || (() => {}))();
  }
  if (k === 'network') layoutNet();
}
nav.querySelectorAll('button').forEach(b => b.onclick = () => showTab(b.dataset.k));

const sel = document.getElementById('season');
sel.innerHTML = `<option value="all">all time</option>` +
  D.seasons.map(s => `<option value="${s}">${s}–${String(s + 1).slice(2)}</option>`).join('');
sel.value = SEASON;
sel.onchange = () => {
  SEASON = sel.value; store.set('season', SEASON);
  built.clear();
  document.querySelectorAll('.panel').forEach(p => { if (p.id !== 'p-search' && p.id !== 'p-h2h') p.innerHTML = ''; });
  const active = nav.querySelector('[aria-selected="true"]').dataset.k;
  built.add('search'); built.add('h2h');
  showTab(active);
  if (document.getElementById('q').value) document.getElementById('q').dispatchEvent(new Event('input'));
};

document.getElementById('shuffle').onclick = () => { PALETTE = makePalette(); applyPalette(PALETTE); if (built.has('network')) drawNet(); };
document.getElementById('theme').onclick = () => {
  const r = document.documentElement;
  const now = r.getAttribute('data-theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
  r.setAttribute('data-theme', now === 'dark' ? 'light' : 'dark');
  store.set('theme', r.getAttribute('data-theme'));
  if (built.has('network')) drawNet();
};
const savedTheme = store.get('theme', null);
if (savedTheme) document.documentElement.setAttribute('data-theme', savedTheme);

slots('gov'); slots('opp'); predict(); buildSearch(); built.add('search'); built.add('h2h');
// Build the search index once the first frame is on screen, so the first
// keystroke never pays for it.
(window.requestIdleCallback || (f => setTimeout(f, 0)))(buildIndex);
