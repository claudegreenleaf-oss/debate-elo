/* tabs, tables, head-to-head, network — part two */

/* ---------------- generic table ----------------
   Sort, direction, filter text and numeric ranges are remembered per table and
   survive a reload: coming back to the site and finding the sort you left is
   the difference between a tool and a demonstration. `opts.id` names the slot;
   it defaults to the host element's id.

   Column help used to be a `title` attribute, which appears after a second,
   cannot be read on a phone at all, and is invisible until you happen to rest
   the pointer on the right word. It is now the same ⓘ mark the rest of the
   page uses. */
const PAGE_STEP = 250;
function table(host, get, cols, opts = {}) {
  const el = typeof host === 'string' ? document.getElementById(host) : host;
  const key = 'tbl.' + (opts.id || (typeof host === 'string' ? host : el.id) || cols.map(c => c.k).join('.'));
  const saved = store.get(key, null) || {};
  let sortKey = saved.sort || opts.sort || cols[0].k;
  let desc = typeof saved.desc === 'boolean' ? saved.desc : opts.desc !== false;
  let q = typeof saved.q === 'string' ? saved.q : '';
  let cap = PAGE_STEP;
  // A stored sort that no longer names a column would leave the table in an
  // order nothing explains, so it falls back rather than being trusted.
  if (!cols.some(c => c.k === sortKey)) { sortKey = opts.sort || cols[0].k; desc = opts.desc !== false; }

  el.innerHTML = `<div class="controls"><input type="search" placeholder="${opts.ph || 'filter…'}"
      value="${esc(q)}" aria-label="${opts.ph || 'filter'}">
    ${opts.extra || ''}</div>
    <div class="scroll"><table><thead><tr>${cols.map(c =>
      `<th class="${c.n ? 'num' : ''}" data-k="${c.k}">${c.t}${c.h ? tip(c.h) : ''}</th>`).join('')}</tr></thead>
    <tbody></tbody></table></div><div class="count"></div>`;
  const inp = el.querySelector('input'), tb = el.querySelector('tbody'), cnt = el.querySelector('.count');
  let readFilters = () => [];
  if (opts.ranges) readFilters = filterBar(el.querySelector('.controls'), opts.ranges,
    () => { cap = PAGE_STEP; draw(); }, saved.f);

  function draw() {
    const all = get();
    let r = all;
    if (q) r = filterRows(r, q, opts.searchIn || ['name']);
    const fs = readFilters();
    if (fs.length) r = r.filter(x => passesFilters(x, fs));
    r = [...r].sort((a, b) => {
      const x = a[sortKey], y = b[sortKey];
      if (x == null) return 1; if (y == null) return -1;
      return (typeof x === 'number' ? x - y : String(x).localeCompare(String(y))) * (desc ? -1 : 1);
    });
    if (!r.length) {
      // Say which of the two things emptied it, and offer to undo that one.
      const why = q && fs.length ? 'the filter box and the range filters'
                : q ? `“${esc(q)}”` : fs.length ? 'the range filters' : 'this season';
      tb.innerHTML = `<tr class="empty"><td colspan="${cols.length}">
        <b>Nothing matches ${why}.</b>
        ${all.length.toLocaleString()} rows are here without it.
        ${q || fs.length ? '<button class="more" data-reset>clear the filters</button>' : ''}</td></tr>`;
    } else {
      tb.innerHTML = r.slice(0, cap).map((x, i) =>
        `<tr class="row" style="--i:${Math.min(i, 24)}" ${opts.open ? `data-open="${opts.open(x)}"` : ''}>` +
        cols.map(c => `<td class="${c.n ? 'num' : ''}">${c.f ? c.f(x) : esc(x[c.k] ?? '')}</td>`).join('') + '</tr>').join('');
    }
    wireOpens();
    el.querySelectorAll('th').forEach(th => {
      if (th.dataset.k === sortKey) th.setAttribute('aria-sort', desc ? 'descending' : 'ascending');
      else th.removeAttribute('aria-sort');
    });
    // The row cap used to be a dead end: "showing first 250" and no way to see
    // the 251st short of thinking up a cleverer filter.
    cnt.innerHTML = `${r.length.toLocaleString()} rows` + (r.length > cap
      ? ` — <span class="shown">showing the first ${cap.toLocaleString()}</span>`
        + `<button class="more" data-more>show ${Math.min(PAGE_STEP, r.length - cap).toLocaleString()} more</button>`
        + (r.length > cap + PAGE_STEP ? `<button class="more" data-all>show all ${r.length.toLocaleString()}</button>` : '')
      : '');
    const more = cnt.querySelector('[data-more]'), all2 = cnt.querySelector('[data-all]');
    if (more) more.onclick = () => { cap += PAGE_STEP; draw(); };
    if (all2) all2.onclick = () => { cap = r.length; draw(); };
    const reset = tb.querySelector('[data-reset]');
    if (reset) reset.onclick = () => {
      inp.value = ''; q = '';
      const fc = el.querySelector('.fclear'); if (fc) fc.click(); else draw();
    };
    // Filters hidden inside a popover are easy to leave on by accident, so the
    // button says how many are set.
    const ft = el.querySelector('.ftoggle');
    if (ft) ft.innerHTML = 'filters' + (fs.length ? `<span class="fon">${fs.length}</span>` : '');
    store.set(key, { sort: sortKey, desc, q, f: fs });
  }
  // Sorting the whole table and writing 250 rows of HTML costs more than the
  // filter does, so a fast typist gets one redraw per frame rather than one per
  // key. Only the last keystroke's state is ever drawn.
  let pending = 0;
  const redraw = () => {
    if (pending) return;
    pending = requestAnimationFrame(() => { pending = 0; draw(); });
  };
  inp.addEventListener('input', () => { q = inp.value.trim(); cap = PAGE_STEP; redraw(); });
  el.querySelectorAll('th').forEach(th => th.onclick = e => {
    if (e.target.closest('.info')) return;          // reading the note is not sorting
    const k = th.dataset.k;
    if (k === sortKey) desc = !desc; else { sortKey = k; desc = true; }
    cap = PAGE_STEP; draw();
  });
  el._draw = draw; draw();
}

