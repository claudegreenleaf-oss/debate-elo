/* p-rivalries — who played whom, who farms whom, and who beats the odds.

   All four boards fall out of one chunked pass over every round in the current
   season (196,000 history rows, each meeting seen from both ends). The pass
   costs about a second, so it is cached on SEASON and the tab is repainted from
   the cache whenever a control moves.
*/
const RIV = {
  key: null, d: null, run: null,
  view: 'met', min: 4, mode: 'win', n: 25, order: 'rounds', flow: 'total', gk: 'rate',
  pin: null,
};
const RIV_GIANT = 150;      // ~30% expected score — beating that is a real upset
const RIV_SCHOOL_MIN = 20;  // rounds before a school pair is worth ranking
const RIV_PAIR = 1e7;       // ids top out near 1.9e6, so a|b packs into one double
const RIV_SMUL = 1024;      // 716 schools, so a school pair packs the same way
const RIV_PRIOR = 2;        // two phantom split rounds, so a 1–0 cell is not "dominance"
const RIV_CLIP = 0.25;      // win rate at full colour: 25 points either side of even
const RIV_DETAIL = 3;       // lowest meetings gate the board offers

const rivGate = () => SEASON === 'all' ? 40 : 25;          // rounds, giant-killer board
const rivK = v => (v >= 0 ? '+' : '-') + (Math.abs(v) >= 950
  ? (Math.abs(v) / 1000).toFixed(1) + 'k' : Math.round(Math.abs(v)));
const rivD = pid => { const d = byId.get(+pid); return d ? (debaterView(d) || d) : null; };
const rivSpan = (a, b) => a === b ? String(a) : a + '–' + String(b).slice(2);
// Prelim labels arrive as bare numbers; elim labels already name themselves.
const rivRound = r => esc(/^\d+$/.test(r[1]) ? 'round ' + r[1] : r[1]) + (r[2] ? ' · elim' : '');

/* ---------------- the pass ---------------- */
function rivSchoolId(st, d) {
  const s = d.school_c || d.school || '';
  if (!s) return -1;
  let i = st.sid.get(s);
  if (i === undefined) { i = st.name.length; st.sid.set(s, i); st.name.push(s); st.rounds.push(0); }
  return i;
}
function rivScan(st, p) {
  const a = +p, da = byId.get(a);
  if (!da) return;
  const ia = rivSchoolId(st, da);
  let k = null;
  for (const r of D.history[p]) {
    if (!inSeasonRound(r)) continue;
    if (!k) { k = st.kill.get(a); if (!k) st.kill.set(a, k = [0, 0, 0]); }
    k[0]++;
    // An upset is how far above you the room stood that day, not the size of the
    // rating delta: deltas are dominated by early-career uncertainty.
    if (r[10] - r[6] >= RIV_GIANT) {
      k[1]++;
      if (r[4] > 0.5) {
        k[2]++;
        // Both winners carry the same round, so key on the round and let the
        // partners merge into one line rather than two near-duplicates.
        const key = r[0] + '|' + r[1] + '|' + r[5].join(',');
        let u = st.ups.get(key);
        if (!u) st.ups.set(key, u = { r, w: [], base: 0 });
        u.w.push(a); u.base += r[6];
      }
    }
    if (ia >= 0) {
      st.rounds[ia]++;
      // One round is one meeting between two schools however many opponents
      // carried it, hence distinct schools rather than distinct people.
      const os = new Set();
      for (const o of r[5]) {
        const d2 = byId.get(o);
        if (d2) { const j = rivSchoolId(st, d2); if (j >= 0) os.add(j); }
      }
      for (const j of os) {
        const key = ia * RIV_SMUL + j;
        let c = st.cell.get(key);
        if (!c) st.cell.set(key, c = [0, 0, 0]);
        c[0]++; c[1] += r[4]; c[2] += r[7] / os.size;
      }
    }
    for (const b of r[5]) {
      if (a >= b) continue;                    // every meeting sits in both histories
      const key = a * RIV_PAIR + b;
      let e = st.pair.get(key);
      if (!e) st.pair.set(key, e = [0, 0]);
      e[0]++; e[1] += r[4];                    // fractional: a split panel is half a win
    }
  }
}
/* Seasons and venues are only wanted for pairs that actually recur, and holding
   a Map against all 178,000 pairings costs far more than a second pass over the
   same rows. */
