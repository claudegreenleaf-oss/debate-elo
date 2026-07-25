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
   Every debater in the current view, laid out by who they actually played.
   A real force simulation on 12,000 nodes is too slow in a page like this, so
   this runs a few hundred iterations of a cheap spring/repulsion model on a
   grid-bucketed neighbour list, which converges to the same shape: clusters
   are circuits that play each other, and distance is roughly how far apart two
   debaters are in the fixture graph. Colour is rating, area is rounds played.
*/
const NET = { nodes: [], edges: [], zoom: 1, ox: 0, oy: 0, run: null, built: '' };

function buildNetwork() {
  const el = document.getElementById('p-network');
  el.innerHTML = `<div class="controls">
      <div class="slot" style="flex:1 1 260px"><input type="search" id="net-q"
        placeholder="find a debater to highlight…"><div class="ac" id="net-ac"></div></div>
      <select id="net-min"><option value="30">30+ rounds</option><option value="15">15+ rounds</option>
        <option value="8" selected>8+ rounds</option><option value="4">4+ rounds</option>
        <option value="1">everyone</option></select>
      <button class="icon" id="net-fit">fit</button>
    </div>
    <div id="net-wrap"><canvas id="net"></canvas>
      <div class="net-legend"><span class="ramp"></span><span>lower rated</span>
      <span style="margin-left:auto">higher rated</span></div>
      <div class="net-hint">drag to pan · scroll to zoom · click a debater to open them</div>
    </div><div class="count" id="net-info"></div>`;
  autocomplete(document.getElementById('net-q'), document.getElementById('net-ac'), d => {
    NET.focus = d.person_id; document.getElementById('net-q').value = short(d.name); drawNet();
  });
  document.getElementById('net-min').onchange = () => { NET.built = ''; layoutNet(); };
  document.getElementById('net-fit').onclick = () => { fitNet(); drawNet(); };
  layoutNet();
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
  const nodes = pool.map(d => ({
    id: d.person_id, d, r: Math.max(2, Math.sqrt(d.rounds) * 0.62),
    x: (Math.random() - 0.5) * 900, y: (Math.random() - 0.5) * 900, vx: 0, vy: 0,
  }));
  const seen = new Set(), edges = [];
  for (const d of pool) {
    for (const row of (D.history[d.person_id] || [])) {
      if (SEASON !== 'all' && !(tourns[row[0]] && tourns[row[0]].season === +SEASON)) continue;
      const a = idx.get(d.person_id);
      for (const o of row[5]) {
        const b = idx.get(o);
        if (b === undefined || a === b) continue;
        const k = a < b ? a * 1e6 + b : b * 1e6 + a;
        if (seen.has(k)) continue;
        seen.add(k); edges.push([a, b]);
      }
    }
  }
  NET.nodes = nodes; NET.edges = edges;

  // Spring-embed with grid-bucketed repulsion: O(n) per step instead of O(n^2).
  let step = 0;
  const total = nodes.length > 4000 ? 140 : 260;
  const CELL = 46;
  clearInterval(NET.run);
  NET.run = setInterval(() => {
    for (let pass = 0; pass < 8 && step < total; pass++, step++) {
      const k = 1 - step / total;
      const grid = new Map();
      for (const n of nodes) {
        const gx = Math.round(n.x / CELL), gy = Math.round(n.y / CELL);
        const key = gx + ',' + gy;
        let b = grid.get(key); if (!b) { b = []; grid.set(key, b); }
        b.push(n);
      }
      for (const n of nodes) {
        const gx = Math.round(n.x / CELL), gy = Math.round(n.y / CELL);
        for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) {
          const b = grid.get((gx + dx) + ',' + (gy + dy)); if (!b) continue;
          for (const m of b) {
            if (m === n) continue;
            let ddx = n.x - m.x, ddy = n.y - m.y;
            let d2 = ddx * ddx + ddy * ddy;
            if (d2 > CELL * CELL * 4 || d2 === 0) continue;
            const dist = Math.sqrt(d2), want = n.r + m.r + 9;
            if (dist < want) {
              const f = (want - dist) / dist * 0.5;
              n.vx += ddx * f; n.vy += ddy * f;
            } else {
              const f = 26 / d2;
              n.vx += ddx * f; n.vy += ddy * f;
            }
          }
        }
      }
      for (const [a, b] of edges) {
        const n = nodes[a], m = nodes[b];
        const dx = m.x - n.x, dy = m.y - n.y;
        const dist = Math.hypot(dx, dy) || 1, want = 34;
        const f = (dist - want) / dist * 0.012;
        n.vx += dx * f; n.vy += dy * f; m.vx -= dx * f; m.vy -= dy * f;
      }
      for (const n of nodes) {
        n.vx -= n.x * 0.0016; n.vy -= n.y * 0.0016;   // gentle pull to centre
        n.x += n.vx * k; n.y += n.vy * k;
        n.vx *= 0.82; n.vy *= 0.82;
      }
    }
    drawNet();
    info.textContent = step < total
      ? `laying out ${nodes.length.toLocaleString()} debaters… ${Math.round(step / total * 100)}%`
      : `${nodes.length.toLocaleString()} debaters, ${edges.length.toLocaleString()} pairings that met`;
    if (step >= total) { clearInterval(NET.run); NET.run = null; fitNet(); drawNet(); }
  }, 16);
  fitNet();
}