/* ---------------- panels ---------------- */
/* Rounds and last season sit immediately after the rating, and again inside the
   rating cell itself. That is deliberate duplication: the columns are there to
   sort and filter on, the inline line is there because a reader looking at the
   top of an all-time table has to be told, without going hunting, that the
   number in front of them is 64 rounds of 2018 form. */
function buildDebaters() {
  const el = document.getElementById('p-debaters');
  table(el, debaterRows, [
    { k: 'rank', t: '#', n: 1, h: mnote('rank_band'), f: rankCell },
    { k: 'name', t: 'Debater', f: nameCell },
    { k: 'school_c', t: 'School', f: d => esc(d.school_c || d.school || '') },
    { k: 'region', t: 'Region', h: 'The NPDL region the school is listed in. Blank where Tabroom never said.' },
    { k: 'elo', t: 'Elo', n: 1, h: mnote('elo', SE_NOTE), f: d => withSE(d.elo, d) + recordLine(d) },
    { k: 'rounds', t: 'Rounds', n: 1, h: mnote('rounds'), f: d => int0(d.rounds) },
    { k: 'last_season', t: 'Last', n: 1, h: mnote('last_season'),
      f: d => d.last_season == null ? '' : `${d.last_season}–${String(d.last_season + 1).slice(2)}` },
    { k: 'elo_rel', t: 'Signal', n: 1, h: mnote('rel'), f: relCell },
    { k: 'peak_elo', t: 'Peak', n: 1, h: mnote('peak_elo'), f: d => int0(d.peak_elo) },
    { k: 'perf', t: 'Perf', n: 1, h: mnote('perf'), f: d => int0(d.perf) },
    { k: 'sos', t: 'Opp faced', n: 1, h: mnote('sos'), f: d => int0(d.sos) },
    { k: '_break', t: 'Best break', h: mnote('best_break'), f: d => esc(bestBreak(d)) },
    { k: '_prelimw', t: 'Prelims', n: 1, h: mnote('prelim_rec'), f: prelimRec },
    { k: '_elimw', t: 'Elims', n: 1, h: mnote('elim_rec'), f: elimRec },
    { k: 'form', t: 'Form', n: 1, h: mnote('form'), f: d => d.form == null ? '' : `<span class="${d.form >= 0 ? 'up' : 'dn'}">${signed(d.form)}</span>` },
    { k: 'percentile', t: 'Pct', n: 1, h: mnote('percentile'), f: d => dec1(d.percentile) },
    { k: 'win_pct', t: 'Win %', n: 1, h: mnote('win_pct'), f: d => dec1(d.win_pct) },
    { k: 'z_adj_mean', t: 'Speaks', n: 1, h: mnote('z_adj_mean'), f: d => dec1(d.z_adj_mean) },
  ], { id: 'p-debaters', sort: 'elo', ph: 'filter debaters…',
       searchIn: ['name', 'school_c', 'school', 'region'],
       open: d => 'd:' + d.person_id,
       ranges: [{ k: 'elo', t: 'Elo' }, { k: 'rounds', t: 'Rounds' },
                { k: 'last_season', t: 'Last season' },
                { k: 'win_pct', t: 'Win %' }, { k: 'peak_elo', t: 'Peak' },
                { k: 'z_adj_mean', t: 'Speaks', step: 0.1 }, { k: 'sos', t: 'Opp faced' },
                { k: '_elimw', t: 'Elim wins' }] });
  scopeBar(el, debaterRows());
}
function buildTeams() {
  table('p-teams', () => teams, [
    { k: 'team', t: 'Partnership' }, { k: 'school', t: 'School' },
    { k: 'pair_elo', t: 'Pair Elo', n: 1,
      h: 'Rating points. The partnership rated as its own competitor: it starts at 1500 and earns its rating from the pair\u2019s results, inheriting nothing from either member. Covers every round the two debated together.',
      f: t => ranked(t.pair_elo, rankIn(teams, 'pair_elo', t.pair_elo), null) },
    { k: 'pair_peak', t: 'Pair peak', n: 1,
      h: 'Rating points \u2014 the highest the pair rating ever reached while these two were partners.',
      f: t => int0(t.pair_peak) },
    { k: 'team_elo', t: 'Members', n: 1,
      h: 'Rating points: the mean of the two individual all-time ratings, for comparison with the pair rating beside it.',
      f: t => int0(t.team_elo) },
    { k: 'synergy', t: 'Together', n: 1,
      h: 'Rating points: the pair rating minus the mean of its members. Positive means the two are worth more together than apart. Small numbers are noise \u2014 a pair needs a good many rounds before this means anything.',
      f: t => t.synergy == null ? '' : `<span class="${t.synergy >= 0 ? 'up' : 'dn'}">${signed(t.synergy)}</span>` },
    { k: 'rounds', t: 'Rounds', n: 1, h: 'Debates these two have on record as a pair.', f: t => int0(t.rounds) },
    { k: 'win_pct', t: 'Win %', n: 1, h: mnote('win_pct'), f: t => dec1(t.win_pct) },
    { k: 'seasons', t: 'Seasons', h: 'Seasons in which the pair debated together.' },
  ], { sort: 'pair_elo', ph: 'filter partnerships…', searchIn: ['team', 'school'],
       open: t => 'd:' + t.person_a,
       ranges: [{ k: 'pair_elo', t: 'Pair Elo' }, { k: 'synergy', t: 'Together' },
                { k: 'rounds', t: 'Rounds' }, { k: 'win_pct', t: 'Win %' }] });
}
function buildSchools() {
  table('p-schools', () => schools, [
    { k: 'school', t: 'School' },
    { k: 'region', t: 'Region', h: 'The NPDL region this school is listed in. Blank where Tabroom never said.' },
    { k: 'avg_elo', t: 'Mean Elo', n: 1,
      h: 'Rating points: the mean current rating of every rated debater the school has ever had, all seasons. A big programme with a long tail sits lower than a small strong one.' },
    { k: 'top5_elo', t: 'Top 5', n: 1,
      h: 'Rating points: the mean rating of the school’s best five debaters all-time. Depth of programme — one star cannot carry it.' },
    { k: 'best_elo', t: 'Best ever', n: 1, h: 'Rating points: the single highest current rating on the roster, all-time.' },
    { k: 'best_name', t: 'Best debater', h: 'Who that rating belongs to.' },
    { k: 'titled', t: 'Titled', n: 1, h: 'How many of the school’s debaters hold a title. See the badges on the search page.', f: s => int0(s.titled) },
    { k: 'debaters', t: 'Debaters', n: 1, h: 'Distinct debaters on record for this school, all seasons.', f: s => int0(s.debaters) },
    { k: 'win_pct', t: 'Win %', n: 1, h: mnote('win_pct', 'Pooled over every round every debater at the school has debated.'), f: s => dec1(s.win_pct) },
    { k: 'rounds', t: 'Rounds', n: 1, h: 'Debates on record across the whole programme, all seasons.', f: s => int0(s.rounds) },
  ], { sort: 'top5_elo', ph: 'filter schools…', searchIn: ['school', 'region'], open: s => 's:' + s.school,
       ranges: [{ k: 'top5_elo', t: 'Top 5' }, { k: 'debaters', t: 'Debaters' }, { k: 'win_pct', t: 'Win %' }] });
}
function buildTourns() {
  table('p-tournaments', () => (SEASON === 'all' ? tourns : tourns.filter(t => t.season === +SEASON)), [
    { k: 'date', t: 'Date', h: 'First day of the tournament.', f: t => esc(String(t.date || '').slice(0, 10)) },
    { k: 'name', t: 'Tournament' },
    { k: 'season', t: 'Season', n: 1, h: 'Start year of the season. 2024 is the 2024–25 season.' },
    { k: 'state', t: 'State', h: 'Where it was held, as Tabroom lists it.' },
    { k: 'field_top', t: 'Top field', n: 1,
      h: 'Rating points: the mean rating of the strongest sixteen entrants, as they stood on the day. This is how hard the tournament was to win, and it is the fairer of the two field numbers — a big open field of novices drags the other one down.' },
    { k: 'field_elo', t: 'Field', n: 1,
      h: 'Rating points: the mean rating of everyone entered, as they stood on the day.' },
    { k: 'debaters', t: 'Debaters', n: 1, h: 'Distinct debaters with at least one round here.', f: t => int0(t.debaters) },
    { k: 'matches', t: 'Debates', n: 1, h: 'Rooms debated, prelim and elim together. One debate, not one ballot.', f: t => int0(t.matches) },
  ], { sort: 'field_top', ph: 'filter tournaments…', searchIn: ['name', 'state'], open: t => 't:' + t.tourn_id,
       ranges: [{ k: 'field_top', t: 'Top field' }, { k: 'debaters', t: 'Debaters' }, { k: 'matches', t: 'Debates' }] });
}
function buildJudges() {
  table('p-judges', () => judges, [
    { k: 'name', t: 'Judge' },
    { k: 'ballots', t: 'Ballots', n: 1, h: mnote('ballots', 'All seasons.'), f: j => int0(j.ballots) },
    { k: 'tournaments', t: 'Tourns', n: 1, h: 'Distinct tournaments judged, all seasons.', f: j => int0(j.tournaments) },
    { k: 'gov_rate', t: 'Gov %', n: 1,
      h: 'Percent of this judge’s ballots that went to the government side, 0–100, all seasons. The field average is about 49. Far from it either way is a leaning, not an error.',
      f: j => j.gov_rate == null ? '' : dec1(j.gov_rate * 100) },
    { k: 'dissent', t: 'Dissent %', n: 1,
      h: 'Percent of this judge’s panel ballots that went against the majority, 0–100. Independence, not correctness. Blank for a judge who has never sat on a panel.',
      f: j => j.dissent == null ? '' : dec1(j.dissent * 100) },
    { k: 'generosity', t: 'Speaks', n: 1,
      h: 'Standard deviations from the mean speaker score at the same tournament. 0.0 is exactly average, +1.0 is a full deviation generous.',
      f: j => j.generosity == null ? '' : signed(j.generosity) },
    { k: 'elim_share', t: 'Elim %', n: 1,
      h: 'Percent of this judge’s ballots cast in elimination rounds, 0–100, all seasons. A rough proxy for how much tab trusts them.',
      f: j => dec1(j.elim_share * 100) },
    { k: 'last_season', t: 'Last', n: 1, h: 'The season this judge last has a ballot in. 2024 means the 2024–25 season.' },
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
  const tools = document.getElementById('vs-tools');
  if (tools) tools.hidden = !(picked.gov.length || picked.opp.length);
  if (!picked.gov.length || !picked.opp.length) {
    // An empty panel used to vanish entirely, which read as a broken tab.
    v.className = 'verdict empty';
    v.innerHTML = `<p class="muted small">Put a debater on each side and this works out who wins,
      from their ratings alone. Two a side for a full round; one a side compares two people.</p>`;
    return;
  }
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
    `<p class="muted small">Chance of each side winning, from the ratings alone. A pair is rated at
      ${Math.round(P.partner_alpha * 100)}% of the stronger member plus ${Math.round((1 - P.partner_alpha) * 100)}% of
      the weaker, and the government side is worth ${Math.abs(P.side_adv).toFixed(0)} points
      ${P.side_adv >= 0 ? 'more' : 'less'} than the opposition. Nothing about the motion, the judge or
      the day is in this.</p>` +
    statGrid([
      [`Government${tip('Rating points: the government side rated as one competitor, from the two members’ current ratings.')}`,
        Math.round(g), picked.gov.map(d => d.elo).join(' / ')],
      [`Opposition${tip('Rating points: the opposition side rated as one competitor, from the two members’ current ratings.')}`,
        Math.round(o), picked.opp.map(d => d.elo).join(' / ')],
      [`Gap${tip('Rating points between the two sides, government minus opposition. A hundred points is about a 64% chance of winning.')}`,
        (g - o >= 0 ? '+' : '') + Math.round(g - o), ''],
      [`Met before${tip('Rounds these debaters have actually played against each other, won–lost from the government side’s point of view. Every pairing of one side against the other is counted.')}`,
        met.n ? `${met.w}–${met.n - met.w}` : '—', met.n ? 'government side' : 'never met'],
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
  mark: null, focusIdx: -1, focusEdges: null, baseInfo: '', rec: null,
  mode: store.get('netmode', 'elo'), slots: 24, half: 0, cats: [], lo: 0, hi: 1,
  scrub: -1, vis: null, play: 0,
};
// D.seasons ships newest first, which would run the scrubber backwards and make
// "already on the circuit" mean "turns up later". Bits are chronological.
const NET_SEASONS = [...D.seasons].sort((a, b) => a - b);

/* What colour means is a control, not a constant. The same cloud reads very
   differently by win rate, by the strength of the opposition someone has
   actually faced, or by region — and unlike rating, region says something the
   layout alone cannot. */
const NET_MODES = [['elo', 'rating', 'ramp'], ['win', 'win rate', 'ramp'],
  ['sos', 'opposition faced', 'ramp'], ['form', 'recent form', 'diverging'],
  ['era', 'last season', 'ramp'], ['region', 'region', 'categorical'],
  ['circuit', 'detected circuit', 'categorical']];
const NET_FIELD = { elo: 'elo', win: 'win_pct', sos: 'sos', form: 'form', era: 'last_season' };
const NET_FMT = { elo: v => Math.round(v), win: v => Math.round(v) + '%', sos: v => Math.round(v),
                  form: v => (v > 0 ? '+' : '') + Math.round(v), era: v => Math.round(v) };
const netMode = () => NET_MODES.find(m => m[0] === NET.mode) || NET_MODES[0];

/* Region is categorical, so it gets fixed hues rather than steps off the site's
   palette — colour has to follow the entity, and the shuffle button must not
   repaint what a colour means. Both sets are checked for colour-vision
   separation against their own surface; the legend names every one as well. */
const NET_CATS_LIGHT = ['#C26A00', '#0F7BBF', '#0F7D5E', '#7A4FBF', '#B03030', '#A8138A', '#5B6E00', '#2B4F8F'];
const NET_CATS_DARK  = ['#CE7F22', '#4098D6', '#1AA075', '#9573E0', '#D65A5A', '#CC3DB4', '#7A9418', '#6284DC'];

function netDark() {
  const r = document.documentElement;
  return r.getAttribute('data-theme') === 'dark'
    || (!r.getAttribute('data-theme') && matchMedia('(prefers-color-scheme: dark)').matches);
}
function hsl2rgb(h, s, l) {
  s /= 100; l /= 100;
  const c = (1 - Math.abs(2 * l - 1)) * s, x = c * (1 - Math.abs(((h / 60) % 2) - 1)), m = l - c / 2;
  let r, g, b;
  if (h < 60) [r, g, b] = [c, x, 0]; else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x]; else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c]; else [r, g, b] = [c, 0, x];
  return [(r + m) * 255, (g + m) * 255, (b + m) * 255];
}
const hex2rgb = h => [parseInt(h.slice(1, 3), 16), parseInt(h.slice(3, 5), 16), parseInt(h.slice(5, 7), 16)];
const rgbCss = c => `rgb(${c[0] | 0} ${c[1] | 0} ${c[2] | 0})`;
const mixRgb = (a, b, t) => [a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t, a[2] + (b[2] - a[2]) * t];

/* Communities found in the fixture graph itself, rather than the region a
   school declares. Cached against the built layout because it is the one colour
   mode that has to look at every edge. Colouring by this and by region in turn
   is the quickest way to see how much of the circuit structure is geography. */
let NET_COMM = null, NET_COMM_KEY = '';
function netCommunities() {
  if (NET_COMM_KEY === NET.built) return NET_COMM;
  if (typeof detectCommunities !== 'function') return null;
  NET_COMM_KEY = NET.built;
  NET_COMM = detectCommunities(NET.nodes.length, NET.edges);
  return NET_COMM;
}

// Which colour slot each debater falls in, and what the ends of the scale are.
function netBuckets() {
  const nodes = NET.nodes, n = nodes.length;
  NET.bucket = new Uint8Array(n);
  if (NET.mode === 'circuit') {
    const res = netCommunities();
    if (!res) { NET.mode = 'elo'; return netBuckets(); }
    const size = new Map();
    for (let i = 0; i < n; i++) size.set(res.comm[i], (size.get(res.comm[i]) || 0) + 1);
    const top = [...size.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8).map(e => e[0]);
    const slot = new Map(top.map((c, i) => [c, i]));
    for (let i = 0; i < n; i++) {
      const sl = slot.get(res.comm[i]);
      NET.bucket[i] = sl === undefined ? 8 : sl;
    }
    /* Region AND era, because region alone is actively misleading here: three
       of the all-time circuits are mostly CA1 (81%, 68%, 66%) and a legend
       reading "CA1" three times looks like the algorithm found one circuit
       three times. They are different generations of the same place, and that
       is the whole finding. Modularity on the same graph: detected circuits
       0.577, declared region 0.257, graduating cohort 0.321 — so a circuit is
       who was in school when you were, at least as much as where. */
    NET.cats = top.map(c => {
      const freq = new Map(), last = [];
      for (let i = 0; i < n; i++) {
        if (res.comm[i] !== c) continue;
        const r = nodes[i].d.region || '?';
        freq.set(r, (freq.get(r) || 0) + 1);
        if (nodes[i].d.last_season != null) last.push(nodes[i].d.last_season);
      }
      const [where] = [...freq.entries()].sort((a, b) => b[1] - a[1])[0] || ['?'];
      last.sort((a, b) => a - b);
      const lo = last[Math.floor(last.length * 0.25)], hi = last[Math.floor(last.length * 0.75)];
      const era = last.length ? (lo === hi ? `'${String(lo + 1).slice(2)}`
                : `'${String(lo + 1).slice(2)}\u2013'${String(hi + 1).slice(2)}`) : '';
      return `${where} ${era}`.trim();
    });
    NET.slots = 10;
    return;
  }
  if (NET.mode === 'region') {
    const freq = new Map();
    for (const x of nodes) { const r = x.d.region || ''; if (r) freq.set(r, (freq.get(r) || 0) + 1); }
    NET.cats = [...freq.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8).map(e => e[0]);
    const slot = new Map(NET.cats.map((r, i) => [r, i]));
    NET.slots = 10;                       // eight named, then elsewhere and unlisted
    for (let i = 0; i < n; i++) {
      const r = nodes[i].d.region || '';
      NET.bucket[i] = slot.has(r) ? slot.get(r) : (r ? 8 : 9);
    }
    return;
  }
  const f = NET_FIELD[NET.mode] || 'elo';
  const vals = nodes.map(x => x.d[f]).filter(v => v != null).sort((a, b) => a - b);
  // Clipped to the 5th–95th percentile so one outlier cannot flatten the ramp.
  let lo = vals[Math.floor(vals.length * 0.05)] ?? 0, hi = vals[Math.floor(vals.length * 0.95)] ?? 1;
  if (NET.mode === 'form') { const m = Math.max(Math.abs(lo), Math.abs(hi)) || 1; lo = -m; hi = m; }
  if (!(hi > lo)) hi = lo + 1;
  NET.lo = lo; NET.hi = hi; NET.slots = NET_RAMP;
  for (let i = 0; i < n; i++) {
    const v = nodes[i].d[f];
    const t = v == null ? 0.5 : Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
    NET.bucket[i] = Math.round(t * (NET_RAMP - 1));
  }
}

/* Highlighting one debater: they turn the accent colour, everyone they have
   actually met keeps their rating colour, and the rest of the field drops to
   grey so the shape of one person's circuit stands out of the cloud. The bright
   lines are exactly the edges that produced the opponent set, so what is drawn
   and what is highlighted can never disagree. */
function netFocus(pid) {
  NET.focus = pid; NET.mark = null; NET.focusEdges = null; NET.focusIdx = -1; NET.rec = null;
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
  const mark = new Uint8Array(NET.nodes.length), es = [], rec = new Map();
  for (let e = 0; e < NET.edges.length; e++) {
    const a = NET.edges[e][0], b = NET.edges[e][1];
    const o = a === i ? b : b === i ? a : -1;
    if (o < 0) continue;
    mark[o] = 1; es.push(e);
    rec.set(o, netRecord(pid, NET.nodes[o].id));
  }
  mark[i] = 2;
  NET.mark = mark; NET.focusIdx = i; NET.focusEdges = es; NET.rec = rec;
  let w = 0, l = 0;
  for (const r of rec.values()) if (r) { w += r.w; l += r.l; }
  if (info) info.textContent = `${short(NET.nodes[i].d.name)} — ${es.length.toLocaleString()} opponents shown, `
    + `${w}–${l} against them, ${NET.nodes.length.toLocaleString()} debaters in view`;
  netLegend(); drawNet();
}

// Record from `a`'s point of view. h2h keys on the lower person id, so which
// end of the stored win count belongs to whom depends on the ids.
function netRecord(a, b) {
  const e = h2h.get(Math.min(a, b) + '|' + Math.max(a, b));
  if (!e) return null;
  const w = a < b ? e[1] : e[0] - e[1];
  return { n: e[0], w, l: e[0] - w };
}

function buildNetwork() {
  const el = document.getElementById('p-network');
  el.innerHTML = `<div class="controls">
      <div class="slot" style="flex:1 1 220px"><input type="search" id="net-q"
        placeholder="find a debater to highlight…"><div class="ac" id="net-ac"></div></div>
      <select id="net-min"><option value="30">30+ rounds</option><option value="15">15+ rounds</option>
        <option value="8" selected>8+ rounds</option><option value="4">4+ rounds</option>
        <option value="1">everyone</option></select>
      <select id="net-colour" aria-label="colour by">${NET_MODES.map(m =>
        `<option value="${m[0]}"${m[0] === NET.mode ? ' selected' : ''}>colour: ${m[1]}</option>`).join('')}</select>
      <button class="icon" id="net-spin" aria-pressed="false">&#9673; spin</button>
      <button class="icon" id="net-fit">fit</button>
    </div>
    <div class="controls scrub" id="net-scrub-bar">
      <button class="icon" id="net-play" aria-label="play seasons">&#9654;</button>
      <input type="range" id="net-scrub" min="0" max="${NET_SEASONS.length}" value="0" step="1"
        aria-label="season">
      <span class="scrub-lab" id="net-scrub-lab">all time</span>
    </div>
    <div id="net-wrap"><canvas id="net"></canvas>
      <div class="net-legend" id="net-legend"></div>
      <div class="tip" id="net-tip" hidden></div>
      <div class="net-hint">drag to orbit · shift-drag to pan · scroll to zoom · click a debater to open them</div>
    </div><div class="count" id="net-info"></div>`;
  const q = document.getElementById('net-q');
  autocomplete(q, document.getElementById('net-ac'), d => { q.value = short(d.name); netFocus(d.person_id); });
  q.addEventListener('input', () => { if (!q.value.trim()) netFocus(null); });
  q.addEventListener('keydown', e => { if (e.key === 'Escape') { q.value = ''; netFocus(null); } });
  document.getElementById('net-min').onchange = () => { NET.built = ''; layoutNet(); };
  const sc = document.getElementById('net-scrub');
  sc.oninput = () => netScrub(+sc.value - 1);
  document.getElementById('net-play').onclick = playNet;
  document.getElementById('net-colour').onchange = e => {
    NET.mode = e.target.value; store.set('netmode', NET.mode);
    netBuckets(); netLegend(); drawNet();
  };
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
    z: (Math.random() - 0.5) * spread, vx: 0, vy: 0, vz: 0, deg: 1, inv: 1, sb: 0,   // deg = total meetings
  }));
  // Each meeting is counted, not just each pair: two debaters who have hit each
  // other five times pull five times as hard, so repeat opponents end up close.
  // Every round is recorded from both debaters' histories, hence the halving.
  // Which seasons a pair met in, and a debater debated in, as bit sets. That is
  // what lets the scrubber replay the circuit's growth without ever relaying it
  // out: positions stay put and only presence changes, so consecutive frames
  // are actually comparable.
  const sBit = new Map(NET_SEASONS.map((y, i) => [y, 1 << i]));
  const met = new Map();
  for (const d of pool) {
    for (const row of (D.history[d.person_id] || [])) {
      const t = tourns[row[0]];
      if (SEASON !== 'all' && !(t && t.season === +SEASON)) continue;
      const a = idx.get(d.person_id);
      const bit = t ? (sBit.get(t.season) || 0) : 0;
      nodes[a].sb |= bit;
      for (const o of row[5]) {
        const b = idx.get(o);
        if (b === undefined || a === b) continue;
        const k = a < b ? a * 1e6 + b : b * 1e6 + a;
        const e = met.get(k);
        if (e) { e[0]++; e[1] |= bit; } else met.set(k, [1, bit]);
      }
    }
  }
  const edges = [];
  for (const [k, e] of met)
    edges.push([Math.floor(k / 1e6), k % 1e6, Math.max(1, Math.round(e[0] / 2)), e[1]]);
  for (const [a, b, w] of edges) { nodes[a].deg += w; nodes[b].deg += w; }
  for (const n of nodes) n.inv = 1 / Math.sqrt(n.deg);
  NET.nodes = nodes; NET.edges = edges;
  netBuckets();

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
      const bar = document.getElementById('net-scrub-bar');
      if (bar) bar.hidden = SEASON !== 'all';     // a season view has one frame
      NET.scrub = -1; NET.vis = null;
      netBuckets(); netLegend(); fitNet(); netFocus(NET.focus); spinNet();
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
/* Depth used to shift colour by a sixth of the way to the background, which
   made a sphere visibly change colour as you orbited past it — colour was
   reporting camera angle, not data. It is now a slight wash across sixteen
   steps, so depth still reads while the colour stays the debater's. */