function rivHot(st) {
  st.det = new Map();
  for (const [k, e] of st.pair) {
    if (e[0] < RIV_DETAIL) continue;
    st.det.set(k, { k, n: e[0], w: e[1], s0: 9999, s1: 0, at: new Map() });
  }
}
function rivDetail(st, p) {
  const a = +p;
  for (const r of D.history[p]) {
    if (!inSeasonRound(r)) continue;
    const t = tourns[r[0]];
    if (!t) continue;
    for (const b of r[5]) {
      if (a >= b) continue;
      const e = st.det.get(a * RIV_PAIR + b);
      if (!e) continue;
      if (t.season < e.s0) e.s0 = t.season;
      if (t.season > e.s1) e.s1 = t.season;
      // Grouped by name, not by tournament id: "they meet at Berkeley" is the
      // interesting fact, and Berkeley is a different id every year.
      e.at.set(t.name, (e.at.get(t.name) || 0) + 1);
    }
  }
}
function rivFinish(st) {
  const pairs = [];
  for (const e of st.det.values()) {
    let at = '', best = 0;
    for (const [n, c] of e.at) if (c > best) { best = c; at = n; }
    pairs.push({ a: Math.floor(e.k / RIV_PAIR), b: e.k % RIV_PAIR, n: e.n, w: e.w,
                 s0: e.s0, s1: e.s1, at, atN: best });
  }
  // School pairs, kept in both directions so a list can orient itself toward
  // whichever end of the pair is doing the winning.
  const sp = [];
  for (const [k, c] of st.cell) {
    const i = Math.floor(k / RIV_SMUL), j = k % RIV_SMUL;
    if (i === j || c[0] < RIV_SCHOOL_MIN) continue;
    const back = st.cell.get(j * RIV_SMUL + i) || [0, 0, 0];
    sp.push({ i, j, n: c[0], w: c[1], z: (2 * c[1] - c[0]) / Math.sqrt(c[0]), net: c[2] - back[2] });
  }
  const ups = [...st.ups.values()]
    .map(u => { const mine = u.base / u.w.length; return { r: u.r, w: u.w, mine, gap: u.r[10] - mine }; })
    .sort((x, y) => y.gap - x.gap).slice(0, 120);
  return { pairs, cell: st.cell, sName: st.name, sRounds: st.rounds, sp, ups, kill: st.kill };
}

function rivCompute(cb) {
  const key = String(SEASON);
  if (RIV.key === key && RIV.d) { cb(); return; }
  clearInterval(RIV.run);
  const pids = Object.keys(D.history);
  const st = { i: 0, phase: 0, pair: new Map(), cell: new Map(), ups: new Map(),
               kill: new Map(), sid: new Map(), name: [], rounds: [], det: null };
  RIV.run = setInterval(() => {
    // Roughly one frame of work per tick, so the page stays live while it reads.
    const t0 = performance.now();
    let done = false;
    while (performance.now() - t0 < 12) {
      if (st.i < pids.length) { (st.phase ? rivDetail : rivScan)(st, pids[st.i++]); continue; }
      if (st.phase === 0) { rivHot(st); st.phase = 1; st.i = 0; continue; }
      done = true; break;
    }
    const el = document.getElementById('riv-prog');
    if (!done) {
      if (el) el.textContent = `reading rounds… ${Math.round(st.phase * 50 + st.i / pids.length * 50)}%`;
      return;
    }
    clearInterval(RIV.run); RIV.run = null;
    RIV.key = key; RIV.d = rivFinish(st);
    cb();
  }, 0);
}

