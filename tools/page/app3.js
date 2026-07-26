/* School, judge and tournament pages; numeric filters; awards. */

/* ---------- formatting ---------- */
const dec1 = v => v == null || v === '' ? '' : Number(v).toFixed(1);
const int0 = v => v == null || v === '' ? '' : Math.round(v).toLocaleString();
const signed = v => v == null ? '' : (v >= 0 ? '+' : '') + Number(v).toFixed(1);
/* The ⓘ beside a metric. Focusable on purpose: it carries the definition of the
   number next to it, and a phone has no hover, so tapping it has to work. */
const tip = t => `<i class="info" data-tip="${esc(t)}" tabindex="0" role="note"
  aria-label="what this number means">i</i>`;

/* A competitive number carries its standing underneath. */
function ranked(value, rank, total, fmt = int0) {
  if (value == null) return '';
  const r = rank ? `<span class="rk">#${rank.toLocaleString()}${total ? ' / ' + total.toLocaleString() : ''}</span>` : '';
  return `${fmt(value)}${r}`;
}
function rankIn(list, key, value, desc = true) {
  if (value == null) return null;
  let n = 1;
  for (const x of list) { const v = x[key]; if (v == null) continue; if (desc ? v > value : v < value) n++; }
  return n;
}

/* ---------- award badges ---------- */
const MILE_SVG = {
  V:  '<path d="M8 .8 10 5l4.7.7-3.4 3.3.8 4.6L8 11.4 3.9 13.6l.8-4.6L1.3 5.7 6 5z"/><circle cx="8" cy="8" r="2.2" fill="var(--surface)"/>',
  IV: '<path d="M8 .8 10 5l4.7.7-3.4 3.3.8 4.6L8 11.4 3.9 13.6l.8-4.6L1.3 5.7 6 5z"/>',
  III:'<path d="M8 1.5 9.6 5l3.9.6-2.8 2.7.7 3.8L8 10.3l-3.4 1.8.7-3.8L2.5 5.6 6.4 5z"/>',
  II: '<circle cx="8" cy="8" r="6" fill="none" stroke-width="2"/><circle cx="8" cy="8" r="2.4"/>',
  I:  '<circle cx="8" cy="8" r="5" fill="none" stroke-width="2"/>'
};
const MILE_LABEL = Object.fromEntries((D.milestones || []).map(m => m));
function mileBadge(code) {
  if (!code) return '';
  return `<svg class="m m-${code}" viewBox="0 0 16 16" aria-hidden="true"><title>${MILE_LABEL[code] || ''} played</title>${MILE_SVG[code] || ''}</svg>`;
}

/* ---------- numeric range filters ---------- */
function filterBar(host, fields, onChange, init) {
  const el = document.createElement('div');
  el.className = 'filters';
  el.innerHTML = `<button class="ftoggle" type="button">filters</button><div class="fbody">` +
    fields.map(f => `<label class="frange"><span>${f.t}${f.h ? tip(f.h) : ''}</span>
      <input type="number" data-k="${f.k}" data-b="min" placeholder="min" step="${f.step || 1}" aria-label="${esc(f.t)} minimum">
      <input type="number" data-k="${f.k}" data-b="max" placeholder="max" step="${f.step || 1}" aria-label="${esc(f.t)} maximum"></label>`).join('') +
    `<button class="fclear" type="button">clear</button></div>`;
  host.appendChild(el);
  const body = el.querySelector('.fbody');
  // Ranges set last time, put back the way they were left.
  for (const f of (init || [])) {
    const i = body.querySelector(`input[data-k="${f.k}"][data-b="${f.b}"]`);
    if (i) i.value = f.v;
  }
  el.querySelector('.ftoggle').onclick = () => { el.classList.toggle('open'); };
  // Clicking anywhere else closes the popover, which otherwise sat open over
  // the table it was filtering. Changing season rebuilds every panel, so the
  // handler retires itself once its bar has been thrown away.
  const outside = e => {
    if (!el.isConnected) { document.removeEventListener('pointerdown', outside); return; }
    if (el.classList.contains('open') && !el.contains(e.target)) el.classList.remove('open');
  };
  document.addEventListener('pointerdown', outside);
  el.addEventListener('keydown', e => { if (e.key === 'Escape') el.classList.remove('open'); });
  el.querySelectorAll('input').forEach(i => i.addEventListener('input', onChange));
  el.querySelector('.fclear').onclick = () => { el.querySelectorAll('input').forEach(i => i.value = ''); onChange(); };
  return () => {
    const out = [];
    body.querySelectorAll('input').forEach(i => {
      if (i.value === '') return;
      out.push({ k: i.dataset.k, b: i.dataset.b, v: +i.value });
    });
    return out;
  };
}
const passesFilters = (x, fs) => fs.every(f =>
  x[f.k] != null && (f.b === 'min' ? x[f.k] >= f.v : x[f.k] <= f.v));

