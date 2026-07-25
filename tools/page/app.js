/* NPDL ratings browser — all client-side, no server. */
const D = JSON.parse(document.getElementById('bundle').textContent);
const P = D.params, SCALE = 400;

const expand = t => t.rows.map(r => { const o = {}; for (let i = 0; i < t.fields.length; i++) o[t.fields[i]] = r[i]; return o; });
const debaters = expand(D.debaters);
const byId = new Map(debaters.map(d => [d.person_id, d]));
const teams = expand(D.teams), schools = expand(D.schools),
      tourns = expand(D.tournaments), judges = expand(D.judges),
      seasonRanks = expand(D.season_ranks);
// Head-to-head is derived rather than shipped: every meeting is already in the
// round history, so sending it twice only made the file bigger.
// Per-tournament performance, folded up from the round history rather than
// shipped separately.
function perfAt(pid) {
  const out = new Map();
  for (const r of (D.history[pid] || [])) {
    let e = out.get(r[0]);
    if (!e) { e = { t: r[0], w: 0, n: 0, elim: 0, lastElimWon: null }; out.set(r[0], e); }
    e.w += r[4]; e.n++;
    if (r[2]) { e.elim = 1; e.lastElimWon = r[4] > 0.5; }
  }
  return [...out.values()];
}
const h2h = (() => {
  const m = new Map();
  for (const [pid, rows] of Object.entries(D.history)) {
    const a = +pid;
    for (const r of rows) for (const b of r[5]) {
      if (a > b) continue;
      const k = a + '|' + b, e = m.get(k) || [0, 0];
      e[0]++; if (r[4] > 0.5) e[1]++;
      m.set(k, e);
    }
  }
  return m;
})();
const TITLE_LABEL = Object.fromEntries(D.titles);
const TITLE_ORDER = D.titles.map(t => t[0]);

const short = n => String(n || '').split(' (')[0];
const esc = s => String(s ?? '').replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const num = v => v == null ? '' : (typeof v === 'number' ? (Number.isInteger(v) ? v.toLocaleString() : v.toFixed(1)) : v);

/* ---------------- state, persisted ---------------- */
const store = {
  get(k, d) { try { const v = localStorage.getItem('npdl.' + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
  set(k, v) { try { localStorage.setItem('npdl.' + k, JSON.stringify(v)); } catch {} }
};
let SEASON = store.get('season', 'all');

/* ---------------- palette ---------------- */
function hsl(h, s, l) { return `hsl(${h} ${s}% ${l}%)`; }
function lum(h, s, l) { // rough relative luminance for contrast guarding
  s /= 100; l /= 100;
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(((h / 60) % 2) - 1)), m = l - c / 2;
  let r, g, b;
  if (h < 60) [r, g, b] = [c, x, 0]; else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x]; else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c]; else [r, g, b] = [c, 0, x];
  const f = v => { v += m; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4); };
  return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b);
}
const contrast = (a, b) => { const [x, y] = a > b ? [a, b] : [b, a]; return (x + 0.05) / (y + 0.05); };

function makePalette(seed) {
  const h = seed ?? Math.floor(Math.random() * 360);
  const alt = (h + 150 + Math.floor(Math.random() * 60)) % 360;
  const sat = 26 + Math.floor(Math.random() * 30);
  // Accent lightness is pushed until it clears 4.5:1 on the light surface,
  // so a random palette can never produce unreadable text.
  let aL = 42;
  while (contrast(lum(h, sat + 20, aL), lum(h, 8, 97)) < 4.5 && aL > 18) aL -= 2;
  return { h, alt, sat, aL };
}
function applyPalette(p) {
  const r = document.documentElement.style;
  r.setProperty('--h', p.h); r.setProperty('--alt', p.alt);
  r.setProperty('--sat', p.sat + '%'); r.setProperty('--aL', p.aL + '%');
  store.set('palette', p);
}
let PALETTE = store.get('palette', makePalette(152));
applyPalette(PALETTE);