/* ---------------- shared bits ---------------- */
function rivTable(rows, cols, empty) {
  if (!rows.length) return `<p class="muted small">${empty || 'Nothing clears the gate here.'}</p>`;
  return `<div class="scroll"><table class="riv-t"><colgroup>${cols.map(c =>
      `<col${c.w ? ` style="width:${c.w}px"` : ''}>`).join('')}</colgroup><thead><tr>` +
    cols.map(c => `<th class="${c.n ? 'num' : ''}"${c.h ? ` title="${esc(c.h)}"` : ''}>${c.t}</th>`).join('') +
    '</tr></thead><tbody>' +
    rows.map((x, i) => `<tr style="--i:${Math.min(i, 20)}">` +
      cols.map(c => `<td class="${c.n ? 'num' : ''}">${c.f(x)}</td>`).join('') + '</tr>').join('') +
    '</tbody></table></div>';
}
// A person, clickable, with their school and rating underneath.
function rivPerson(pid) {
  const d = rivD(pid);
  if (!d) return '<span class="muted">unknown</span>';
  return `<span class="riv-lk" data-open="d:${d.person_id}">${nameCell(d)}` +
    `<span class="rk">${esc(short(d.school_c || d.school || 'no school'))} · ${int0(d.elo)}</span></span>`;
}
const rivSchoolLink = n => `<span class="riv-lk" data-open="s:${esc(n)}">${esc(n)}</span>`;
function rivBar(id, opts, cur) {
  return `<span class="sortbar" id="${id}">` + opts.map(([k, t, h]) =>
    `<button data-v="${k}"${k === cur ? ' class="on"' : ''}${h ? ` title="${esc(h)}"` : ''}>${t}</button>`).join('') + '</span>';
}
function rivWire(id, set) {
  const el = document.getElementById(id);
  if (!el) return;
  el.querySelectorAll('button').forEach(b => b.onclick = () => {
    el.querySelectorAll('button').forEach(x => x.classList.toggle('on', x === b));
    set(b.dataset.v);
  });
}

/* Diverging: one hue either side of a neutral middle, taken from the site's two
   palette hues so a re-roll moves it too. The lightness band is chosen to keep
   --ink readable on every step, in both themes, so cells never need bespoke
   text colours. */
function rivHues() {
  const css = getComputedStyle(document.documentElement);
  return { h: +(css.getPropertyValue('--h').trim() || 152),
           alt: +(css.getPropertyValue('--alt').trim() || 320), dark: netDark() };
}
function rivColour(t, hu) {
  const m = Math.min(1, Math.abs(t));
  return rgbCss(hsl2rgb(t < 0 ? hu.alt : hu.h, 8 + m * 56, hu.dark ? 12 + m * 30 : 96 - m * 40));
}
function rivRamp(hu, lo, mid, hi, note) {
  const stops = [-1, -0.5, 0, 0.5, 1].map(t => rivColour(t, hu)).join(',');
  return `<div class="riv-legend"><span>${lo}</span>` +
    `<i class="riv-ramp" style="background:linear-gradient(90deg,${stops})"></i>` +
    `<span>${hi}</span><span class="riv-mid">${mid} is neutral</span>` +
    (note ? `<span class="riv-note">${note}</span>` : '') + `</div>`;
}