function fitNet() {
  const cv = document.getElementById('net'); if (!cv || !NET.nodes.length) return;
  const W = cv.parentElement.clientWidth, H = 560;
  let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
  for (const n of NET.nodes) { x0 = Math.min(x0, n.x); x1 = Math.max(x1, n.x); y0 = Math.min(y0, n.y); y1 = Math.max(y1, n.y); }
  NET.zoom = Math.min(W / (x1 - x0 + 80), H / (y1 - y0 + 80)) || 1;
  NET.ox = W / 2 - ((x0 + x1) / 2) * NET.zoom;
  NET.oy = H / 2 - ((y0 + y1) / 2) * NET.zoom;
}

function eloColour(elo, alpha) {
  // One hue ramp from the palette: light = weaker, saturated = stronger.
  const t = Math.max(0, Math.min(1, (elo - 1350) / 500));
  const css = getComputedStyle(document.documentElement);
  const h = css.getPropertyValue('--h').trim() || 152;
  const dark = document.documentElement.getAttribute('data-theme') === 'dark'
    || (!document.documentElement.getAttribute('data-theme') && matchMedia('(prefers-color-scheme: dark)').matches);
  const l = dark ? 30 + t * 45 : 78 - t * 46;
  const sat = 12 + t * 58;
  return `hsl(${h} ${sat}% ${l}% / ${alpha})`;
}