const NET_RAMP = 24, NET_FOG = 16, NET_FOG_STRENGTH = 0.3;
let NET_TABLE = null, NET_TABLE_KEY = '';
function netBaseRgb(slot, h, alt, dark) {
  if (NET.mode === 'region') {
    const cats = dark ? NET_CATS_DARK : NET_CATS_LIGHT;
    if (slot < cats.length) return hex2rgb(cats[slot]);
    return dark ? (slot === 8 ? [110, 110, 108] : [72, 72, 70])
                : (slot === 8 ? [150, 150, 147] : [199, 199, 195]);
  }
  const t = slot / (NET_RAMP - 1);
  if (netMode()[2] === 'diverging') {
    // Two hues with a neutral middle: form is a signed trend, not a magnitude.
    const d = t * 2 - 1, mag = Math.abs(d);
    return hsl2rgb(d < 0 ? alt : h, mag * 64, dark ? 40 + mag * 28 : 74 - mag * 34);
  }
  return hsl2rgb(h, 12 + t * 58, dark ? 30 + t * 45 : 78 - t * 46);
}
function netPalette() {
  const css = getComputedStyle(document.documentElement);
  const h = +(css.getPropertyValue('--h').trim() || 152);
  const alt = +(css.getPropertyValue('--alt').trim() || 320);
  const dark = netDark();
  const key = h + '|' + alt + '|' + dark + '|' + NET.mode + '|' + NET.slots;
  NET.half = NET_FOG * NET.slots;
  if (NET_TABLE_KEY === key) return NET_TABLE;
  NET_TABLE_KEY = key;
  const back = dark ? [26, 26, 25] : [252, 252, 251];
  // First half in colour, second half the same steps drained to grey and pushed
  // toward the background: that is the field when someone is highlighted.
  const table = new Array(2 * NET.half);
  for (let k = 0; k < NET.slots; k++) {
    const base = netBaseRgb(k, h, alt, dark);
    const y = 0.299 * base[0] + 0.587 * base[1] + 0.114 * base[2];
    for (let f = 0; f < NET_FOG; f++) {
      const fog = f / (NET_FOG - 1);
      table[f * NET.slots + k] = rgbCss(mixRgb(base, back, fog * NET_FOG_STRENGTH));
      table[NET.half + f * NET.slots + k] = rgbCss(mixRgb([y, y, y], back, 0.5 + fog * 0.35));
    }
  }
  return (NET_TABLE = table);
}
// The colour of a slot at full strength, for legend swatches.
function netSlotCss(slot) { netPalette(); return NET_TABLE[slot]; }