/* ---------------- 1. rivalry board ---------------- */
const RIV_VIEWS = [
  ['met', 'most meetings', 'Pairings that have met most often.'],
  ['close', 'closest', 'Meetings weighted by how even the record is: n × balance², where balance is 1 on a dead level record and 0 on a sweep. Squared, so a 20-round 15–5 does not outrank a 12-round 6–6.'],
  ['lop', 'most lopsided', 'How far the record sits from a coin flip: (wins − losses) ÷ √meetings.'],
];
function rivBoard() {
  const host = document.getElementById('riv-board');
  if (!host) return;
  const bal = p => 1 - Math.abs(2 * p.w - p.n) / p.n;
  const score = { met: p => p.n, close: p => p.n * bal(p) * bal(p),
                  lop: p => Math.abs(2 * p.w - p.n) / Math.sqrt(p.n) }[RIV.view];
  const rows = RIV.d.pairs.filter(p => p.n >= RIV.min)
    .map(p => {
      // Whoever has more wins leads the row, so the record always reads forwards.
      const lead = p.w * 2 >= p.n;
      return { ...p, s: score(p), A: lead ? p.a : p.b, B: lead ? p.b : p.a,
               wA: lead ? p.w : p.n - p.w };
    })
    .sort((x, y) => y.s - x.s || y.n - x.n).slice(0, 50);
  // The last column is whatever the current view sorted on, so the order is
  // always visible. "Met" already has a column of its own.
  const last = RIV.view === 'lop'
    ? { t: 'Lopsided', n: 1, w: 74, f: p => dec1(p.s) + 'σ' }
    : { t: 'Balance', n: 1, w: 70, f: p => dec1(bal(p) * 100) + '%' };
  host.innerHTML = expandable(rows, 12, list => rivTable(list, [
    { t: 'Debater', w: 190, f: p => rivPerson(p.A) },
    { t: 'Debater', w: 190, f: p => rivPerson(p.B) },
    { t: 'Record', n: 1, w: 84, f: p => `<span class="w">${dec1(p.wA)}</span>–<span class="l">${dec1(p.n - p.wA)}</span>` },
    { t: 'Met', n: 1, w: 52, f: p => int0(p.n) },
    { t: 'Seasons', w: 82, f: p => rivSpan(p.s0, p.s1) },
    { t: 'Most often at', w: 190, f: p => `${esc(p.at)}<span class="rk">${p.atN}× of ${p.n}</span>` },
    last,
  ], `No pairing has met ${RIV.min} times${SEASON === 'all' ? '' : ' this season'}.`));
  wireOpens();
}