/* ---------------- title badges ---------------- */
const TITLE_SVG = {
  ATGM: '<path d="M8 1.2 9.9 5.4l4.6.5-3.4 3.1.9 4.5L8 11.3 4 13.5l.9-4.5L1.5 5.9l4.6-.5z"/>',
  GM: '<path d="M2 12h12l1-7-3.5 2.5L8 3 4.5 7.5 1 5z"/>',
  IM: '<path d="M3 13V6l5-3 5 3v7H9.5V9h-3v4z"/>',
  FM: '<path d="M4 2h8v5a4 4 0 0 1-8 0zM6 12h4v2H6z"/>',
  CM: '<circle cx="8" cy="8" r="5.5"/>'
};
function badge(code) {
  if (!code) return '';
  return `<svg class="t t-${code}" viewBox="0 0 16 16" aria-hidden="true"><title>${TITLE_LABEL[code]}</title>${TITLE_SVG[code] || ''}</svg>`;
}
function nameCell(d) {
  return `${badge(d.title)}${mileBadge(d.milestone)}<span class="nm">${esc(short(d.name))}</span>` +
    (d.name_certain ? '' : '<span class="q" title="Tabroom never published this name">?</span>');
}

/* ---------------- season filtering ---------------- */
const activeIn = (d, s) => s === 'all' || (d.first_season <= +s && d.last_season >= +s);
const seasonRankOf = (pid, s) => s === 'all' ? null : seasonRanks.find(r => r.person_id === pid && r.season === +s);
function debaterView(d) {
  if (SEASON === 'all') return d;
  const sr = seasonRankOf(d.person_id, SEASON);
  return sr ? { ...d, elo: sr.elo, rounds: sr.rounds, win_pct: sr.win_pct, rank: sr.rank, _season: true } : null;
}
function currentDebaters() {
  if (SEASON === 'all') return debaters;
  return debaters.map(debaterView).filter(Boolean).sort((a, b) => b.elo - a.elo);
}

/* ---------------- fuzzy search ---------------- */
function fuzzy(q, s) {
  q = q.toLowerCase(); s = String(s || '').toLowerCase();
  if (!q) return 0;
  const i = s.indexOf(q);
  if (i === 0) return 1000 - s.length;
  if (i > 0) return 700 - i - s.length * 0.1;
  let qi = 0, score = 0, last = -1;
  for (let si = 0; si < s.length && qi < q.length; si++) {
    if (s[si] === q[qi]) { score += last === si - 1 ? 6 : 2; last = si; qi++; }
  }
  return qi === q.length ? 200 + score - s.length * 0.1 : -1;
}
// Score a person on their whole name, their surname and their first name
// separately: typing a surname should find them even though the full name
// starts with something else.
function nameScore(q, full) {
  const n = short(full);
  const parts = n.split(/\s+/).filter(Boolean);
  let best = fuzzy(q, n);
  for (const p of parts) best = Math.max(best, fuzzy(q, p) - 4);
  return best;
}
function searchAll(q, limit = 40) {
  if (!q || q.length < 2) return [];
  const out = [];
  for (const d of currentDebaters()) {
    const s = Math.max(nameScore(q, d.name), fuzzy(q, d.school_c || d.school) - 260);
    // A debater Tabroom actually named outranks one we could only guess at.
    if (s > 0) out.push({ kind: 'debater',
      score: s + 300 + (d.name_certain ? 40 : 0) + (d.rank ? 60 - Math.min(d.rank, 60) : 0), o: d });
  }
  for (const t of teams) { const s = fuzzy(q, t.team); if (s > 0) out.push({ kind: 'team', score: s + 120, o: t }); }
  for (const s0 of schools) { const s = fuzzy(q, s0.school); if (s > 0) out.push({ kind: 'school', score: s + 80, o: s0 }); }
  for (const t of tourns) { const s = fuzzy(q, t.name); if (s > 0) out.push({ kind: 'tournament', score: s + 40, o: t }); }
  for (const j of judges) { const s = fuzzy(q, j.name); if (s > 0) out.push({ kind: 'judge', score: s, o: j }); }
  return out.sort((a, b) => b.score - a.score).slice(0, limit);
}
function resultRow(r) {
  const o = r.o;
  if (r.kind === 'debater') return `${badge(o.title)}<span class="nm k-deb">${esc(short(o.name))}</span>` +
    `<span class="meta">${esc(o.school_c || o.school || '')}${o.region ? ' · ' + esc(o.region) : ''} · ${o.elo}${o.rank ? ' · #' + o.rank : ''} · ${o.rounds}r</span>`;
  if (r.kind === 'team') return `<span class="nm k-team">${esc(o.team)}</span><span class="meta">partnership · ${o.team_elo} · ${o.rounds}r</span>`;
  if (r.kind === 'school') return `<span class="nm k-school">${esc(o.school)}</span><span class="meta">school · ${o.region || ''} · ${o.debaters} debaters</span>`;
  if (r.kind === 'tournament') return `<span class="nm k-tourn">${esc(o.name)}</span><span class="meta">tournament · ${String(o.date || '').slice(0, 10)} · ${o.matches} debates</span>`;
  return `<span class="nm k-judge">${esc(o.name)}</span><span class="meta">judge · ${o.ballots} ballots</span>`;
}
function openResult(r) {
  if (r.kind === 'debater') return openDebater(r.o.person_id);
  if (r.kind === 'school') return openSchool(r.o.school);
  if (r.kind === 'tournament') return openTourn(r.o.tourn_id);
  if (r.kind === 'judge') return openJudge(r.o.judge_id);
  if (r.kind === 'team') return openDebater(r.o.person_a);
}

