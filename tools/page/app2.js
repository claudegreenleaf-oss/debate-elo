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
    if (q) r = r.filter(x => (opts.searchIn || ['name']).some(f => fuzzy(q, x[f]) > 0));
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
  inp.addEventListener('input', () => { q = inp.value.trim(); draw(); });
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
    { k: 'team_elo', t: 'Team Elo', n: 1, f: t => int0(t.team_elo) },
    { k: 'rounds', t: 'Rounds', n: 1, f: t => int0(t.rounds) },
    { k: 'wins', t: 'Wins', n: 1, f: t => dec1(t.wins) },
    { k: 'win_pct', t: 'Win %', n: 1, f: t => dec1(t.win_pct) },
    { k: 'seasons', t: 'Seasons' },
  ], { sort: 'team_elo', ph: 'filter partnerships…', searchIn: ['team', 'school'],
       open: t => 'd:' + t.person_a,
       ranges: [{ k: 'team_elo', t: 'Team Elo' }, { k: 'rounds', t: 'Rounds' }, { k: 'win_pct', t: 'Win %' }] });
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
    cur = currentDebaters().map(d => ({ d, s: nameScore(q, d.name) + (d.name_certain ? 40 : 0) }))
      .filter(x => x.s > 0).sort((a, b) => b.s - a.s).slice(0, 30).map(x => x.d);
    ac.innerHTML = cur.map((d, i) => `<div data-i="${i}">${badge(d.title)}<b>${esc(short(d.name))}</b>
      <span class="m">${esc(d.school_c || d.school || '')} · ${d.elo} · ${d.rounds}r</span></div>`).join('')
      || '<div class="m">no match</div>';
    ac.classList.add('on'); idx = -1;
    [...ac.children].forEach(c => c.onclick = () => { if (c.dataset.i !== undefined) { pick(cur[+c.dataset.i]); ac.classList.remove('on'); inp.value = ''; } });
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