/* ---------------- 2. school versus school ---------------- */
function rivPool() {
  const d = RIV.d, meta = new Map(schools.map(s => [s.school, s]));
  const key = { rounds: x => x.rounds,
                elo: x => (meta.get(x.s) || {}).top5_elo || 0,
                debaters: x => (meta.get(x.s) || {}).debaters || 0 }[RIV.order];
  return d.sName.map((s, i) => ({ i, s, rounds: d.sRounds[i] }))
    .filter(x => x.rounds > 0).sort((a, b) => key(b) - key(a)).slice(0, RIV.n);
}
function rivMatrix() {
  const host = document.getElementById('riv-mx');
  if (!host) return;
  const d = RIV.d, top = rivPool(), N = top.length, hu = rivHues();
  const cw = N <= 10 ? 62 : N <= 15 ? 50 : N <= 25 ? 40 : 33;
  const cf = N <= 15 ? 10.5 : N <= 25 ? 10 : 8.8;
  const at = (i, j) => d.cell.get(top[i].i * RIV_SMUL + top[j].i);
  // Flow is unbounded, so the ends of the scale come from the pairs on screen —
  // clipped at the 90th percentile, since one runaway pair would otherwise
  // flatten everything else to grey.
  let scale = 1;
  if (RIV.mode === 'flow') {
    const mags = [];
    for (let i = 0; i < N; i++) for (let j = 0; j < N; j++) {
      if (i === j) continue;
      const c = at(i, j);
      if (c) { const b = at(j, i); mags.push(Math.abs(c[2] - (b ? b[2] : 0))); }
    }
    mags.sort((a, b) => a - b);
    scale = mags[Math.floor(mags.length * 0.9)] || 1;
  }
  let body = '';
  for (let i = 0; i < N; i++) {
    body += `<tr><th class="riv-rh" scope="row"><span class="riv-lk" data-open="s:${esc(top[i].s)}">` +
      `<b>${i + 1}</b> ${esc(top[i].s)}</span></th>`;
    for (let j = 0; j < N; j++) {
      if (i === j) { body += `<td class="riv-c riv-diag" title="${esc(top[i].s)} against itself">—</td>`; continue; }
      const c = at(i, j);
      if (!c) { body += `<td class="riv-c riv-none" title="${esc(top[i].s)} has never met ${esc(top[j].s)}">·</td>`; continue; }
      const b = at(j, i), net = c[2] - (b ? b[2] : 0), rate = c[1] / c[0] * 100;
      // Colour is the shrunk rate — two phantom split rounds — so a 1–0 cell is
      // pale rather than painted as total dominance. The printed number is raw.
      // Full colour at ±25 points, because almost nothing lives outside that and
      // a scale that runs to 0 and 100 leaves the whole grid blank.
      const t = RIV.mode === 'flow' ? net / scale
        : ((c[1] + RIV_PRIOR) / (c[0] + 2 * RIV_PRIOR) - 0.5) / RIV_CLIP;
      const label = `${top[i].s} vs ${top[j].s}: ${dec1(c[1])}–${dec1(c[0] - c[1])} in ${c[0]} rounds, ` +
        `${dec1(rate)}%, net ${rivK(net)} Elo`;
      body += `<td class="riv-c" data-i="${i}" data-j="${j}" tabindex="0" title="${esc(label)}"` +
        ` style="background:${rivColour(t, hu)}">${RIV.mode === 'flow' ? rivK(net) : dec1(rate)}</td>`;
    }
    body += '</tr>';
  }
  // The width is stated rather than left to the table: table-layout:fixed with
  // width:auto shrink-to-fits to the container, which crushed 40 columns into
  // the page instead of letting them scroll.
  const wide = 158 + N * cw + N + 2;
  host.innerHTML = `<div class="scroll riv-mxwrap"><table class="riv-mx" style="--cw:${cw}px;--cf:${cf}px;width:${wide}px">` +
    `<colgroup><col style="width:158px"><col span="${N}" style="width:${cw}px"></colgroup>` +
    `<thead><tr><th class="riv-corner">${RIV.mode === 'flow' ? 'net Elo →' : 'win % →'}</th>` +
    top.map((x, j) => `<th class="riv-vh" title="${esc(x.s)}"><span><b>${j + 1}</b> ${esc(x.s)}</span></th>`).join('') +
    `</tr></thead><tbody>${body}</tbody></table></div>` +
    rivRamp(hu,
      RIV.mode === 'flow' ? '-' + rivK(scale).slice(1) : '25%',
      RIV.mode === 'flow' ? 'level' : '50%',
      RIV.mode === 'flow' ? rivK(scale) : '75%',
      RIV.mode === 'flow' ? 'net Elo the row school has taken off the column school, clipped at the 90th percentile'
                          : 'the row school’s win rate, clipped at ±25 points and damped for small samples') +
    `<div class="riv-read" id="riv-read">hover a cell for the record — click to keep it</div>`;
  rivWireMatrix(top);
  wireOpens();
}
function rivWireMatrix(top) {
  const tbl = document.querySelector('#riv-mx .riv-mx'), read = document.getElementById('riv-read');
  if (!tbl || !read) return;
  const d = RIV.d;
  const say = td => {
    const i = +td.dataset.i, j = +td.dataset.j;
    const c = d.cell.get(top[i].i * RIV_SMUL + top[j].i);
    if (!c) return;
    const b = d.cell.get(top[j].i * RIV_SMUL + top[i].i), net = c[2] - (b ? b[2] : 0);
    read.innerHTML = `<b>${esc(top[i].s)}</b> vs <b>${esc(top[j].s)}</b> — ` +
      `<span class="w">${dec1(c[1])}</span>–<span class="l">${dec1(c[0] - c[1])}</span> ` +
      `in ${int0(c[0])} rounds · ${dec1(c[1] / c[0] * 100)}% · net ` +
      `<span class="${net >= 0 ? 'up' : 'dn'}">${rivK(net)}</span> Elo`;
    // Cross-hairs: a 25-wide grid is unreadable without them.
    tbl.querySelectorAll('.riv-hi').forEach(e => e.classList.remove('riv-hi'));
    tbl.querySelectorAll(`[data-i="${i}"],[data-j="${j}"]`).forEach(e => e.classList.add('riv-hi'));
    tbl.rows[i + 1].cells[0].classList.add('riv-hi');
    tbl.rows[0].cells[j + 1].classList.add('riv-hi');
  };
  tbl.addEventListener('mouseover', e => {
    const td = e.target.closest('td[data-i]');
    if (td && !RIV.pin) say(td);
  });
  tbl.addEventListener('focusin', e => {
    const td = e.target.closest('td[data-i]');
    if (td) { RIV.pin = null; read.classList.remove('riv-pinned'); say(td); }
  });
  tbl.addEventListener('click', e => {
    const td = e.target.closest('td[data-i]');
    if (!td) return;
    RIV.pin = RIV.pin === td ? null : td;
    if (RIV.pin) say(td);
    read.classList.toggle('riv-pinned', !!RIV.pin);
  });
}
function rivImbalance() {
  const host = document.getElementById('riv-imb');
  if (!host) return;
  const d = RIV.d;
  const rows = d.sp.filter(x => x.z > 0).sort((a, b) => b.z - a.z).slice(0, 30);
  host.innerHTML = expandable(rows, 8, list => rivTable(list, [
    { t: 'School', w: 170, f: x => rivSchoolLink(d.sName[x.i]) },
    { t: 'Beats', w: 170, f: x => rivSchoolLink(d.sName[x.j]) },
    { t: 'Record', n: 1, w: 96, f: x => `<span class="w">${dec1(x.w)}</span>–<span class="l">${dec1(x.n - x.w)}</span>` },
    { t: 'Win %', n: 1, w: 64, f: x => dec1(x.w / x.n * 100) },
    { t: 'Rounds', n: 1, w: 62, f: x => int0(x.n) },
    { t: 'Lopsided', n: 1, w: 72, f: x => dec1(x.z) + 'σ' },
    { t: 'Net Elo', n: 1, w: 72, f: x => `<span class="${x.net >= 0 ? 'up' : 'dn'}">${rivK(x.net)}</span>` },
  ], `No school pair has met ${RIV_SCHOOL_MIN} times${SEASON === 'all' ? '' : ' this season'}.`));
  wireOpens();
}