function netLegend() {
  const el = document.getElementById('net-legend');
  if (!el || !NET.nodes.length) return;
  const [, label, kind] = netMode();
  let html;
  if (kind === 'categorical') {
    html = NET.cats.map((r, i) => `<span class="key"><i style="background:${netSlotCss(i)}"></i>${esc(r)}</span>`).join('')
      + `<span class="key"><i style="background:${netSlotCss(8)}"></i>`
      + (NET.mode === 'circuit' ? 'smaller circuits' : 'elsewhere') + '</span>'
      + (NET.mode === 'circuit'
         ? '<span style="margin-left:auto">circuits are found in whatever is on screen'
           + ', so they are not the same numbering as the Circuits tab</span>' : '')
      + (NET.mode === 'circuit' ? ''
         : `<span class="key"><i style="background:${netSlotCss(9)}"></i>unlisted</span>`);
  } else {
    const stops = [0, 0.25, 0.5, 0.75, 1]
      .map(t => netSlotCss(Math.round(t * (NET_RAMP - 1)))).join(',');
    const fmt = NET_FMT[NET.mode] || (v => v);
    html = `<span>${label}</span><span>${fmt(NET.lo)}</span>`
      + `<span class="ramp" style="background:linear-gradient(90deg,${stops})"></span>`
      + `<span>${fmt(NET.hi)}</span>`;
  }
  if (NET.focusEdges && NET.focusEdges.length) {
    const css = getComputedStyle(document.documentElement);
    html += `<span style="margin-left:auto">lines:</span>`
      + `<span class="key"><i style="background:${css.getPropertyValue('--good').trim()}"></i>won</span>`
      + `<span class="key"><i style="background:${css.getPropertyValue('--muted').trim()}"></i>split</span>`
      + `<span class="key"><i style="background:${css.getPropertyValue('--bad').trim()}"></i>lost</span>`;
  }
  el.innerHTML = html;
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
    const sbit = NET.scrub >= 0 ? 1 << NET.scrub : 0;
    for (let i = 0; i < edges.length; i += skip) {
      if (sbit && !(edges[i][3] & sbit)) continue;
      const a = edges[i][0], b = edges[i][1];
      ctx.moveTo(px[a], py[a]); ctx.lineTo(px[b], py[b]);
    }
    ctx.stroke();
    ctx.globalAlpha = 1;
  }
  // Drawn between the two node passes below: on top of the grey field, under
  // the people it connects. Painted with the edges it would vanish beneath six
  // thousand grey spheres.
  // Each bright line is coloured by how the highlighted debater fared against
  // that opponent, and weighted by how often they met. Grouped because neither
  // stroke colour nor width can vary inside a single path.
  const focusEdges = () => {
    if (!NET.focusEdges || !NET.focusEdges.length) return;
    ctx.globalAlpha = 0.85;
    const fi = NET.focusIdx;
    for (const [res, colour] of [[0, css.getPropertyValue('--muted').trim()],
                                 [-1, css.getPropertyValue('--bad').trim()],
                                 [1, css.getPropertyValue('--good').trim()]]) {
      ctx.strokeStyle = colour;
      for (const [repeat, width] of [[false, 1.3], [true, 2.8]]) {
        ctx.lineWidth = width;
        ctx.beginPath();
        let any = false;
        for (const e of NET.focusEdges) {
          if ((edges[e][2] > 1) !== repeat) continue;
          const a = edges[e][0], b = edges[e][1], o = a === fi ? b : a;
          const r = NET.rec && NET.rec.get(o);
          const sign = !r ? 0 : r.w > r.l ? 1 : r.w < r.l ? -1 : 0;
          if (sign !== res) continue;
          ctx.moveTo(px[a], py[a]); ctx.lineTo(px[b], py[b]); any = true;
        }
        if (any) ctx.stroke();
      }
    }
    ctx.globalAlpha = 1;
  };

  ctx.strokeStyle = surface; ctx.lineWidth = 0.8;
  const vis = NET.vis;
  const spheres = only => {
    let cur = -1;
    for (let k = 0; k < N; k++) {
      const i = order[k];
      if (only !== null && (mark[i] > 0) !== only) continue;
      if (vis && !vis[i]) continue;              // has not appeared on the circuit yet
      const r = pr[i], x = px[i], y = py[i];
      if (r < 0.3 || x < -r || x > W + r || y < -r || y > H + r) continue;
      const grey = (mark && !mark[i]) || (vis && vis[i] === 1);
      const ci = (grey ? NET.half : 0) + pf[i] * NET.slots + NET.bucket[i];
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

/* Scrubbing does not re-run the layout. Every debater keeps the position their
   whole career earned them, and the slider only changes who is present: in
   colour if they debated that season, grey if they have already appeared but
   are away, absent before their first round. Relaying out per season would put
   the same person somewhere different in every frame, which reads as noise
   rather than growth. */
function netScrub(sIdx) {
  NET.scrub = sIdx;
  const lab = document.getElementById('net-scrub-lab');
  const y = NET_SEASONS[sIdx];
  if (lab) lab.textContent = sIdx < 0 ? 'all time' : `${y}\u2013${String(y + 1).slice(2)}`;
  if (sIdx < 0) { NET.vis = null; drawNet(); netScrubInfo(); return; }
  const bit = 1 << sIdx, past = bit - 1;
  const vis = new Uint8Array(NET.nodes.length);
  for (let i = 0; i < NET.nodes.length; i++) {
    const sb = NET.nodes[i].sb;
    vis[i] = (sb & bit) ? 2 : (sb & past) ? 1 : 0;
  }
  NET.vis = vis;
  drawNet(); netScrubInfo();
}
function netScrubInfo() {
  const info = document.getElementById('net-info');
  if (!info || NET.focusIdx >= 0) return;
  if (NET.scrub < 0) { info.textContent = NET.baseInfo; return; }
  let on = 0, seen = 0;
  for (const v of NET.vis) { if (v === 2) on++; if (v) seen++; }
  const y = NET_SEASONS[NET.scrub], bit = 1 << NET.scrub;
  let e = 0;
  for (const g of NET.edges) if (g[3] & bit) e++;
  info.textContent = `${y}\u2013${String(y + 1).slice(2)}: ${on.toLocaleString()} debating, `
    + `${e.toLocaleString()} pairings that season, ${seen.toLocaleString()} on the circuit by then`;
}
function playNet() {
  const btn = document.getElementById('net-play'), sc = document.getElementById('net-scrub');
  if (NET.play) {
    clearInterval(NET.play); NET.play = 0;
    if (btn) btn.innerHTML = '&#9654;';
    return;
  }
  if (btn) btn.innerHTML = '&#9646;&#9646;';
  if (NET.scrub < 0) { sc.value = 1; netScrub(0); }
  NET.play = setInterval(() => {
    const next = NET.scrub + 1;
    if (next >= NET_SEASONS.length) { sc.value = 1; netScrub(0); }
    else { sc.value = next + 1; netScrub(next); }
  }, 1100);
}

// Front-most sphere under the pointer: the draw order already runs far to near,
// so walking it backwards finds whatever is actually on top.
function netHit(mx, my) {
  if (!NET.order) return -1;
  for (let k = NET.order.length - 1; k >= 0; k--) {
    const i = NET.order[k], r = Math.max(NET.pr[i], 4) + 3;
    if (Math.abs(NET.px[i] - mx) < r && Math.hypot(NET.px[i] - mx, NET.py[i] - my) < r) return i;
  }
  return -1;
}
function netTip(cv, mx, my) {
  const tip = document.getElementById('net-tip');
  if (!tip) return;
  if (mx < 0 || my < 0 || mx > cv.clientWidth || my > cv.clientHeight) { tip.hidden = true; return; }
  const i = netHit(mx, my);
  if (i < 0) { tip.hidden = true; return; }
  const d = NET.nodes[i].d, rec = NET.rec && NET.rec.get(i);
  const [, label] = netMode();
  const f = NET_FIELD[NET.mode];
  const val = NET.mode === 'region' ? (d.region || 'unlisted')
            : NET.mode === 'circuit' ? (NET.cats[NET.bucket[i]] || 'a smaller circuit')
            : (NET_FMT[NET.mode] || (v => v))(d[f]);
  tip.innerHTML = `<b>${esc(short(d.name))}</b><br>${esc(d.school_c || d.school || 'no school')}`
    + `<br>${label}: ${esc(String(val))}`
    + `<br>${d.elo} · ${d.rounds} rounds · ${d.win_pct}%`
    + (rec ? `<br>vs ${esc(short(NET.nodes[NET.focusIdx].d.name))}: ${rec.w}–${rec.l}` : '');
  tip.hidden = false;
  // Flip to the other side of the pointer near an edge so it never clips out.
  const w = tip.offsetWidth, h = tip.offsetHeight;
  tip.style.left = (mx + 14 + w > cv.clientWidth ? mx - 14 - w : mx + 14) + 'px';
  tip.style.top = (my + 14 + h > cv.clientHeight ? my - 14 - h : my + 14) + 'px';
}

/* Changing season empties the panel, so the canvas is a NEW element every time
   and the guard has to live on it. A module-level flag left every rebuilt
   canvas with no pointerdown listener at all — orbit was dead for the rest of
   the session, and only looked alive because the idle spin was still turning.

   Everything hangs off the canvas rather than the window, with the pointer
   captured on press: a drag then keeps working past the edge of the canvas
   without leaking a listener per rebuild. */
function wireNetPointer(cv) {
  if (cv.dataset.wired) return;
  cv.dataset.wired = '1';
  let drag = null, hover = 0;
  const tipEl = () => document.getElementById('net-tip');
  const hideTip = () => { const t = tipEl(); if (t) t.hidden = true; };

  cv.addEventListener('pointerdown', e => {
    if (e.button > 1) return;
    cv.setPointerCapture(e.pointerId);
    drag = { x: e.clientX, y: e.clientY, lx: e.clientX, ly: e.clientY,
             yaw: NET.yaw, pitch: NET.pitch, ox: NET.ox, oy: NET.oy,
             pan: e.shiftKey || e.button === 1, moved: 0 };
    NET.spin = false;
    const btn = document.getElementById('net-spin');
    if (btn) btn.setAttribute('aria-pressed', 'false');
    cancelAnimationFrame(NET.raf); NET.raf = 0;
    hideTip();
  });

  cv.addEventListener('pointermove', e => {
    if (!drag) {                                  // hover readout, one per frame
      if (hover) return;
      const cx = e.clientX, cy = e.clientY;
      hover = requestAnimationFrame(() => {
        hover = 0;
        const bb = cv.getBoundingClientRect();
        netTip(cv, cx - bb.left, cy - bb.top);
      });
      return;
    }
    // Measured from the press, not from movementX, which is unreliable while
    // the pointer is captured.
    drag.moved += Math.abs(e.clientX - drag.lx) + Math.abs(e.clientY - drag.ly);
    drag.lx = e.clientX; drag.ly = e.clientY;
    NET.moving = true;
    if (drag.pan) {
      NET.ox = drag.ox + (e.clientX - drag.x); NET.oy = drag.oy + (e.clientY - drag.y);
    } else {
      NET.yaw = drag.yaw + (e.clientX - drag.x) * 0.006;
      NET.pitch = Math.max(-1.45, Math.min(1.45, drag.pitch + (e.clientY - drag.y) * 0.006));
    }
    drawNet();
  });

  const end = e => {
    if (!drag) return;
    if (drag.moved < 4) {                         // a press that never moved is a click
      const bb = cv.getBoundingClientRect();
      const hit = netHit(e.clientX - bb.left, e.clientY - bb.top);
      if (hit >= 0) openDebater(NET.nodes[hit].id);
    }
    drag = null; settleNet();
  };
  cv.addEventListener('pointerup', end);
  cv.addEventListener('pointercancel', () => { drag = null; settleNet(); });
  cv.addEventListener('pointerleave', () => { if (!drag) hideTip(); });
  cv.addEventListener('contextmenu', e => e.preventDefault());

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
    const q = inp.value.trim();
    cur = searchAll(q); idx = -1;
    // An empty box and a box that found nothing look identical if neither says
    // anything, so both now do.
    if (!cur.length) {
      res.innerHTML = q.length >= 2
        ? `<p class="muted small">Nothing called “${esc(q)}”. Spelling is forgiven — Smyth finds Smith —
           so a blank here usually means the name is not in Tabroom's published results.</p>`
        : q.length ? '<p class="muted small">Two letters is the shortest search.</p>'
        : `<p class="muted small">${(D.counts.debaters || 0).toLocaleString()} debaters,
           ${(schools.length || 0).toLocaleString()} schools, ${(tourns.length || 0).toLocaleString()} tournaments
           and ${(judges.length || 0).toLocaleString()} judges. Type a name, or press
           <kbd>?</kbd> for the keyboard.</p>`;
      return;
    }
    res.innerHTML = cur.map((r, i) =>
      `<button class="res" data-i="${i}" style="--i:${Math.min(i, 18)}">${resultRow(r)}</button>`).join('');
  };
  run();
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
  ['judges', 'Judges'], ['network', 'Network'], ['circuits', 'Circuits'],
  ['rivalries', 'Rivalries'], ['eras', 'Eras'], ['methodology', 'Methodology'],
  ['feedback', 'Feedback']];
// Tabs that walk the whole round history before they can draw anything. They
// used to freeze on the click with the old tab still on screen, which reads as
// a broken button; now the panel is on screen saying so before the work starts.
const HEAVY = new Set(['network', 'circuits', 'rivalries', 'eras', 'debaters']);
const nav = document.getElementById('tabs');
nav.innerHTML = TABS.map(([k, t], i) => `<button data-k="${k}" role="tab" aria-selected="${i === 0}">${t}</button>`).join('');
const built = new Set();
function showTab(k) {
  nav.querySelectorAll('button').forEach(b => b.setAttribute('aria-selected', b.dataset.k === k));
  document.querySelectorAll('.panel').forEach(p => p.classList.toggle('on', p.id === 'p-' + k));
  if (built.has(k)) { if (k === 'network') layoutNet(); return; }
  built.add(k);
  const build = { debaters: buildDebaters, teams: buildTeams, schools: buildSchools,
     tournaments: buildTourns, judges: buildJudges, network: buildNetwork,
     circuits: buildCircuits, rivalries: buildRivalries, eras: buildEras,
     methodology: buildMethodology, feedback: buildFeedback }[k] || (() => {});
  const run = () => { build(); if (k === 'network') layoutNet(); };
  if (!HEAVY.has(k)) { run(); return; }
  const panel = document.getElementById('p-' + k);
  panel.innerHTML = '<div class="working">working out the numbers</div>';
  // Two frames, so the message is painted before the main thread is taken.
  // A backgrounded tab stops firing frames altogether, which would leave the
  // panel saying "working" forever, so a timer races the frames and whichever
  // arrives first does the build.
  let ran = false;
  const once = () => { if (ran) return; ran = true; run(); };
  requestAnimationFrame(() => requestAnimationFrame(once));
  setTimeout(once, 60);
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