/* ---------- history helpers ---------- */
const inSeasonRound = r => SEASON === 'all' || (tourns[r[0]] && tourns[r[0]].season === +SEASON);

let JUDGE_INDEX = null;
function judgeIndex() {
  if (JUDGE_INDEX) return JUDGE_INDEX;
  JUDGE_INDEX = new Map();
  for (const [pid, rows] of Object.entries(D.history)) {
    for (const r of rows) {
      for (const j of (r[9] || [])) {
        let a = JUDGE_INDEX.get(j); if (!a) { a = []; JUDGE_INDEX.set(j, a); }
        a.push([+pid, r]);
      }
    }
  }
  return JUDGE_INDEX;
}

/* ---------- histogram ---------- */
function histogram(bins, labels, w = 460, h = 96) {
  // Drop empty tails so the axis spans only bins that exist, and leave room
  // above the tallest bar for its own count.
  let lo = 0, hi = bins.length - 1;
  while (lo < hi && !bins[lo]) lo++;
  while (hi > lo && !bins[hi]) hi--;
  const b = bins.slice(lo, hi + 1), lab = labels.slice(lo, hi + 1);
  const max = Math.max(...b, 1), n = b.length, bw = w / n, top = 14;
  return `<svg class="hist" viewBox="0 0 ${w} ${h + top + 16}" role="img" aria-label="speaker points awarded">` +
    b.map((v, i) => {
      const bh = v ? Math.max((v / max) * h, 2) : 0;
      const x = i * bw + 2, y = top + h - bh;
      return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${(bw - 4).toFixed(1)}"
        height="${bh.toFixed(1)}" rx="2" class="hb"><title>${lab[i]}: ${v}</title></rect>` +
        (v ? `<text x="${(x + (bw - 4) / 2).toFixed(1)}" y="${(y - 4).toFixed(1)}" class="hn" text-anchor="middle">${v}</text>` : '');
    }).join('') +
    lab.map((l, i) => `<text x="${(i * bw + bw / 2).toFixed(1)}" y="${top + h + 12}" class="hx" text-anchor="middle">${l}</text>`).join('') +
    `</svg>`;
}

/* Show a handful, keep the rest one click away. Long tables buried the
   interesting rows and made every page feel the same length. */
let EXPAND_N = 0;
function expandable(rows, n, render) {
  if (rows.length <= n) return render(rows);
  const id = 'exp' + (++EXPAND_N);
  setTimeout(() => {
    const b = document.getElementById(id);
    if (b) b.onclick = () => {
      b.closest('.expand').innerHTML = render(rows);
      wireOpens();
    };
  }, 0);
  return `<div class="expand">${render(rows.slice(0, n))}` +
    `<button class="more" id="${id}">show all ${rows.length}</button></div>`;
}

/* ---------- school page ---------- */
function openSchool(name) {
  const s = schools.find(x => x.school === name); if (!s) return;
  const roster = debaters.filter(d => (d.school_c || d.school) === name).sort((a, b) => b.elo - a.elo);
  const series = (D.school_series || {})[name] || [];
  const titled = roster.filter(d => d.title);
  const rk = k => rankIn(schools, k, s[k]);

  const body = show(esc(name),
    `${esc(s.region || 'region unknown')} · ${s.debaters} debaters · ${s.rounds.toLocaleString()} rounds`,
    statGrid([
      [`Top five${tip('Rating points: the mean current rating of the school’s best five debaters, all seasons. Depth of programme — one star cannot carry it.')}`,
        ranked(s.top5_elo, rk('top5_elo'), schools.length), 'mean of best five, all time'],
      [`Mean Elo${tip('Rating points: the mean current rating of every rated debater the school has ever had. A large programme with a long tail sits lower than a small strong one.')}`,
        ranked(s.avg_elo, rk('avg_elo'), schools.length), 'across rated debaters'],
      [`Best ever${tip('Rating points: the highest current rating on the roster, all seasons.')}`,
        ranked(s.best_elo, rk('best_elo'), schools.length), esc(s.best_name || '')],
      [`Win rate${mtip('win_pct', 'Pooled over every round every debater at the school has debated, all seasons.')}`,
        s.win_pct == null ? '—' : dec1(s.win_pct) + '%', 'all rounds, all time'],
      [`Titled${tip('How many of the school’s debaters hold a title. The badges are explained at the foot of the search page.')}`,
        ranked(s.titled, rk('titled'), schools.length), 'debaters holding a title'],
      [`Rounds${tip('Debates on record across the whole programme, all seasons. One round per debater per debate.')}`,
        int0(s.rounds), `${s.debaters} debaters`],
    ]) +
    (series.length > 1 ? `<h4>Programme over time</h4>
      <div class="two"><div class="chart-host">${seriesChart(series, 2, 'mean rating')}</div>
      <div class="chart-host">${seriesChart(series, 1, 'debaters competing')}</div></div>` : '') +
    (titled.length ? `<h4>Titled debaters</h4><div class="chips">` +
      titled.slice(0, 30).map(d => `<button class="chip" data-open="d:${d.person_id}">${badge(d.title)}${esc(short(d.name))} <span>${int0(d.peak_elo)}</span></button>`).join('') + '</div>' : '') +
    `<h4>Roster</h4>` + expandable(roster, 8, list => smallTable(list, [
      { t: 'Debater', f: d => nameCell(d) },
      { t: 'Elo', n: 1, f: d => int0(d.elo) },
      { t: 'Peak', n: 1, f: d => int0(d.peak_elo) },
      { t: 'Perf', n: 1, f: d => int0(d.perf) },
      { t: 'Rounds', n: 1, f: d => int0(d.rounds) },
      { t: 'Win %', n: 1, f: d => dec1(d.win_pct) },
      { t: 'Seasons', f: d => `${d.first_season}–${String(d.last_season).slice(2)}` },
    ], d => 'd:' + d.person_id)));
  wireOpens();
}
function seriesChart(series, col, label, w = 340, h = 130) {
  const pad = { l: 38, r: 10, t: 10, b: 20 };
  const vals = series.map(r => r[col]);
  const lo = Math.min(...vals), hi = Math.max(...vals), span = Math.max(hi - lo, 1);
  const X = i => pad.l + (i / Math.max(series.length - 1, 1)) * (w - pad.l - pad.r);
  const Y = v => pad.t + (1 - (v - lo + span * .12) / (span * 1.24)) * (h - pad.t - pad.b);
  const line = series.map((r, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(r[col]).toFixed(1)}`).join('');
  return `<svg class="chart" viewBox="0 0 ${w} ${h}" role="img" aria-label="${label}">
    <text x="${pad.l}" y="9" class="ax">${label}</text>
    <path d="${line}" class="line"/>
    ${series.map((r, i) => `<circle cx="${X(i).toFixed(1)}" cy="${Y(r[col]).toFixed(1)}" r="3" class="end"><title>${r[0]}: ${r[col]}</title></circle>`).join('')}
    ${series.map((r, i) => i % Math.ceil(series.length / 5) ? '' :
      `<text x="${X(i).toFixed(1)}" y="${h - 5}" class="ax" text-anchor="middle">${String(r[0]).slice(2)}</text>`).join('')}
    <text x="${pad.l - 6}" y="${Y(hi) + 3}" class="ax" text-anchor="end">${Math.round(hi)}</text>
    <text x="${pad.l - 6}" y="${Y(lo) + 3}" class="ax" text-anchor="end">${Math.round(lo)}</text></svg>`;
}
function smallTable(rows, cols, open) {
  if (!rows.length) return '<p class="muted">Nothing here.</p>';
  return `<div class="scroll"><table><thead><tr>${cols.map(c =>
    `<th class="${c.n ? 'num' : ''}">${c.t}</th>`).join('')}</tr></thead><tbody>` +
    rows.map((x, i) => `<tr style="--i:${Math.min(i, 20)}"${open ? ` data-open="${open(x)}"` : ''}>` +
      cols.map(c => `<td class="${c.n ? 'num' : ''}">${c.f(x)}</td>`).join('') + '</tr>').join('') +
    '</tbody></table></div>';
}

/* ---------- judge page ---------- */
function openJudge(jid) {
  jid = +jid;
  const j = judges.find(x => x.judge_id === jid); if (!j) return;
  const rows = (judgeIndex().get(jid) || []).filter(([, r]) => inSeasonRound(r));
  const seasoned = j.ballots >= 20;

  // Whose ballots did they hold? A debater appears once per ballot they were on.
  const forCount = new Map(), againstCount = new Map();
  const seenMatch = new Set();
  for (const [pid, r] of rows) {
    const m = (forCount.get(pid) || 0);
    (r[4] > .5 ? forCount : againstCount).set(pid, m + 1);
  }
  // One row per debater with both counts, so "5-4" reads as five ballots for
  // and four against rather than appearing in two disconnected lists.
  const merged = new Map();
  for (const [pid, c] of forCount) merged.set(pid, { f: c, a: 0 });
  for (const [pid, c] of againstCount) {
    const e = merged.get(pid) || { f: 0, a: 0 }; e.a = c; merged.set(pid, e);
  }
  const top = (key, n = 5) => [...merged.entries()]
    .map(([pid, v]) => ({ d: byId.get(pid), ...v }))
    .filter(x => x.d && x[key] > 0)
    .sort((a, b) => b[key] - a[key] || (b.f + b.a) - (a.f + a.a)).slice(0, n);
  const ballotTable = rows => smallTable(rows, [
    { t: 'Debater', f: x => nameCell(x.d) },
    { t: 'School', f: x => esc(x.d.school_c || x.d.school || '') },
    { t: 'Elo', n: 1, f: x => int0(x.d.elo) },
    { t: 'For–against', n: 1, f: x => `${x.f}–${x.a}` },
  ], x => 'd:' + x.d.person_id);

  const swings = [...rows].sort((a, b) => Math.abs(b[1][7]) - Math.abs(a[1][7])).slice(0, 5);
  const tset = new Map();
  for (const [, r] of rows) { const t = tourns[r[0]]; if (t) tset.set(t.tourn_id, t); }
  const hist = (D.judge_hist || {})[jid];
  const rk = k => rankIn(judges, k, j[k]);

  show(esc(j.name),
    `${int0(j.ballots)} ballots · ${j.tournaments} tournaments · ${j.first_season}–${j.last_season}`,
    statGrid([
      [`Ballots${tip(mnote('ballots', 'All seasons, across every tournament this judge has sat at.'))}`,
        ranked(j.ballots, rk('ballots'), judges.length), `${j.tournaments} tournaments`],
      [`Government${tip("Percent of this judge’s ballots that went to the government side, 0–100, all seasons. The field average is about 49. Far from it either way is a leaning, not an error.")}`,
        j.gov_rate == null ? '—' : dec1(j.gov_rate * 100) + '%', 'of their decisions'],
      [`Dissent${tip("Percent of this judge’s panel ballots that went against the majority, 0–100. A measure of independence, not of correctness — a judge alone in a room can never dissent.")}`,
        j.dissent == null ? '—' : dec1(j.dissent * 100) + '%', j.panel_ballots ? `${j.panel_ballots} panel ballots` : 'never on a panel'],
      [`Speaker points${tip("Standard deviations from the mean speaker score at the same tournament, so a generous scale and a harsh one are comparable. 0.0 is exactly average, +1.0 is a full deviation generous.")}`,
        j.generosity == null ? '—' : signed(j.generosity), 'z against the field'],
      [`Elim share${tip("Percent of this judge’s ballots cast in elimination rounds, 0–100, all seasons. A rough proxy for how much tab trusts them.")}`,
        dec1(j.elim_share * 100) + '%', 'of ballots in elims'],
    ]) +
    (hist ? `<h4>Speaker points awarded</h4><div class="chart-host">` +
      histogram(hist, ['<22', '22', '23', '24', '25', '26', '27', '28', '29', '30', '30+', '']) + '</div>' : '') +
    (seasoned && top('f').length ? `<h4>Most often voted for</h4>` + ballotTable(top('f')) : '') +
    (seasoned && top('a').length ? `<h4>Most often voted against</h4>` + ballotTable(top('a')) : '') +
    (swings.length ? `<h4>Biggest rating swings they decided</h4>` + smallTable(swings, [
      { t: 'Date', f: ([, r]) => esc(String((tourns[r[0]] || {}).date || '').slice(0, 10)) },
      { t: 'Tournament', f: ([, r]) => esc((tourns[r[0]] || {}).name || '') },
      { t: 'Round', f: ([, r]) => roundCell(r) },
      { t: 'Debater', f: ([p]) => { const d = byId.get(p); return d ? badge(d.title) + esc(short(d.name)) : ''; } },
      { t: '±', n: 1, f: ([, r]) => `<span class="${r[7] >= 0 ? 'up' : 'dn'}">${signed(r[7])}</span>` },
    ], ([p]) => 'd:' + p) : '') +
    `<h4>Strongest tournaments judged</h4>` +
    expandable([...tset.values()].sort((a, b) => (b.field_top || 0) - (a.field_top || 0)), 5, list =>
      smallTable(list, [
        { t: 'Date', f: t => esc(String(t.date || '').slice(0, 10)) },
        { t: 'Tournament', f: t => esc(t.name) },
        { t: 'Top field', n: 1, f: t => int0(t.field_top) },
        { t: 'Season', n: 1, f: t => t.season },
      ], t => 't:' + t.tourn_id)) +
    (seasoned ? '' : `<p class="muted small">Some breakdowns are hidden until a judge has 20 ballots — below that they are noise.</p>`) +
    `<p class="muted small">Paradigms are not shown: Tabroom keeps them behind a login.</p>`);
  wireOpens();
}

/* ---------- tournament page ---------- */
function openTourn(tid) {
  const t = tourns.find(x => x.tourn_id === +tid); if (!t) return;
  const idx = tourns.indexOf(t);
  const rounds = [];
  for (const [pid, rows] of Object.entries(D.history)) {
    for (const r of rows) if (r[0] === idx) rounds.push([+pid, r]);
  }
  const agg = new Map();
  for (const [pid, r] of rounds) {
    let e = agg.get(pid);
    if (!e) { e = { d: byId.get(pid), w: 0, n: 0, elim: 0, lastElimWon: null }; agg.set(pid, e); }
    e.w += r[4]; e.n++;
    if (r[2]) { e.elim = 1; e.lastElimWon = r[4] > 0.5; }
  }
  const perf = [...agg.values()].filter(x => x.d)
    .sort((a, b) => b.elim - a.elim || b.w - a.w);
  const swings = [...rounds].sort((a, b) => b[1][7] - a[1][7]);
  const elims = rounds.filter(([, r]) => r[2]);

  const body = show(esc(t.name),
    `${esc(String(t.date || '').slice(0, 10))} · ${esc(t.state || '')} · season ${t.season}`,
    statGrid([
      [`Top of field${tip("Rating points: the mean rating of the strongest sixteen entrants, as they stood on the day. How hard this was to win, and the fairer of the two field numbers — a big open field of novices drags the other one down.")}`,
        ranked(t.field_top, rankIn(tourns, 'field_top', t.field_top), tourns.length), 'strongest 16'],
      [`Field${tip("Rating points: the mean rating of everyone entered, as they stood on the day.")}`,
        int0(t.field_elo), 'mean rating entered'],
      [`Debaters${tip("Distinct debaters with at least one round here.")}`,
        int0(t.debaters), `${t.events} event${t.events === 1 ? '' : 's'}`],
      [`Debates${tip("Rooms debated, prelim and elim together. One debate, not one ballot.")}`,
        int0(t.matches), `${elims.length ? Math.round(elims.length / 2) : 0} elimination rounds`],
      [`Broke${tip("Debaters who debated at least one elimination round here.")}`,
        int0(perf.filter(p => p.elim).length), 'reached elims'],
    ]) +
    `<h4>Explore a team's rounds</h4><div class="slot tsearch"><input type="search" id="tq" placeholder="search a debater at this tournament…"><div class="ac" id="tac"></div></div><div id="tteam"></div>` +
    `<h4>Biggest rating gains</h4>` + swingTable(swings.slice(0, 5)) +
    `<h4>Biggest rating losses</h4>` + swingTable(swings.slice(-5).reverse()) +
    (elims.length ? `<h4>Elimination rounds${tip("Upsets — where the lower-rated team won — are marked.")}</h4>${bracket(elims)}` : '') +
    `<h4>All performances</h4>` + expandable(perf, 10, list => smallTable(list, [
      { t: 'Debater', f: p => nameCell(p.d) },
      { t: 'School', f: p => esc(p.d.school_c || p.d.school || '') },
      { t: 'Record', n: 1, f: p => `${dec1(p.w)}–${dec1(p.n - p.w)}` },
      { t: 'Result', f: p => p.elim ? `<span class="broke">${p.lastElimWon ? 'won the final round' : 'elims'}</span>` : 'prelims' },
      { t: 'Elo', n: 1, f: p => int0(p.d.elo) },
    ], p => 'd:' + p.d.person_id)));

  const entrants = [...new Set(rounds.map(([p]) => p))].map(p => byId.get(p)).filter(Boolean);
  const inp = document.getElementById('tq'), ac = document.getElementById('tac');
  if (inp) {
    let cur = [];
    inp.addEventListener('input', () => {
      const q = inp.value.trim();
      cur = q.length < 2 ? [] : entrants.map(d => ({ d, s: nameScore(q, d.name) }))
        .filter(x => x.s > 0).sort((a, b) => b.s - a.s).slice(0, 20).map(x => x.d);
      ac.innerHTML = cur.map((d, i) => `<div data-i="${i}">${badge(d.title)}${esc(short(d.name))}
        <span class="m">${esc(d.school_c || '')} · ${int0(d.elo)}</span></div>`).join('');
      ac.classList.toggle('on', !!cur.length);
      [...ac.children].forEach(c => c.onclick = () => { showTeamRounds(cur[+c.dataset.i], idx); ac.classList.remove('on'); inp.value = short(cur[+c.dataset.i].name); });
    });
    inp.addEventListener('keydown', e => { if (e.key === 'Enter' && cur[0]) { e.preventDefault(); showTeamRounds(cur[0], idx); ac.classList.remove('on'); } });
  }
  wireOpens();
}
function swingTable(rows) {
  return smallTable(rows, [
    { t: 'Debater', f: ([p]) => { const d = byId.get(p); return d ? nameCell(d) : ''; } },
    { t: 'Round', f: ([, r]) => roundCell(r) },
    { t: 'Side', f: ([, r]) => r[3] ? 'Opp' : 'Gov' },
    { t: 'Result', f: ([, r]) => r[4] > .5 ? '<span class="w">W</span>' : r[4] < .5 ? '<span class="l">L</span>' : '<span class="s">½</span>' },
    { t: 'Opponents', f: ([, r]) => r[5].map(o => byId.get(o)).filter(Boolean).map(o => esc(short(o.name))).join(' & ') },
    { t: '±', n: 1, f: ([, r]) => `<span class="${r[7] >= 0 ? 'up' : 'dn'}">${signed(r[7])}</span>` },
  ], ([p]) => 'd:' + p);
}
function showTeamRounds(d, tidx) {
  const rows = (D.history[d.person_id] || []).filter(r => r[0] === tidx);
  document.getElementById('tteam').innerHTML =
    `<div class="teamhead">${badge(d.title)}<b>${esc(short(d.name))}</b> <span class="muted">${esc(d.school_c || '')}</span></div>` +
    smallTable(rows, [
      { t: 'Round', f: r => roundCell(r) },
      { t: 'Side', f: r => r[3] ? 'Opp' : 'Gov' },
      { t: 'Opponents', f: r => r[5].map(o => byId.get(o)).filter(Boolean).map(o => badge(o.title) + esc(short(o.name))).join(' & ') },
      { t: 'Result', f: r => (r[4] > .5 ? '<span class="w">W</span>' : r[4] < .5 ? '<span class="l">L</span>' : '<span class="s">½</span>') + (r[8] > 1 ? `<span class="bal">${r[9]}j</span>` : '') },
      { t: 'Elo', n: 1, f: r => int0(r[6] + r[7]) },
      { t: '±', n: 1, f: r => `<span class="${r[7] >= 0 ? 'up' : 'dn'}">${signed(r[7])}</span>` },
    ]);
  wireOpens();
}
/* Elimination rounds, grouped by depth, with upsets called out. */
function bracket(elims) {
  const byRound = new Map();
  for (const [pid, r] of elims) {
    const k = r[1];
    let a = byRound.get(k); if (!a) { a = new Map(); byRound.set(k, a); }
    const key = [pid, ...r[6]].sort().join('-');
    if (!a.has(key)) a.set(key, { pid, r });
  }
  const order = [...byRound.keys()];
  return `<div class="bracket">` + order.map(k => {
    const pairs = [...byRound.get(k).values()];
    return `<div class="bcol"><h5>${esc(elimHeading(pairs[0] ? pairs[0].r[0] : -1, k))}</h5>` + pairs.map(({ pid, r }) => {
      const me = byId.get(pid), opps = r[5].map(o => byId.get(o)).filter(Boolean);
      if (!me || !opps.length) return '';
      const mine = me.elo, theirs = opps.reduce((a, b) => a + b.elo, 0) / opps.length;
      const won = r[4] > .5, upset = won && mine < theirs - 15;
      return `<div class="bmatch${upset ? ' upset' : ''}">
        <div class="bteam ${won ? 'won' : ''}" data-open="d:${pid}">${badge(me.title)}${esc(short(me.name))}<span>${int0(mine)}</span></div>
        <div class="bteam ${won ? '' : 'won'}" data-open="d:${opps[0].person_id}">${badge(opps[0].title)}${esc(short(opps[0].name))}<span>${int0(theirs)}</span></div>
        ${upset ? '<span class="ubadge">upset</span>' : ''}</div>`;
    }).join('') + `</div>`;
  }).join('') + `</div>`;
}

/* ---------- awards legend on the search page ---------- */
(function legend() {
  const el = document.getElementById('legend'); if (!el) return;
  const titles = D.titles.map(([c, l]) => `<span>${badge(c)}<b>${c}</b> ${esc(l)}</span>`).join('');
  const miles = (D.milestones || []).map(([c, l]) => `<span>${mileBadge(c)}${esc(l)}</span>`).join('');
  el.innerHTML = titles + miles;
})();