/* ---------------- 3. Elo flow ---------------- */
function rivFlow() {
  const host = document.getElementById('riv-flow');
  if (!host) return;
  const d = RIV.d;
  const key = RIV.flow === 'rate' ? (x => x.net / x.n) : (x => x.net);
  const rows = d.sp.filter(x => x.net > 0).sort((a, b) => key(b) - key(a)).slice(0, 30);
  host.innerHTML = expandable(rows, 8, list => rivTable(list, [
    { t: 'School', w: 170, f: x => rivSchoolLink(d.sName[x.i]) },
    { t: 'Farms', w: 170, f: x => rivSchoolLink(d.sName[x.j]) },
    { t: 'Net Elo', n: 1, w: 78, h: 'points the first school has taken off the second, all rounds summed', f: x => `<span class="up">${rivK(x.net)}</span>` },
    { t: 'Per round', n: 1, w: 78, f: x => dec1(x.net / x.n) },
    { t: 'Rounds', n: 1, w: 62, f: x => int0(x.n) },
    { t: 'Record', n: 1, w: 96, f: x => `<span class="w">${dec1(x.w)}</span>–<span class="l">${dec1(x.n - x.w)}</span>` },
  ], `No school pair has met ${RIV_SCHOOL_MIN} times${SEASON === 'all' ? '' : ' this season'}.`));
  wireOpens();
}