/* ---------------- rating chart ---------------- */
function ratingChart(rows, w = 660, h = 190) {
  if (rows.length < 2) return '<p class="muted">Not enough rounds to plot.</p>';
  const pad = { l: 42, r: 14, t: 12, b: 22 };
  const pts = rows.map((r, i) => ({ x: i, y: r[6] + r[7], r }));
  const ys = pts.map(p => p.y), lo = Math.min(...ys), hi = Math.max(...ys);
  const span = Math.max(hi - lo, 40), y0 = lo - span * 0.12, y1 = hi + span * 0.12;
  const X = i => pad.l + (i / (pts.length - 1)) * (w - pad.l - pad.r);
  const Y = v => pad.t + (1 - (v - y0) / (y1 - y0)) * (h - pad.t - pad.b);
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${X(p.x).toFixed(1)},${Y(p.y).toFixed(1)}`).join('');
  const area = `${line}L${X(pts.length - 1).toFixed(1)},${Y(y0)}L${X(0).toFixed(1)},${Y(y0)}Z`;
  const ticks = [y0, (y0 + y1) / 2, y1].map(v =>
    `<line x1="${pad.l}" x2="${w - pad.r}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" class="grid"/>` +
    `<text x="${pad.l - 7}" y="${(Y(v) + 3.5).toFixed(1)}" class="ax" text-anchor="end">${Math.round(v)}</text>`).join('');
  const last = pts[pts.length - 1];
  return `<svg class="chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="Rating over time">
    ${ticks}<path d="${area}" class="area"/><path d="${line}" class="line"/>
    <circle cx="${X(last.x).toFixed(1)}" cy="${Y(last.y).toFixed(1)}" r="4" class="end"/>
    <rect x="${pad.l}" y="${pad.t}" width="${w - pad.l - pad.r}" height="${h - pad.t - pad.b}" fill="transparent" class="hit"/>
    <g class="cross" style="display:none"><line class="ch" y1="${pad.t}" y2="${h - pad.b}"/><circle r="4.5" class="cd"/></g>
  </svg><div class="tip" hidden></div>`;
}
function wireChart(host, rows) {
  const svg = host.querySelector('svg.chart'); if (!svg) return;
  const tip = host.querySelector('.tip'), cross = svg.querySelector('.cross');
  const pts = rows.map((r, i) => ({ i, y: r[6] + r[7], r }));
  const w = 660, pad = { l: 42, r: 14, t: 12, b: 22 }, h = 190;
  const ys = pts.map(p => p.y), lo = Math.min(...ys), hi = Math.max(...ys);
  const span = Math.max(hi - lo, 40), y0 = lo - span * 0.12, y1 = hi + span * 0.12;
  const X = i => pad.l + (i / (pts.length - 1)) * (w - pad.l - pad.r);
  const Y = v => pad.t + (1 - (v - y0) / (y1 - y0)) * (h - pad.t - pad.b);
  svg.addEventListener('pointermove', e => {
    const bb = svg.getBoundingClientRect(), px = (e.clientX - bb.left) / bb.width * w;
    let best = 0, bd = 1e9;
    pts.forEach(p => { const d = Math.abs(X(p.i) - px); if (d < bd) { bd = d; best = p.i; } });
    const p = pts[best], t = tourns[p.r[0]] || {};
    cross.style.display = ''; cross.querySelector('.ch').setAttribute('x1', X(p.i)); cross.querySelector('.ch').setAttribute('x2', X(p.i));
    cross.querySelector('.cd').setAttribute('cx', X(p.i)); cross.querySelector('.cd').setAttribute('cy', Y(p.y));
    tip.hidden = false;
    tip.innerHTML = `<b>${esc(t.name || '')}</b><br>${esc(String(t.date || '').slice(0, 10))} · round ${esc(p.r[1])}` +
      `<br>${p.r[4] > .5 ? 'won' : p.r[4] < .5 ? 'lost' : 'split'} · <span class="${p.r[7] >= 0 ? 'up' : 'dn'}">${p.r[7] >= 0 ? '+' : ''}${p.r[7]}</span> → ${Math.round(p.y)}`;
    const hb = host.getBoundingClientRect();
    tip.style.left = Math.min(Math.max(e.clientX - hb.left - 70, 4), hb.width - 165) + 'px';
    tip.style.top = (Y(p.y) / h * svg.getBoundingClientRect().height - 62) + 'px';
  });
  svg.addEventListener('pointerleave', () => { cross.style.display = 'none'; tip.hidden = true; });
}

/* ---------------- dialogs ---------------- */
const dl = document.getElementById('dl');
function show(title, sub, body) {
  document.getElementById('dl-title').innerHTML = title;
  document.getElementById('dl-sub').innerHTML = sub;
  document.getElementById('dl-body').innerHTML = body;
  if (!dl.open) dl.showModal();
  dl.querySelector('.dl-body').scrollTop = 0;
  return document.getElementById('dl-body');
}
function statGrid(cells) {
  return `<div class="grid">${cells.map(([l, v, s]) =>
    `<div><span>${l}</span><b>${v}</b><em>${s || ''}</em></div>`).join('')}</div>`;
}

function openDebater(id) {
  id = +id; const d = byId.get(id); if (!d) return;
  const hist = D.history[id] || [], brk = perfAt(id);
  const inSeason = r => SEASON === 'all' || (tourns[r[0]] && tourns[r[0]].season === +SEASON);
  const rows = hist.filter(inSeason);
  const sr = seasonRankOf(id, SEASON);
  const elo = sr ? sr.elo : d.elo, rank = sr ? sr.rank : d.rank;

  const opp = new Map();
  for (const r of rows) for (const o of r[5]) {
    const e = opp.get(o) || [0, 0]; e[0]++; if (r[4] > .5) e[1]++; opp.set(o, e);
  }
  const oppRows = [...opp.entries()].map(([pid, [n, w]]) => ({ pid, n, w, o: byId.get(pid) }))
    .filter(x => x.o).sort((a, b) => b.n - a.n).slice(0, 40);

  const body = show(
    `${badge(d.title)}${esc(short(d.name))}`,
    `${esc(d.school_c || d.school || '')}${d.region ? ' · ' + esc(d.region) : ''} · ` +
    `${d.first_season}–${d.last_season}${d.title ? ' · ' + TITLE_LABEL[d.title] : ''}` +
    `${d.milestone ? ' · ' + MILE_LABEL[d.milestone] : ''}`,
    statGrid([
      [`Rating${tip(D.notes.elo)}`, ranked(elo, rank, SEASON === 'all' ? D.counts.ranked : null),
        SEASON === 'all' ? 'all time' : 'that season'],
      [`Peak${tip(D.notes.peak_elo)}`, ranked(d.peak_elo, rankIn(debaters, 'peak_elo', d.peak_elo), debaters.length), 'career high'],
      [`Performance${tip(D.notes.perf)}`, ranked(d.perf, rankIn(debaters, 'perf', d.perf), debaters.length), 'implied by results'],
      [`Opposition faced${tip(D.notes.sos)}`, int0(d.sos), 'mean opponent rating'],
      [`Form${tip(D.notes.form)}`, d.form == null ? '—' : signed(d.form), 'last ten rounds'],
      [`Record${tip(D.notes.win_pct)}`, dec1(sr ? sr.win_pct : d.win_pct) + '%', `${rows.length} rounds`],
      [`Speaks${tip(D.notes.z_adj_mean)}`, d.z_adj_mean == null ? '—' : dec1(d.z_adj_mean),
        d.ballots ? `${d.ballots} ballots` : ''],
      [`Percentile${tip(D.notes.percentile)}`, d.percentile == null ? '—' : dec1(d.percentile), 'of rated debaters'],
    ]) +
    `<h4>Rating over time</h4><div class="chart-host">${ratingChart(rows)}</div>` +
    `<h4>Tournaments</h4>${brkTable(brk)}` +
    `<h4>Rounds <span class="sortbar"><button data-s="time" class="on">chronological</button>` +
    `<button data-s="best">best</button><button data-s="worst">worst</button></span></h4>` +
    `<div id="rounds"></div>` +
    (oppRows.length ? `<h4>Opponents faced</h4>${oppTable(oppRows)}` : '')
  );
  wireChart(body.querySelector('.chart-host'), rows);
  const paint = mode => {
    let r = [...rows];
    if (mode === 'best') r.sort((a, b) => b[8] - a[8]);
    else if (mode === 'worst') r.sort((a, b) => a[8] - b[8]);
    body.querySelector('#rounds').innerHTML = roundsTable(r);
    body.querySelectorAll('#rounds tr[data-p]').forEach(tr =>
      tr.onclick = () => openDebater(tr.dataset.p));
  };
  paint('time');
  body.querySelectorAll('.sortbar button').forEach(b => b.onclick = () => {
    body.querySelectorAll('.sortbar button').forEach(x => x.classList.toggle('on', x === b));
    paint(b.dataset.s);
  });
  body.querySelectorAll('[data-open]').forEach(el => el.onclick = () => {
    const [k, v] = el.dataset.open.split(':');
    k === 'd' ? openDebater(v) : k === 't' ? openTourn(v) : openSchool(v);
  });
}
function roundsTable(rows) {
  if (!rows.length) return '<p class="muted">No rounds in this season.</p>';
  return `<div class="scroll"><table><thead><tr><th>Date</th><th>Tournament</th><th>Round</th>
    <th>Side</th><th>Result</th><th>Opponents</th><th class="num">Elo</th><th class="num">±</th></tr></thead><tbody>` +
    rows.map(r => {
      const t = tourns[r[0]] || {};
      const res = r[4] > .5 ? '<span class="w">W</span>' : r[4] < .5 ? '<span class="l">L</span>' : '<span class="s">½</span>';
      const opps = r[5].map(o => byId.get(o)).filter(Boolean);
      return `<tr data-p="${opps[0] ? opps[0].person_id : ''}">
        <td>${esc(String(t.date || '').slice(0, 10))}</td>
        <td class="tn">${esc(t.name || '')}</td>
        <td>${esc(r[1])}${r[2] ? ' <span class="elim">elim</span>' : ''}</td>
        <td>${r[3] ? 'Opp' : 'Gov'}</td><td>${res}${r[8] > 1 ? `<span class="bal">${r[9]}j</span>` : ''}</td>
        <td>${opps.map(o => badge(o.title) + esc(short(o.name))).join(' & ')}</td>
        <td class="num">${Math.round(r[6] + r[7])}</td>
        <td class="num ${r[7] >= 0 ? 'up' : 'dn'}">${r[7] >= 0 ? '+' : ''}${r[7]}</td></tr>`;
    }).join('') + '</tbody></table></div>';
}
function brkTable(brk) {
  const rows = brk.filter(b => SEASON === 'all' || (tourns[b.t] && tourns[b.t].season === +SEASON))
    .sort((a, b) => String((tourns[b.t] || {}).date).localeCompare(String((tourns[a.t] || {}).date)));
  if (!rows.length) return '<p class="muted">None this season.</p>';
  return `<div class="scroll"><table><thead><tr><th>Date</th><th>Tournament</th>
    <th class="num">Record</th><th class="num">Rounds</th><th>Result</th></tr></thead><tbody>` +
    rows.map(b => {
      const t = tourns[b.t] || {};
      const res = b.elim ? (b.lastElimWon ? 'won the final round' : 'reached elims') : 'prelims only';
      return `<tr data-open="t:${t.tourn_id}"><td>${esc(String(t.date || '').slice(0, 10))}</td>
        <td class="tn">${esc(t.name || '')}</td>
        <td class="num">${dec1(b.w)}–${dec1(b.n - b.w)}</td>
        <td class="num">${b.n}</td>
        <td>${b.elim ? '<span class="broke">' + res + '</span>' : res}</td></tr>`;
    }).join('') + '</tbody></table></div>';
}
function oppTable(rows) {
  return `<div class="scroll"><table><thead><tr><th>Opponent</th><th>School</th>
    <th class="num">Met</th><th class="num">W–L</th><th class="num">Their Elo</th></tr></thead><tbody>` +
    rows.map(x => `<tr data-open="d:${x.pid}"><td>${badge(x.o.title)}${esc(short(x.o.name))}</td>
      <td>${esc(x.o.school_c || x.o.school || '')}</td><td class="num">${x.n}</td>
      <td class="num">${x.w}–${x.n - x.w}</td><td class="num">${x.o.elo}</td></tr>`).join('') +
    '</tbody></table></div>';
}

function wireOpens() {
  document.querySelectorAll('[data-open]').forEach(el => el.onclick = () => {
    const [k, v] = el.dataset.open.split(':');
    k === 'd' ? openDebater(v) : k === 't' ? openTourn(v) : k === 's' ? openSchool(v) : openJudge(v);
  });
}