function drawNet() {
  const cv = document.getElementById('net'); if (!cv || !NET.nodes.length) return;
  const W = cv.parentElement.clientWidth, H = 560, dpr = devicePixelRatio || 1;
  cv.width = W * dpr; cv.height = H * dpr; cv.style.width = W + 'px'; cv.style.height = H + 'px';
  const ctx = cv.getContext('2d'); ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const css = getComputedStyle(document.documentElement);
  ctx.fillStyle = css.getPropertyValue('--surface').trim(); ctx.fillRect(0, 0, W, H);
  const Z = NET.zoom, OX = NET.ox, OY = NET.oy;
  const px = n => n.x * Z + OX, py = n => n.y * Z + OY;

  ctx.strokeStyle = css.getPropertyValue('--line').trim();
  ctx.globalAlpha = Z > 1.4 ? 0.5 : 0.16; ctx.lineWidth = Math.min(Z * 0.5, 1);
  ctx.beginPath();
  const skip = NET.edges.length > 60000 && Z < 1.2 ? 3 : 1;
  for (let i = 0; i < NET.edges.length; i += skip) {
    const a = NET.nodes[NET.edges[i][0]], b = NET.nodes[NET.edges[i][1]];
    ctx.moveTo(px(a), py(a)); ctx.lineTo(px(b), py(b));
  }
  ctx.stroke(); ctx.globalAlpha = 1;

  for (const n of NET.nodes) {
    const r = Math.max(1.2, n.r * Z);
    ctx.beginPath(); ctx.arc(px(n), py(n), r, 0, 7);
    ctx.fillStyle = eloColour(n.d.elo, 0.95); ctx.fill();
    if (r > 3) { ctx.lineWidth = 0.7; ctx.strokeStyle = css.getPropertyValue('--surface').trim(); ctx.stroke(); }
  }
  if (NET.focus != null) {
    const n = NET.nodes.find(x => x.id === NET.focus);
    if (n) {
      ctx.beginPath(); ctx.arc(px(n), py(n), Math.max(n.r * Z, 6) + 4, 0, 7);
      ctx.strokeStyle = css.getPropertyValue('--accent2').trim(); ctx.lineWidth = 2; ctx.stroke();
    }
  }
  // Labels only once zoomed in, biggest first, and never overlapping.
  if (Z > 1.5) {
    const placed = [];
    ctx.font = '600 11px ' + css.getPropertyValue('--body');
    ctx.fillStyle = css.getPropertyValue('--ink').trim(); ctx.textAlign = 'center';
    for (const n of [...NET.nodes].sort((a, b) => b.r - a.r)) {
      const x = px(n), y = py(n); if (x < -40 || x > W + 40 || y < -20 || y > H + 20) continue;
      const label = short(n.d.name), wdt = label.length * 5.4;
      if (placed.some(p => Math.abs(p.x - x) < (p.w + wdt) / 2 && Math.abs(p.y - y) < 13)) continue;
      placed.push({ x, y, w: wdt });
      ctx.fillText(label, x, y - Math.max(n.r * Z, 3) - 4);
      if (placed.length > 220) break;
    }
  }
  wireNetPointer(cv, W, H);
}

let NET_WIRED = false;
function wireNetPointer(cv, W, H) {
  if (NET_WIRED) return; NET_WIRED = true;
  let drag = null;
  cv.addEventListener('pointerdown', e => { drag = { x: e.clientX, y: e.clientY, ox: NET.ox, oy: NET.oy, moved: 0 }; });
  addEventListener('pointerup', e => {
    if (drag && drag.moved < 4) {
      const bb = cv.getBoundingClientRect(), mx = e.clientX - bb.left, my = e.clientY - bb.top;
      let hit = null, bd = 14;
      for (const n of NET.nodes) {
        const d = Math.hypot(n.x * NET.zoom + NET.ox - mx, n.y * NET.zoom + NET.oy - my);
        if (d < Math.max(n.r * NET.zoom, 4) + 3 && d < bd) { bd = d; hit = n; }
      }
      if (hit) openDebater(hit.id);
    }
    drag = null;
  });
  addEventListener('pointermove', e => {
    if (!drag) return;
    drag.moved += Math.abs(e.movementX) + Math.abs(e.movementY);
    NET.ox = drag.ox + (e.clientX - drag.x); NET.oy = drag.oy + (e.clientY - drag.y);
    drawNet();
  });
  cv.addEventListener('wheel', e => {
    e.preventDefault();
    const bb = cv.getBoundingClientRect(), mx = e.clientX - bb.left, my = e.clientY - bb.top;
    const f = Math.exp(-e.deltaY * 0.0016), z = Math.max(0.15, Math.min(14, NET.zoom * f));
    NET.ox = mx - (mx - NET.ox) * (z / NET.zoom); NET.oy = my - (my - NET.oy) * (z / NET.zoom);
    NET.zoom = z; drawNet();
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