/* ---------------- 4. giant killers ---------------- */
function rivUpsets() {
  const host = document.getElementById('riv-ups');
  if (!host) return;
  host.innerHTML = expandable(RIV.d.ups.slice(0, 40), 10, list => rivTable(list, [
    { t: 'Date', w: 82, f: u => esc(String((tourns[u.r[0]] || {}).date || '').slice(0, 10)) },
    { t: 'Tournament', w: 180, f: u => `${esc((tourns[u.r[0]] || {}).name || '')}<span class="rk">${rivRound(u.r)}</span>` },
    { t: 'Winners', w: 180, f: u => u.w.map(rivPerson).join('') },
    { t: 'Rated', n: 1, w: 58, h: 'the winners’ rating as it stood that day', f: u => int0(u.mine) },
    { t: 'Beat', w: 180, f: u => u.r[5].map(rivPerson).join('') },
    { t: 'Rated', n: 1, w: 58, h: 'mean rating of the room they beat, as it stood that day', f: u => int0(u.r[10]) },
    { t: 'Gap', n: 1, w: 62, h: 'how far above them the room was', f: u => `<b class="riv-gap">${int0(u.gap)}</b>` },
    { t: '±', n: 1, w: 56, h: 'rating the win was worth', f: u => `<span class="${u.r[7] >= 0 ? 'up' : 'dn'}">${signed(u.r[7])}</span>` },
  ], 'No upset of this size on record.'));
  wireOpens();
}
function rivKillers() {
  const host = document.getElementById('riv-gk');
  if (!host) return;
  const gate = rivGate(), minCh = 12;
  const rows = [...RIV.d.kill.entries()].filter(([, v]) => v[0] >= gate)
    .map(([pid, v]) => ({ d: rivD(pid), n: v[0], ch: v[1], k: v[2],
                          rate: v[2] / v[0] * 100, conv: v[1] ? v[2] / v[1] * 100 : 0 }))
    .filter(x => x.d && (RIV.gk === 'rate' || x.ch >= minCh))
    .sort((a, b) => RIV.gk === 'rate' ? b.rate - a.rate || b.k - a.k : b.conv - a.conv || b.k - a.k)
    .slice(0, 40);
  host.innerHTML = expandable(rows, 12, list => rivTable(list, [
    { t: 'Debater', w: 200, f: x => rivPerson(x.d.person_id) },
    { t: 'Elo', n: 1, w: 62, f: x => int0(x.d.elo) },
    { t: 'Rounds', n: 1, w: 62, f: x => int0(x.n) },
    { t: 'Faced a giant', n: 1, w: 82, f: x => int0(x.ch) },
    { t: 'Beat one', n: 1, w: 70, f: x => int0(x.k) },
    { t: 'Per 100 rounds', n: 1, w: 86, f: x => dec1(x.rate) },
    { t: 'Converted', n: 1, w: 76, f: x => x.ch ? dec1(x.conv) + '%' : '—' },
  ], `Nobody has ${gate} rounds${RIV.gk === 'rate' ? '' : ` and ${minCh} chances`} here.`));
  wireOpens();
}