/* ---------------- network ---------------- */
let netFocus = null;
function buildNetwork() {
  const el = document.getElementById('p-network');
  el.innerHTML = `<div class="controls"><div class="slot" style="flex:1 1 300px">
      <input type="search" id="net-q" placeholder="pick a debater to map…"><div class="ac" id="net-ac"></div></div>
      <select id="net-depth"><option value="1">opponents</option><option value="2">opponents + theirs</option></select>
    </div><div id="net-wrap"><canvas id="net"></canvas><div class="net-legend">
      <span><i class="dot-win"></i>beat them</span><span><i class="dot-loss"></i>lost to them</span>
      <span><i class="dot-both"></i>split</span></div></div><div class="count" id="net-info"></div>`;
  autocomplete(document.getElementById('net-q'), document.getElementById('net-ac'), d => {
    netFocus = d.person_id; document.getElementById('net-q').value = short(d.name); drawNet();
  });
  document.getElementById('net-depth').onchange = drawNet;
  if (netFocus) drawNet();
}
function drawNet() {
  const cv = document.getElementById('net'); if (!cv || !netFocus) return;
  const depth = +document.getElementById('net-depth').value;
  const wrap = cv.parentElement, W = wrap.clientWidth, H = 460;
  cv.width = W * devicePixelRatio; cv.height = H * devicePixelRatio;
  cv.style.width = W + 'px'; cv.style.height = H + 'px';
  const ctx = cv.getContext('2d'); ctx.scale(devicePixelRatio, devicePixelRatio);

  const edges = new Map();
  const addFrom = pid => {
    for (const r of (D.history[pid] || [])) {
      if (SEASON !== 'all' && !(tourns[r[0]] && tourns[r[0]].season === +SEASON)) continue;
      for (const o of r[5]) {
        const k = pid + '>' + o, e = edges.get(k) || { a: pid, b: o, w: 0, l: 0 };
        r[4] > .5 ? e.w++ : e.l++; edges.set(k, e);
      }
    }
  };
  addFrom(netFocus);
  let ring1 = [...new Set([...edges.values()].map(e => e.b))];
  if (depth === 2) ring1.slice(0, 40).forEach(addFrom);

  const nodes = new Map();
  const push = (id, ring) => { if (!nodes.has(id)) nodes.set(id, { id, ring, x: 0, y: 0 }); };
  push(netFocus, 0); ring1.forEach(id => push(id, 1));
  if (depth === 2) [...edges.values()].forEach(e => { push(e.a, nodes.get(e.a)?.ring ?? 2); push(e.b, nodes.get(e.b)?.ring ?? 2); });

  const list = [...nodes.values()];
  const byRing = { 0: [], 1: [], 2: [] };
  list.forEach(n => byRing[n.ring].push(n));
  byRing[0].forEach(n => { n.x = W / 2; n.y = H / 2; });
  [1, 2].forEach(ring => {
    const arr = byRing[ring], R = ring === 1 ? Math.min(W, H) * 0.29 : Math.min(W, H) * 0.45;
    arr.sort((a, b) => (byId.get(b.id)?.elo || 0) - (byId.get(a.id)?.elo || 0));
    arr.forEach((n, i) => { const a = (i / Math.max(arr.length, 1)) * Math.PI * 2 - Math.PI / 2;
      n.x = W / 2 + Math.cos(a) * R; n.y = H / 2 + Math.sin(a) * R; });
  });

  const css = getComputedStyle(document.documentElement);
  const win = css.getPropertyValue('--good').trim(), loss = css.getPropertyValue('--bad').trim(),
        both = css.getPropertyValue('--muted').trim(), ink = css.getPropertyValue('--ink').trim();
  ctx.clearRect(0, 0, W, H);
  for (const e of edges.values()) {
    const a = nodes.get(e.a), b = nodes.get(e.b); if (!a || !b) continue;
    ctx.strokeStyle = e.w && e.l ? both : e.w ? win : loss;
    ctx.globalAlpha = 0.5; ctx.lineWidth = Math.min(1 + (e.w + e.l) * 0.6, 4);
    ctx.beginPath(); ctx.moveTo(a.x, a.y); ctx.lineTo(b.x, b.y); ctx.stroke();
  }
  ctx.globalAlpha = 1;
  for (const n of list) {
    const d = byId.get(n.id); if (!d) continue;
    const r = n.ring === 0 ? 11 : Math.max(4, Math.min(9, (d.rounds || 1) ** 0.42));
    ctx.beginPath(); ctx.arc(n.x, n.y, r, 0, 7);
    ctx.fillStyle = n.ring === 0 ? css.getPropertyValue('--accent').trim() : css.getPropertyValue('--surface').trim();
    ctx.fill(); ctx.lineWidth = 2; ctx.strokeStyle = n.ring === 0 ? css.getPropertyValue('--accent').trim() : ink;
    ctx.globalAlpha = n.ring === 0 ? 1 : .55; ctx.stroke(); ctx.globalAlpha = 1;
    if (n.ring <= 1 && list.length < 90) {
      ctx.fillStyle = ink; ctx.font = (n.ring ? '10px ' : '600 12px ') + css.getPropertyValue('--body');
      ctx.textAlign = 'center';
      ctx.fillText(short(d.name), n.x, n.y - r - 5);
    }
  }
  cv.onclick = ev => {
    const bb = cv.getBoundingClientRect(), mx = ev.clientX - bb.left, my = ev.clientY - bb.top;
    let hit = null, bd = 16;
    for (const n of list) { const dd = Math.hypot(n.x - mx, n.y - my); if (dd < bd) { bd = dd; hit = n; } }
    if (hit) openDebater(hit.id);
  };
  const f = byId.get(netFocus);
  document.getElementById('net-info').textContent =
    `${short(f.name)} — ${ring1.length} distinct opponents${depth === 2 ? `, ${list.length} people in view` : ''}. Click any node to open them.`;
}

/* ---------------- front search ---------------- */
function buildSearch() {
  const inp = document.getElementById('q'), res = document.getElementById('results');
  let cur = [], idx = -1;
  const run = () => {
    cur = searchAll(inp.value.trim()); idx = -1;
    res.innerHTML = cur.map((r, i) =>
      `<button class="res" data-i="${i}" style="--i:${Math.min(i, 18)}">${resultRow(r)}</button>`).join('');
    res.querySelectorAll('.res').forEach(b => b.onclick = () => openResult(cur[+b.dataset.i]));
  };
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
  if (k === 'network') drawNet();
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