/* ---------------- the tab ---------------- */
function buildRivalries() {
  const el = document.getElementById('p-rivalries');
  if (!el) return;
  // A season holds far fewer rematches than the whole archive, so the board's
  // gate starts lower there — at 4 a single season shows almost nothing.
  RIV.min = SEASON === 'all' ? 4 : 3;
  RIV.pin = null;
  el.innerHTML = `<div class="count" id="riv-prog">reading rounds… 0%</div>`;
  rivCompute(rivPaint);
}
function rivPaint() {
  const el = document.getElementById('p-rivalries');
  if (!el) return;
  const gate = rivGate();
  const season = SEASON === 'all' ? 'all time' : SEASON + '–' + String(+SEASON + 1).slice(2);
  el.innerHTML = `<div class="riv">
    <section class="riv-sec">
      <h3>Rivalry board${tip('Pairings that keep meeting. Records are fractional because a split panel counts as part of a win, the way every other record on this site does.')}</h3>
      <div class="controls">${rivBar('riv-view', RIV_VIEWS, RIV.view)}
        <select id="riv-min" aria-label="minimum meetings">${[3, 4, 5, 6, 8].map(n =>
          `<option value="${n}"${n === RIV.min ? ' selected' : ''}>${n}+ meetings</option>`).join('')}</select>
      </div>
      <div id="riv-board"></div>
      <p class="count" id="riv-bcount"></p>
    </section>

    <section class="riv-sec">
      <h3>School versus school${tip('Head to head between the schools that play the most. Read along a row: it is that school’s record against each column. The diagonal is a school against itself.')}</h3>
      <div class="controls">
        ${rivBar('riv-mode', [['win', 'win rate'], ['flow', 'Elo flow']], RIV.mode)}
        <select id="riv-n" aria-label="how many schools">${[10, 15, 25, 40].map(n =>
          `<option value="${n}"${n === RIV.n ? ' selected' : ''}>top ${n}</option>`).join('')}</select>
        <select id="riv-order" aria-label="which schools">
          <option value="rounds"${RIV.order === 'rounds' ? ' selected' : ''}>by rounds played</option>
          <option value="elo"${RIV.order === 'elo' ? ' selected' : ''}>by top-five rating</option>
          <option value="debaters"${RIV.order === 'debaters' ? ' selected' : ''}>by squad size</option>
        </select>
      </div>
      <div id="riv-mx"></div>
      <h4>Biggest imbalances${tip('Ranked by how far the record sits from a coin flip: (wins − losses) ÷ √rounds. A pair needs ' + RIV_SCHOOL_MIN + ' rounds together to appear.')}</h4>
      <div id="riv-imb"></div>
    </section>

    <section class="riv-sec">
      <h3>Elo flow between schools${tip('Net rating points one school has taken off another: every round between them, summed from each side and subtracted. It weighs the quality of a win rather than counting it — beating a stronger opponent moves more points. ' + RIV_SCHOOL_MIN + ' rounds minimum.')}</h3>
      <div class="controls">${rivBar('riv-flowmode', [['total', 'biggest total'], ['rate', 'per round']], RIV.flow)}</div>
      <div id="riv-flow"></div>
    </section>

    <section class="riv-sec">
      <h3>Giant killers${tip('A giant is an opponent standing ' + RIV_GIANT + ' rating points or more above you on the day — about a 30% chance of winning. Measured against the room as it stood, not against the rating swing, because early-career swings are large for reasons that have nothing to do with the result.')}</h3>
      <h4>Biggest single upsets</h4>
      <div id="riv-ups"></div>
      <h4>Most wins against the odds${tip('Gated at ' + gate + ' rounds' + (SEASON === 'all' ? '' : ' in this season') + '; the conversion board also needs 12 chances.')}</h4>
      <div class="controls">${rivBar('riv-gkbar', [['rate', 'per 100 rounds'], ['conv', 'conversion rate']], RIV.gk)}</div>
      <div id="riv-gk"></div>
      <p class="count">upsets are ${RIV_GIANT}+ points against · ${esc(season)}</p>
    </section>
  </div>`;

  rivBoard(); rivCount(); rivMatrix(); rivImbalance(); rivFlow(); rivUpsets(); rivKillers();
  rivWire('riv-view', v => { RIV.view = v; rivBoard(); });
  rivWire('riv-mode', v => { RIV.mode = v; RIV.pin = null; rivMatrix(); });
  rivWire('riv-flowmode', v => { RIV.flow = v; rivFlow(); });
  rivWire('riv-gkbar', v => { RIV.gk = v; rivKillers(); });
  document.getElementById('riv-min').onchange = e => { RIV.min = +e.target.value; rivBoard(); rivCount(); };
  document.getElementById('riv-n').onchange = e => { RIV.n = +e.target.value; RIV.pin = null; rivMatrix(); };
  document.getElementById('riv-order').onchange = e => { RIV.order = e.target.value; RIV.pin = null; rivMatrix(); };
}
function rivCount() {
  const el = document.getElementById('riv-bcount');
  if (!el) return;
  const n = RIV.d.pairs.filter(p => p.n >= RIV.min).length;
  el.textContent = `${n.toLocaleString()} pairings have met ${RIV.min}+ times · ` +
    (SEASON === 'all' ? 'all time' : SEASON + '–' + String(+SEASON + 1).slice(2));
}
