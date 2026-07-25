/* Eras — the circuit over time: regions, generations, partnerships.

   Season toggle. Everything here is a time series over all nine seasons, so
   slicing to one season would collapse a line to a point. The charts therefore
   always draw the whole span and MARK the selected season; only the partnership
   lists — where "the best pairs of 2023" is a real question — are filtered, and
   the school web fades the years around the selected one rather than deleting
   them, because succession is the thing it is drawing.

   The derived series are season-independent, so the caches below are global
   rather than keyed on SEASON and a season change repaints from them for free.
   Every pass is linear over 18,565 season rows / 9,934 partnerships, and the
   whole build measures ~50 ms cold and ~30 ms once the caches are warm, most of
   it parsing the markup rather than counting. Three frames on a deliberate click
   is a hitch, not a freeze, so nothing here needs the yielding layoutNet() does; the one
   iterative step, the school layout, is a hundred nodes and prints its own cost
   under the graph. Both figures are on the page so they can be checked. */

const ERAS_S = [...D.seasons].sort((a, b) => a - b);
const ERAS = { reg: null, coh: null, era: null, web: null };
const ERAS_W = 740;                          // full-width chart
const ERAS_C = { w: 300, h: 132, l: 32, r: 42, t: 14, b: 18 };   // one small multiple
const erasIdx = new Map(ERAS_S.map((s, i) => [s, i]));

/* ---------------- shared bits ---------------- */

// A hover readout anchored to a positioned host, flipped at the edges so it can
// never leave the box.
function erasTip(host) {
  let el = host.querySelector(':scope > .tip');
  if (!el) { el = document.createElement('div'); el.className = 'tip'; el.hidden = true; host.appendChild(el); }
  return (html, ev) => {
    if (!html) { el.hidden = true; return; }
    el.innerHTML = html; el.hidden = false;
    const b = host.getBoundingClientRect();
    let x = ev.clientX - b.left + 14, y = ev.clientY - b.top + 14;
    if (x + el.offsetWidth > b.width - 4) x = ev.clientX - b.left - 14 - el.offsetWidth;
    if (y + el.offsetHeight > b.height - 4) y = ev.clientY - b.top - 14 - el.offsetHeight;
    el.style.left = Math.max(4, x) + 'px'; el.style.top = Math.max(4, y) + 'px';
  };
}
// Sequential and diverging fills are written as color-mix against the theme's
// own surface, so one string is right in both themes and follows the shuffle
// button with no redraw. Diverging passes through --muted, a near-grey, because
// synergy is signed and zero has to look like nothing.
const erasSeq = t => `color-mix(in srgb, var(--accent) ${(12 + t * 76).toFixed(0)}%, var(--surface))`;
const erasDiv = v => `color-mix(in srgb, var(--${v >= 0 ? 'good' : 'bad'}) ${(Math.min(Math.abs(v), 1) * 88).toFixed(0)}%, var(--muted))`;
// The selected season, marked rather than filtered. A tinted band alone
// disappears over a saturated stack, so it carries a rule as well.
const erasMark = X => {
  if (SEASON === 'all' || !erasIdx.has(+SEASON)) return '';
  const x = X(erasIdx.get(+SEASON));
  return `<rect class="era-sel" x="${(x - 9).toFixed(1)}" y="0" width="18" height="600"/>` +
    `<line class="era-selline" x1="${x.toFixed(1)}" x2="${x.toFixed(1)}" y1="0" y2="600"/>`;
};
// Nearest season to a pointer, given the chart's own left pad and plot width.
function erasAt(ev, svg, vw, l, span) {
  const b = svg.getBoundingClientRect();
  const x = (ev.clientX - b.left) / b.width * vw;
  return Math.max(0, Math.min(ERAS_S.length - 1, Math.round((x - l) / span * (ERAS_S.length - 1))));
}

/* Region is categorical, so it takes the fixed hues the Network tab already
   uses, ordered by the same rule (frequency over all debaters) — a colour has
   to mean the same region on both tabs, and the shuffle button must not
   repaint it. The hexes live in page6.css as --rg0..7 so both themes work
   without a JS redraw. */
function erasPalette() {
  const freq = new Map();
  for (const d of debaters) if (d.region) freq.set(d.region, (freq.get(d.region) || 0) + 1);
  const top = [...freq.entries()].sort((a, b) => b[1] - a[1]).slice(0, 8).map(e => e[0]);
  return { top, colour: r => `var(--rg${top.indexOf(r) < 0 ? 'x' : top.indexOf(r)})` };
}

/* ---------------- 1. regional strength over time ---------------- */

function erasRegionData() {
  if (ERAS.reg) return ERAS.reg;
  const { top } = erasPalette();
  const pool = new Map(), nat = ERAS_S.map(() => []);
  for (const r of seasonRanks) {
    const i = erasIdx.get(r.season); if (i === undefined) continue;
    nat[i].push(r.elo);
    const d = byId.get(r.person_id);
    if (!d || !d.region) continue;           // 4,437 debaters have no region on Tabroom
    const k = top.includes(d.region) ? d.region : 'elsewhere';
    let a = pool.get(k); if (!a) { a = ERAS_S.map(() => []); pool.set(k, a); }
    a[i].push(r.elo);
  }
  const mean = v => v.length ? v.reduce((a, b) => a + b, 0) / v.length : null;
  const top5 = v => v.length < 5 ? null : mean([...v].sort((a, b) => b - a).slice(0, 5));
  const rows = [...top, 'elsewhere'].filter(k => pool.has(k)).map(k => {
    const a = pool.get(k);
    return { reg: k, n: a.map(v => v.length), mean: a.map(mean), top5: a.map(top5),
             total: a.reduce((n, v) => n + v.length, 0) };
  });
  const natTop5 = nat.map(top5);
  const all = rows.flatMap(r => [...r.mean, ...r.top5]).filter(v => v != null).concat(natTop5);
  return (ERAS.reg = { rows, natTop5, lo: Math.floor(Math.min(...all) / 25) * 25,
                       hi: Math.ceil(Math.max(...all) / 25) * 25 });
}

function erasRegionCard(r, d, colour) {
  const C = ERAS_C, span = C.w - C.l - C.r;
  const X = i => C.l + i / (ERAS_S.length - 1) * span;
  const Y = v => C.t + (1 - (v - d.lo) / (d.hi - d.lo)) * (C.h - C.t - C.b);
  // Gaps rather than interpolation where a region fielded fewer than five
  // debaters: a "top five" of three people is not the same measurement.
  const path = vals => vals.map((v, i) => v == null ? '' :
    `${i && vals[i - 1] != null ? 'L' : 'M'}${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join('');
  const ticks = [d.lo, (d.lo + d.hi) / 2, d.hi].map(v =>
    `<line class="era-grid" x1="${C.l}" x2="${C.w - C.r}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/>` +
    `<text class="era-ax" x="${C.l - 5}" y="${(Y(v) + 3).toFixed(1)}" text-anchor="end">${int0(v)}</text>`).join('');
  let last = -1;
  r.top5.forEach((v, i) => { if (v != null) last = i; });
  const end = last < 0 ? '' :
    `<circle class="era-dot" style="fill:${colour}" cx="${X(last).toFixed(1)}" cy="${Y(r.top5[last]).toFixed(1)}" r="2.6"/>` +
    `<text class="era-val" x="${(X(last) + 5).toFixed(1)}" y="${(Y(r.top5[last]) + 3).toFixed(1)}">${dec1(r.top5[last])}</text>`;
  const peak = Math.max(...r.n), at = ERAS_S[r.n.indexOf(peak)];
  return `<div class="ecard">
    <div class="ecard-h"><i style="background:${colour}"></i><b>${esc(r.reg)}</b>
      <span>${int0(r.n[r.n.length - 1])} in ${ERAS_S[ERAS_S.length - 1]} · peak ${int0(peak)} in ${at}</span></div>
    <svg viewBox="0 0 ${C.w} ${C.h}" data-reg="${esc(r.reg)}" role="img" aria-label="${esc(r.reg)} rating by season">
      ${erasMark(X)}${ticks}
      <path class="era-ref" d="${path(d.natTop5)}"/>
      <path class="era-mean" d="${path(r.mean)}"/>
      <path class="era-top5" style="stroke:${colour}" d="${path(r.top5)}"/>
      ${end}<g class="era-cross" style="display:none"><line y1="${C.t}" y2="${C.h - C.b}"/></g>
    </svg>
    <div class="ecard-x">${ERAS_S.map((s, i) => i % 4 ? '' :
      `<span style="left:${(X(i) / C.w * 100).toFixed(2)}%">${s}</span>`).join('')}</div>
  </div>`;
}

/* Composition of the circuit. Counts show growth, shares show migration, and
   they are the same stack — so it is a toggle, not two charts. */
const ERAS_RS = { l: 46, r: 76, t: 12, b: 26 };
function erasRegionStack(mode, d, colour) {
  const P = ERAS_RS, H = 230, span = ERAS_W - P.l - P.r;
  const totals = ERAS_S.map((s, i) => d.rows.reduce((a, r) => a + r.n[i], 0));
  const val = (r, i) => mode === 'share' ? r.n[i] / (totals[i] || 1) * 100 : r.n[i];
  const hi = mode === 'share' ? 100 : Math.ceil(Math.max(...totals) / 500) * 500;
  const X = i => P.l + i / (ERAS_S.length - 1) * span;
  const Y = v => P.t + (1 - v / hi) * (H - P.t - P.b);
  const base = ERAS_S.map(() => 0);
  let bands = '', labels = '';
  for (const r of d.rows) {
    const lower = ERAS_S.map((s, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(base[i]).toFixed(1)}`);
    const upper = [];
    for (let i = 0; i < ERAS_S.length; i++) { base[i] += val(r, i); upper.push(`L${X(i).toFixed(1)},${Y(base[i]).toFixed(1)}`); }
    bands += `<path class="era-band" style="fill:${colour(r.reg)}" data-reg="${esc(r.reg)}"
      d="${lower.join('')}${upper.reverse().join('')}Z"/>`;
    // Direct label only where the band is thick enough to own one; the legend
    // strip under the chart catches the rest.
    const last = ERAS_S.length - 1, v = val(r, last);
    if (Y(0) - Y(v) >= 12) labels += `<text class="era-blab" x="${ERAS_W - P.r + 8}" y="${(Y(base[last] - v / 2) + 3).toFixed(1)}">${esc(r.reg)}<tspan class="era-bnum" dx="5">${mode === 'share' ? dec1(v) + '%' : int0(r.n[last])}</tspan></text>`;
  }
  const ticks = [0, .25, .5, .75, 1].map(f => hi * f).map(v =>
    `<line class="era-grid" x1="${P.l}" x2="${ERAS_W - P.r}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/>` +
    `<text class="era-ax" x="${P.l - 6}" y="${(Y(v) + 3).toFixed(1)}" text-anchor="end">${mode === 'share' ? int0(v) + '%' : int0(v)}</text>`).join('');
  return `<svg class="era-stack" viewBox="0 0 ${ERAS_W} ${H}" role="img" aria-label="debaters by region and season">
    ${bands}${erasMark(X)}${ticks}${labels}
    ${ERAS_S.map((s, i) => `<text class="era-ax" x="${X(i).toFixed(1)}" y="${H - 9}" text-anchor="middle">${s}</text>`).join('')}
    <text class="era-ax" x="${P.l + 3}" y="${P.t - 3}">${mode === 'share' ? 'share of the placed field' : 'debaters placed'}</text></svg>`;
}

function erasSection1() {
  const d = erasRegionData(), { colour } = erasPalette(), L = ERAS_S.length - 1;
  const rows = d.rows.map(r => {
    const f5 = r.top5.findIndex(v => v != null), fN = r.n.findIndex(v => v > 0);
    const n0 = r.n[Math.max(fN, 0)];
    return { r, first5: f5 < 0 ? null : r.top5[f5], firstS: ERAS_S[Math.max(f5, 0)],
             d5: f5 < 0 || r.top5[L] == null ? null : r.top5[L] - r.top5[f5],
             firstN: n0, dN: n0 ? (r.n[L] / n0 - 1) * 100 : null };
  }).sort((a, b) => (b.d5 ?? -1e9) - (a.d5 ?? -1e9));
  return `<section class="era-sec">
    <h3 class="era-h">Regional strength over time</h3>
    <p class="era-note">Ratings are zero-sum, so the field mean is pinned near 1500 by construction — the grey
      line is a level check, not a trend. Regional strength lives in the top-five mean. ${
      int0(debaters.filter(d => !d.region).length)} of ${int0(debaters.length)} debaters have no region on
      Tabroom and appear in none of these panels; the dashed NPDL line counts them.</p>
    <div class="era-key">
      <span class="k"><i class="ln top5"></i>top five mean</span>
      <span class="k"><i class="ln mean"></i>every debater, mean</span>
      <span class="k"><i class="ln ref"></i>NPDL top five</span>
      <span class="k shared">every panel shares ${int0(d.lo)}–${int0(d.hi)}</span>
    </div>
    <div class="ecards" id="era-cards">${d.rows.map(r => erasRegionCard(r, d, colour(r.reg))).join('')}</div>
    <h4 class="era-h4">Who fields the debaters<span class="sortbar" id="era-stackmode">
      <button data-m="count" class="on">count</button><button data-m="share">share</button></span></h4>
    <div class="chart-host era-host" id="era-rstack">${erasRegionStack('count', d, colour)}</div>
    <div class="era-key">${d.rows.map(r =>
      `<span class="k"><i class="sw" style="background:${colour(r.reg)}"></i>${esc(r.reg)}</span>`).join('')}</div>
    <h4 class="era-h4">First season on record to ${ERAS_S[L]}</h4>
    ${smallTable(rows, [
      { t: 'Region', f: x => `<i class="era-sw" style="background:${colour(x.r.reg)}"></i>${esc(x.r.reg)}` },
      { t: 'Top 5 then', n: 1, f: x => x.first5 == null ? '—' : `${dec1(x.first5)}<span class="rk">${x.firstS}</span>` },
      { t: 'Top 5 now', n: 1, f: x => x.r.top5[L] == null ? '—' : dec1(x.r.top5[L]) },
      { t: 'Change', n: 1, f: x => x.d5 == null ? '—' : `<span class="${x.d5 >= 0 ? 'up' : 'dn'}">${signed(x.d5)}</span>` },
      { t: 'Debaters then', n: 1, f: x => int0(x.firstN) },
      { t: 'Debaters now', n: 1, f: x => int0(x.r.n[L]) },
      { t: 'Growth', n: 1, f: x => x.dN == null ? '—' : `<span class="${x.dN >= 0 ? 'up' : 'dn'}">${signed(x.dN)}%</span>` },
      { t: 'Person-seasons', n: 1, f: x => int0(x.r.total) },
    ])}
  </section>`;
}

/* ---------------- 2. cohorts and generations ---------------- */

function erasCohortData() {
  if (ERAS.coh) return ERAS.coh;
  const n = ERAS_S.length;
  const grid = ERAS_S.map(() => ERAS_S.map(() => 0));    // [entering class][season]
  for (const r of seasonRanks) {
    const d = byId.get(r.person_id); if (!d) continue;
    const c = erasIdx.get(d.first_season), s = erasIdx.get(r.season);
    if (c === undefined || s === undefined || s < c) continue;
    grid[c][s]++;
  }
  // Pooled survival: of everyone who entered, the share still competing k
  // seasons later. Only classes with a full k seasons of runway are in the
  // denominator, so the curve is never flattered by a class that is too young
  // to have left yet.
  const surv = [];
  for (let k = 0; k < n; k++) {
    let a = 0, b = 0;
    for (let c = 0; c + k < n; c++) { a += grid[c][c + k]; b += grid[c][c]; }
    surv.push(b ? a / b * 100 : 0);
  }
  const each = grid.map((g, c) => g.slice(c).map(v => g[c] ? v / g[c] * 100 : 0));
  return (ERAS.coh = { grid, surv, each, totals: ERAS_S.map((s, i) => grid.reduce((a, g) => a + g[i], 0)) });
}

const ERAS_CS = { l: 46, r: 14, t: 12, b: 26 };
function erasCohortStack(c) {
  const P = ERAS_CS, H = 250, span = ERAS_W - P.l - P.r;
  const hi = Math.ceil(Math.max(...c.totals) / 500) * 500;
  const X = i => P.l + i / (ERAS_S.length - 1) * span;
  const Y = v => P.t + (1 - v / hi) * (H - P.t - P.b);
  const base = ERAS_S.map(() => 0);
  let bands = '', labels = '';
  // Oldest class at the bottom, newest on top and in the strongest ink: the
  // mass of the field is always the year that has just arrived, and the
  // veterans are the pale slivers riding underneath it.
  for (let ci = 0; ci < ERAS_S.length; ci++) {
    const t = ci / (ERAS_S.length - 1);
    const lower = ERAS_S.map((s, i) => `${i ? 'L' : 'M'}${X(i).toFixed(1)},${Y(base[i]).toFixed(1)}`);
    const upper = [];
    for (let i = 0; i < ERAS_S.length; i++) { base[i] += c.grid[ci][i]; upper.push(`L${X(i).toFixed(1)},${Y(base[i]).toFixed(1)}`); }
    bands += `<path class="era-band" style="fill:${erasSeq(t)}" data-coh="${ci}" d="${lower.join('')}${upper.reverse().join('')}Z"/>`;
    // One direct label per class, where the band is thickest. Nine legend
    // swatches would say the same thing further from the ink.
    let bi = ci, bh = 0;
    for (let i = ci; i < ERAS_S.length; i++) if (c.grid[ci][i] > bh) { bh = c.grid[ci][i]; bi = i; }
    if (Y(0) - Y(bh) >= 15) {
      let below = 0;
      for (let k = 0; k < ci; k++) below += c.grid[k][bi];
      const lx = Math.max(P.l + 18, Math.min(ERAS_W - P.r - 18, X(bi)));
      labels += `<text class="era-clab" style="fill:${t > .55 ? 'var(--surface)' : 'var(--ink)'}"
        x="${lx.toFixed(1)}" y="${(Y(below + bh / 2) + 3).toFixed(1)}" text-anchor="middle">${ERAS_S[ci]}</text>`;
    }
  }
  const ticks = [0, .25, .5, .75, 1].map(f => hi * f).map(v =>
    `<line class="era-grid" x1="${P.l}" x2="${ERAS_W - P.r}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/>` +
    `<text class="era-ax" x="${P.l - 6}" y="${(Y(v) + 3).toFixed(1)}" text-anchor="end">${int0(v)}</text>`).join('');
  return `<svg class="era-stack" viewBox="0 0 ${ERAS_W} ${H}" role="img" aria-label="debaters by entering class">
    ${bands}${erasMark(X)}${ticks}${labels}
    ${ERAS_S.map((s, i) => `<text class="era-ax" x="${X(i).toFixed(1)}" y="${H - 9}" text-anchor="middle">${s}</text>`).join('')}
    <text class="era-ax" x="${P.l + 3}" y="${P.t - 3}">debaters placed, by the season they first appeared</text></svg>`;
}

function erasSurvival(c) {
  const W = 340, H = 172, P = { l: 36, r: 14, t: 14, b: 26 }, n = ERAS_S.length;
  const X = k => P.l + k / (n - 1) * (W - P.l - P.r);
  const Y = v => P.t + (1 - v / 100) * (H - P.t - P.b);
  const d = a => a.map((v, k) => `${k ? 'L' : 'M'}${X(k).toFixed(1)},${Y(v).toFixed(1)}`).join('');
  return `<svg class="era-stack" viewBox="0 0 ${W} ${H}" role="img" aria-label="retention by seasons since first">
    ${[0, 50, 100].map(v => `<line class="era-grid" x1="${P.l}" x2="${W - P.r}" y1="${Y(v)}" y2="${Y(v)}"/>
      <text class="era-ax" x="${P.l - 5}" y="${Y(v) + 3}" text-anchor="end">${v}%</text>`).join('')}
    ${c.each.map(a => `<path class="era-thin" d="${d(a)}"/>`).join('')}
    <path class="era-top5" style="stroke:var(--accent)" d="${d(c.surv)}"/>
    ${c.surv.map((v, k) => k > 4 ? '' :
      `<circle class="era-dot" cx="${X(k).toFixed(1)}" cy="${Y(v).toFixed(1)}" r="2.6"/>` +
      (k ? `<text class="era-val" x="${X(k).toFixed(1)}" y="${(Y(v) - 7).toFixed(1)}" text-anchor="middle">${dec1(v)}%</text>` : '')).join('')}
    ${[0, 2, 4, 6, 8].map(k => `<text class="era-ax" x="${X(k).toFixed(1)}" y="${H - 9}" text-anchor="middle">+${k}</text>`).join('')}
  </svg>`;
}

/* Who was on the circuit at the same time as X. Twelve thousand career bars is
   a wall, not a visualisation, so the tab splits the question in two: the stack
   above answers "how big was each generation and how fast did it leave", and
   this answers "who was around while I was" for one person at a time. Those are
   the two questions people actually ask of a timeline. Ranked by peak rating
   among the overlapping field, then drawn in career order so the handover from
   one generation to the next reads down the page. */
function erasOverlap(d) {
  const host = document.getElementById('era-overlap'); if (!host || !d) return;
  const lo = d.first_season, hi = d.last_season, over = [];
  for (const o of debaters) {
    if (o.person_id === d.person_id) continue;
    const n = Math.min(hi, o.last_season) - Math.max(lo, o.first_season) + 1;
    if (n > 0) over.push({ o, n });
  }
  const notable = over.filter(x => (x.o.rounds || 0) >= 25)
    .sort((a, b) => (b.o.peak_elo || 0) - (a.o.peak_elo || 0)).slice(0, 22)
    .sort((a, b) => a.o.first_season - b.o.first_season || a.o.last_season - b.o.last_season);
  const met = over.reduce((n, x) => n + (netRecord(d.person_id, x.o.person_id) ? 1 : 0), 0);
  const row = (o, n, r, self) => `<div class="grow${self ? ' self' : ''}">
    <div class="gn"><span data-open="d:${o.person_id}">${nameCell(o)}</span>
      <em>${esc(o.school_c || o.school || '')}</em></div>
    ${ERAS_S.map(s => `<div class="gc${s >= o.first_season && s <= o.last_season ? ' on' : ''}${
      SEASON !== 'all' && +SEASON === s ? ' sel' : ''}"><i></i></div>`).join('')}
    <div class="gv">${n}</div><div class="gv">${r ? `${r.w}–${r.l}` : '·'}</div></div>`;
  host.innerHTML = `<div class="era-ovhead">${nameCell(d)}<span class="muted">${esc(d.school_c || d.school || '')} ·
      ${d.first_season}–${d.last_season} · ${over.length.toLocaleString()} careers overlapped ·
      met ${met.toLocaleString()} of them</span></div>
    <div class="gantt-wrap"><div class="gantt">
      <div class="grow head"><div class="gn">Debater</div>${ERAS_S.map(s =>
        `<div class="gc${SEASON !== 'all' && +SEASON === s ? ' sel' : ''}">${String(s).slice(2)}</div>`).join('')}
        <div class="gv">Both</div><div class="gv">W–L</div></div>
      ${row(d, hi - lo + 1, null, true)}
      ${notable.map(x => row(x.o, x.n, netRecord(d.person_id, x.o.person_id), false)).join('')}
    </div></div>
    <p class="era-note">Bars run first season to last. Ranked by peak rating among the ${over.length.toLocaleString()}
      overlapping careers, minimum 25 rounds; <b>Both</b> is seasons shared, <b>W–L</b> is against ${esc(short(d.name))}.</p>`;
  wireOpens();
}

function erasSection2() {
  const c = erasCohortData();
  const turn = c.grid.map((g, i) => ({ s: ERAS_S[i], entered: g[i], sum: g.reduce((a, b) => a + b, 0) }));
  return `<section class="era-sec">
    <h3 class="era-h">Cohorts and generations</h3>
    <p class="era-note">Every debater filed under the season they first appear, then followed. Bands are entering
      classes, newest on top and in the strongest ink.</p>
    <div class="chart-host era-host" id="era-cstack">${erasCohortStack(c)}</div>
    <div class="era-two">
      <div><h4 class="era-h4">How long a class lasts</h4>
        <div class="chart-host era-host">${erasSurvival(c)}</div>
        <p class="era-note">Share of an entering class still competing n seasons later, pooled over every class
          with the runway to be counted. Thin lines are the individual classes.</p></div>
      <div><h4 class="era-h4">Entering classes</h4>
        ${smallTable(turn, [
          { t: 'Class', f: t => t.s },
          { t: 'Entered', n: 1, f: t => int0(t.entered) },
          { t: 'Of that field', n: 1, f: t => dec1(t.entered / (c.totals[erasIdx.get(t.s)] || 1) * 100) + '%' },
          { t: 'Person-seasons', n: 1, f: t => int0(t.sum) },
          { t: 'Seasons each', n: 1, f: t => dec1(t.sum / (t.entered || 1)) },
        ])}</div>
    </div>
    <h4 class="era-h4">Who overlapped with</h4>
    <div class="slot era-pick"><input type="search" id="era-q" placeholder="search a debater…"><div class="ac" id="era-ac"></div></div>
    <div id="era-overlap"></div>
  </section>`;
}

/* ---------------- 3. partnership networks ---------------- */

const ERAS_GATE = 30;                        // rounds together, for anything synergy-shaped
const erasSeasonsOf = t => String(t.seasons || '').split(',').map(s => +s.trim()).filter(Boolean);
const erasActive = t => SEASON === 'all' || erasSeasonsOf(t).includes(+SEASON);
const erasPairs = () => teams.filter(erasActive);
const erasGated = () => erasPairs().filter(t => t.rounds >= ERAS_GATE);

// Career centre of gravity, weighted by rounds — the x position in the school
// web. Discrete first_season buckets would stack everyone into nine columns.
function erasEra() {
  if (ERAS.era) return ERAS.era;
  const num = new Map(), den = new Map();
  for (const r of seasonRanks) {
    const w = Math.max(r.rounds || 1, 1);
    num.set(r.person_id, (num.get(r.person_id) || 0) + w * r.season);
    den.set(r.person_id, (den.get(r.person_id) || 0) + w);
  }
  const m = new Map();
  for (const [pid, w] of den) m.set(pid, num.get(pid) / w);
  return (ERAS.era = m);
}

function erasScatter(rows) {
  const H = 250, P = { l: 46, r: 16, t: 16, b: 32 };
  const xs = rows.map(t => t.team_elo), ys = rows.map(t => Math.abs(t.synergy));
  const x0 = Math.floor(Math.min(...xs) / 50) * 50, x1 = Math.ceil(Math.max(...xs) / 50) * 50;
  const m = Math.ceil(Math.max(...ys) / 50) * 50;
  const X = v => P.l + (v - x0) / (x1 - x0 || 1) * (ERAS_W - P.l - P.r);
  const Y = v => P.t + (1 - (v + m) / (2 * m)) * (H - P.t - P.b);
  const grid = [-m, -m / 2, 0, m / 2, m].map(v =>
    `<line class="era-grid${v === 0 ? ' zero' : ''}" x1="${P.l}" x2="${ERAS_W - P.r}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}"/>` +
    `<text class="era-ax" x="${P.l - 6}" y="${(Y(v) + 3).toFixed(1)}" text-anchor="end">${signed(v)}</text>`).join('');
  const xt = [];
  for (let v = x0; v <= x1; v += 100) xt.push(`<text class="era-ax" x="${X(v).toFixed(1)}" y="${H - 12}" text-anchor="middle">${int0(v)}</text>`);
  return `<svg class="era-stack" viewBox="0 0 ${ERAS_W} ${H}" role="img" aria-label="synergy against member rating">
    ${grid}${rows.map((t, i) => `<circle class="era-pt" data-i="${i}" data-open="d:${t.person_a}"
      style="fill:${erasDiv(t.synergy / m)}" cx="${X(t.team_elo).toFixed(1)}" cy="${Y(t.synergy).toFixed(1)}"
      r="${(2 + Math.sqrt(t.rounds) / 4).toFixed(1)}"/>`).join('')}${xt.join('')}
    <text class="era-ax" x="${ERAS_W - P.r}" y="${H - 2}" text-anchor="end">members’ mean rating →</text>
    <text class="era-ax" x="${P.l + 3}" y="${P.t - 5}">pair rating minus members’ mean</text></svg>`;
}

/* A school's partnership web. x is time, so the chain of who inherited whose
   partner reads left to right; y is relaxed so partners sit together and each
   chain gets its own horizontal band. Laid out as a free-floating force graph
   it was a hairball that said nothing about succession — which is the whole
   interest of a school's roster.

   Only chains are drawn: a component of three or more people, i.e. at least one
   partner swap. A pair who only ever debated with each other is a fact about
   two people, not a web, and at Irvington they were 120 of the 178 dots and all
   of the whitespace. The caption says how many were left out. */
function erasWeb(school, gate) {
  const t0 = performance.now();
  const era = erasEra();
  const ts = teams.filter(t => t.school === school && t.rounds >= gate);
  if (!ts.length) return `<p class="muted">No partnership at ${esc(school)} reached ${gate} rounds.</p>`;
  const idx = new Map(), all = [];
  const nodeOf = pid => {
    if (idx.has(pid)) return idx.get(pid);
    const d = byId.get(pid) || { person_id: pid, name: '?', first_season: ERAS_S[0], last_season: ERAS_S[0] };
    idx.set(pid, all.length);
    all.push({ pid, d, t: era.get(pid) ?? (d.first_season + d.last_season) / 2, y: 0, r: 0, c: all.length });
    return all.length - 1;
  };
  const raw = ts.map(t => ({ a: nodeOf(t.person_a), b: nodeOf(t.person_b), t }));
  // Union-find over the partnership graph, then keep only components of 3+.
  const find = i => { while (all[i].c !== i) i = all[i].c = all[all[i].c].c; return i; };
  for (const e of raw) { const a = find(e.a), b = find(e.b); if (a !== b) all[a].c = b; }
  const size = new Map();
  for (let i = 0; i < all.length; i++) { const r = find(i); size.set(r, (size.get(r) || 0) + 1); }
  all.forEach((n, i) => { n.root = find(i); n.keep = size.get(n.root) >= 3; });
  const nodes = all.filter(n => n.keep);
  const dropped = raw.filter(e => !all[e.a].keep).length;
  if (nodes.length < 3) return `<p class="muted">No partner swap at ${esc(school)} survives a ${gate}-round gate:
    ${raw.length} partnership${raw.length === 1 ? '' : 's'}, none of them linked. Try a lower gate.</p>`;
  const at = new Map(nodes.map((n, i) => [n.pid, i]));
  const edges = raw.filter(e => all[e.a].keep)
    .map(e => ({ a: at.get(all[e.a].pid), b: at.get(all[e.b].pid), t: e.t }));
  for (const e of edges) { nodes[e.a].r += e.t.rounds; nodes[e.b].r += e.t.rounds; }

  const H = Math.max(300, 74 + nodes.length * 7), P = { l: 22, r: 22, t: 26, b: 28 };
  // Whole seasons, so every gridline the axis names falls inside the plot.
  const lo = Math.floor(Math.min(...nodes.map(n => n.t))), hi = Math.ceil(Math.max(...nodes.map(n => n.t)));
  const X = t => P.l + (hi > lo ? (t - lo) / (hi - lo) : 0.5) * (ERAS_W - P.l - P.r);
  const rad = n => 3 + Math.sqrt(n.r) / 3.2;
  // Each chain gets a horizontal band sized by its membership, biggest first,
  // and a weak pull to the band's centre — otherwise the chains interleave and
  // the succession they encode is impossible to follow.
  const comps = new Map();
  nodes.forEach((n, i) => { let g = comps.get(n.root); if (!g) comps.set(n.root, g = []); g.push(i); });
  const groups = [...comps.values()].sort((a, b) => b.length - a.length);
  const plot = H - P.t - P.b;
  let cum = 0;
  for (const g of groups) {
    const y0 = P.t + cum / nodes.length * plot + 4, y1 = P.t + (cum + g.length) / nodes.length * plot - 4;
    g.forEach((i, k) => {
      nodes[i].y0 = y0; nodes[i].y1 = Math.max(y0 + 8, y1);
      nodes[i].y = y0 + (k + 0.5) / g.length * (y1 - y0);
    });
    cum += g.length;
  }
  nodes.forEach(n => { n.x = X(n.t); });
  // x is fixed by time, so only y relaxes: partners pull together, near
  // neighbours push apart. The sweep is limited to nodes within 46px of each
  // other in x, which is what keeps a hundred nodes under a millisecond.
  const order = [...nodes].sort((a, b) => a.x - b.x);
  for (let it = 0; it < 300; it++) {
    const k = 0.5 * (1 - it / 300) + 0.08;
    for (const e of edges) {
      const a = nodes[e.a], b = nodes[e.b], dy = (b.y - a.y) * 0.12 * k;
      a.y += dy; b.y -= dy;
    }
    for (let i = 0; i < order.length; i++) {
      const a = order[i];
      for (let j = i + 1; j < order.length && order[j].x - a.x < 52; j++) {
        const b = order[j], want = rad(a) + rad(b) + 11;
        const dy = b.y - a.y, dist = Math.hypot(b.x - a.x, dy);
        if (dist >= want || dist === 0) continue;
        const push = (want - dist) * 0.45 * (dy >= 0 ? 1 : -1);
        a.y -= push; b.y += push;
      }
    }
    // Clamped to its own chain's band rather than to the plot, so two chains
    // can never interleave and each one fills the room its size earned it.
    for (const n of nodes) n.y = Math.max(n.y0, Math.min(n.y1, n.y));
  }
  const mag = Math.max(60, ...edges.map(e => Math.abs(e.t.synergy || 0)));
  const marks = ERAS_S.filter(s => s >= lo && s <= hi).map(s =>
    `<line class="era-grid" x1="${X(s).toFixed(1)}" x2="${X(s).toFixed(1)}" y1="${P.t - 14}" y2="${H - P.b + 12}"/>` +
    `<text class="era-ax${SEASON !== 'all' && +SEASON === s ? ' on' : ''}" x="${X(s).toFixed(1)}" y="${H - 6}" text-anchor="middle">${s}</text>`).join('');
  const link = edges.map((e, i) => {
    const a = nodes[e.a], b = nodes[e.b];
    const len = Math.hypot(b.x - a.x, b.y - a.y) || 1;
    const cx = (a.x + b.x) / 2 + (b.y - a.y) / len * 13, cy = (a.y + b.y) / 2 - (b.x - a.x) / len * 13;
    return `<path class="era-link${erasActive(e.t) ? '' : ' off'}" data-e="${i}"
      style="stroke:${erasDiv(e.t.synergy / mag)};stroke-width:${(0.8 + Math.sqrt(e.t.rounds) / 3.4).toFixed(2)}"
      d="M${a.x.toFixed(1)},${a.y.toFixed(1)}Q${cx.toFixed(1)},${cy.toFixed(1)} ${b.x.toFixed(1)},${b.y.toFixed(1)}"/>`;
  }).join('');
  const dots = nodes.map((n, i) => `<circle class="era-node" data-n="${i}" data-open="d:${n.pid}"
    cx="${n.x.toFixed(1)}" cy="${n.y.toFixed(1)}" r="${rad(n).toFixed(1)}"/>`).join('');
  // Only the busiest partners carry a name, and only where one fits: candidates
  // are tried in order of rounds partnered, right side then left, and dropped
  // if the box would land on a dot or on a label already placed. Without this a
  // dense chain writes six names on top of each other; the rest are on hover.
  const boxes = nodes.map(n => [n.x - rad(n), n.x + rad(n), n.y - rad(n), n.y + rad(n)]);
  const hits = b => boxes.some(o => b[0] < o[1] && b[1] > o[0] && b[2] < o[3] && b[3] > o[2]);
  let names = '';
  for (const n of [...nodes].sort((a, b) => b.r - a.r).slice(0, 30)) {
    const label = short(n.d.name), w = label.length * 5.1 + 4, r = rad(n) + 3;
    for (const side of [1, -1]) {
      const x = side > 0 ? n.x + r : n.x - r - w;
      const box = [x, x + w, n.y - 5.5, n.y + 5.5];
      if (x < 2 || x + w > ERAS_W - 2 || hits(box)) continue;
      boxes.push(box);
      names += `<text class="era-nlab" x="${x.toFixed(1)}" y="${(n.y + 3).toFixed(1)}">${esc(label)}</text>`;
      break;
    }
  }
  ERAS.web = edges.map(e => e.t);            // what data-e on a link indexes
  const ms = performance.now() - t0;
  return `<svg class="era-web" viewBox="0 0 ${ERAS_W} ${H}" role="img" aria-label="${esc(school)} partnerships over time">
      ${marks}${link}${dots}${names}</svg>
    <div class="count">${groups.length} chain${groups.length === 1 ? '' : 's'} · ${nodes.length} debaters ·
      ${edges.length} partnerships at ${gate}+ rounds${dropped ? `, ${dropped} more that never linked to another pair` : ''} ·
      left to right is career centre of gravity · thickness is rounds together, colour is
      <span class="up">together</span>/<span class="dn">apart</span> · laid out in ${dec1(ms)} ms${
      SEASON === 'all' ? '' : ` · pairs idle in ${esc(SEASON)} are faded`}</div>`;
}

function erasSection3() {
  const nS = t => erasSeasonsOf(t).length;
  const long = [...erasPairs()].sort((a, b) => nS(b) - nS(a) || b.rounds - a.rounds).slice(0, 40);
  const gated = erasGated();
  const hi = [...gated].sort((a, b) => b.synergy - a.synergy).slice(0, 10);
  const lo = [...gated].sort((a, b) => a.synergy - b.synergy).slice(0, 10);
  // Both members clickable, so the row itself is not — nested data-open inside
  // a clickable row fires twice.
  const pair = t => [t.person_a, t.person_b].map(p => {
    const d = byId.get(p);
    return d ? `<span class="era-lnk" data-open="d:${p}">${badge(d.title)}${esc(short(d.name))}</span>` : '<span>?</span>';
  }).join(' <em class="amp">&amp;</em> ');
  const cols = mid => [
    { t: 'Partnership', f: pair },
    { t: 'School', f: t => `<span class="era-lnk" data-open="s:${esc(t.school)}">${esc(t.school)}</span>` },
    ...mid,
    { t: 'Rounds', n: 1, f: t => int0(t.rounds) },
    { t: 'Win %', n: 1, f: t => dec1(t.win_pct) },
  ];
  const synCols = cols([
    { t: 'Pair', n: 1, f: t => dec1(t.pair_elo) },
    { t: 'Members', n: 1, f: t => dec1(t.team_elo) },
    { t: 'Together', n: 1, f: t => `<span class="${t.synergy >= 0 ? 'up' : 'dn'}">${signed(t.synergy)}</span>` },
  ]);
  const counts = new Map();
  for (const t of teams) if (t.school && t.rounds >= 12) counts.set(t.school, (counts.get(t.school) || 0) + 1);
  const picks = [...counts.entries()].filter(e => e[1] >= 8).sort((a, b) => b[1] - a[1]);
  return `<section class="era-sec">
    <h3 class="era-h">Partnership networks</h3>
    <p class="era-note">${SEASON === 'all' ? 'Every partnership, all time.' :
      `Partnerships that competed in ${esc(SEASON)} — unlike a trend line, a pair does slice by season.`}</p>
    <h4 class="era-h4">Longest-running duos</h4>
    ${expandable(long, 10, list => smallTable(list, cols([
      { t: 'Seasons', f: t => `${erasSeasonsOf(t)[0]}–${String(erasSeasonsOf(t).slice(-1)[0]).slice(2)}<span class="rk">${nS(t)} seasons</span>` },
      { t: 'Pair', n: 1, f: t => dec1(t.pair_elo) },
      { t: 'Together', n: 1, f: t => `<span class="${t.synergy >= 0 ? 'up' : 'dn'}">${signed(t.synergy)}</span>` },
    ])))}
    <h4 class="era-h4">Worth more together${tip('Pair rating minus the mean of the two individual ratings. Gated at ' + ERAS_GATE + ' rounds together: below that a pair rating has barely moved off 1500 and the difference is noise.')}</h4>
    ${smallTable(hi, synCols)}
    <h4 class="era-h4">Worth less together</h4>
    ${smallTable(lo, synCols)}
    <h4 class="era-h4">Every pair with ${ERAS_GATE}+ rounds together</h4>
    <div class="chart-host era-host" id="era-scatter">${gated.length ? erasScatter(gated) :
      '<p class="muted">No pair in this season reached the gate.</p>'}</div>
    <p class="era-note">${gated.length.toLocaleString()} pairs. Height and colour are the same signed quantity, so
      the zero line is grey; radius is rounds together. Rating and synergy are all but uncorrelated — being good
      is not what makes two people work.</p>
    <h4 class="era-h4">A school's partnership web<span class="sortbar">
      <select id="era-school" aria-label="school">${picks.map(([s, n]) => `<option value="${esc(s)}">${esc(s)} — ${n}</option>`).join('')}</select>
      <select id="era-gate" aria-label="minimum rounds"><option value="5">5+ rounds</option>
        <option value="8" selected>8+ rounds</option><option value="12">12+ rounds</option>
        <option value="20">20+ rounds</option><option value="30">30+ rounds</option></select></span></h4>
    <p class="era-note">Only chains: three or more people linked by at least one partner swap. A pair who only
      ever debated each other is a fact about two people, not a web.</p>
    <div class="chart-host era-host" id="era-web"></div>
  </section>`;
}

/* ---------------- assembly ---------------- */

function buildEras() {
  const el = document.getElementById('p-eras');
  const t0 = performance.now();
  el.innerHTML = erasSection1() + erasSection2() + erasSection3();
  const ms = performance.now() - t0;
  const d = erasRegionData(), { colour } = erasPalette(), c = erasCohortData();
  const N = ERAS_S.length - 1;

  /* small multiples — one delegated handler for all nine cards */
  const cards = document.getElementById('era-cards'), showCard = erasTip(cards);
  cards.addEventListener('pointermove', e => {
    const svg = e.target.closest('svg[data-reg]');
    if (!svg) { showCard(null); return; }
    const r = d.rows.find(x => x.reg === svg.dataset.reg);
    const i = erasAt(e, svg, ERAS_C.w, ERAS_C.l, ERAS_C.w - ERAS_C.l - ERAS_C.r);
    const x = ERAS_C.l + i / N * (ERAS_C.w - ERAS_C.l - ERAS_C.r);
    const g = svg.querySelector('.era-cross'), ln = g.querySelector('line');
    ln.setAttribute('x1', x); ln.setAttribute('x2', x); g.style.display = '';
    showCard(`<b>${esc(r.reg)} · ${ERAS_S[i]}</b><br>top five ${r.top5[i] == null ? '—' : dec1(r.top5[i])}` +
      `<br>mean ${r.mean[i] == null ? '—' : dec1(r.mean[i])}<br>${int0(r.n[i])} debaters` +
      `<br>NPDL top five ${dec1(d.natTop5[i])}`, e);
  });
  cards.addEventListener('pointerleave', () => {
    showCard(null); cards.querySelectorAll('.era-cross').forEach(g => g.style.display = 'none');
  });

  /* region stack */
  const rs = document.getElementById('era-rstack'), showRs = erasTip(rs);
  rs.addEventListener('pointermove', e => {
    const p = e.target.closest('path[data-reg]');
    if (!p) { showRs(null); return; }
    const r = d.rows.find(x => x.reg === p.dataset.reg);
    const i = erasAt(e, rs.querySelector('svg'), ERAS_W, ERAS_RS.l, ERAS_W - ERAS_RS.l - ERAS_RS.r);
    const tot = d.rows.reduce((a, x) => a + x.n[i], 0);
    showRs(`<b>${esc(r.reg)} · ${ERAS_S[i]}</b><br>${int0(r.n[i])} debaters` +
      `<br>${dec1(r.n[i] / (tot || 1) * 100)}% of the placed field` +
      `<br>top five ${r.top5[i] == null ? '—' : dec1(r.top5[i])}`, e);
  });
  rs.addEventListener('pointerleave', () => showRs(null));
  el.querySelectorAll('#era-stackmode button').forEach(b => b.onclick = () => {
    el.querySelectorAll('#era-stackmode button').forEach(x => x.classList.toggle('on', x === b));
    rs.querySelector('svg').outerHTML = erasRegionStack(b.dataset.m, d, colour);
  });

  /* cohort stack */
  const cs = document.getElementById('era-cstack'), showCs = erasTip(cs);
  cs.addEventListener('pointermove', e => {
    const p = e.target.closest('path[data-coh]');
    if (!p) { showCs(null); return; }
    const ci = +p.dataset.coh;
    const i = erasAt(e, cs.querySelector('svg'), ERAS_W, ERAS_CS.l, ERAS_W - ERAS_CS.l - ERAS_CS.r);
    showCs(`<b>class of ${ERAS_S[ci]} · ${ERAS_S[i]}</b><br>${int0(c.grid[ci][i])} still competing` +
      `<br>${dec1(c.grid[ci][i] / (c.grid[ci][ci] || 1) * 100)}% of the class` +
      `<br>${dec1(c.grid[ci][i] / (c.totals[i] || 1) * 100)}% of that season’s field`, e);
  });
  cs.addEventListener('pointerleave', () => showCs(null));

  /* overlap picker — seeded with the strongest career on record so it is never empty */
  const q = document.getElementById('era-q');
  autocomplete(q, document.getElementById('era-ac'), x => { q.value = short(x.name); erasOverlap(byId.get(x.person_id)); });
  erasOverlap(debaters.reduce((a, b) => (b.peak_elo || 0) > (a.peak_elo || 0) ? b : a, debaters[0]));

  /* synergy scatter — same order the SVG was built in */
  const sc = document.getElementById('era-scatter'), showSc = erasTip(sc), pts = erasGated();
  sc.addEventListener('pointermove', e => {
    const p = e.target.closest('.era-pt');
    if (!p) { showSc(null); return; }
    const t = pts[+p.dataset.i]; if (!t) return;
    showSc(`<b>${esc(t.team)}</b><br>${esc(t.school || '')}<br>pair ${dec1(t.pair_elo)} · members ${dec1(t.team_elo)}` +
      `<br>together <span class="${t.synergy >= 0 ? 'up' : 'dn'}">${signed(t.synergy)}</span>` +
      `<br>${int0(t.rounds)} rounds · ${dec1(t.win_pct)}%`, e);
  });
  sc.addEventListener('pointerleave', () => showSc(null));

  /* school web. Repainting the graph writes over the host's innerHTML and takes
     the readout with it, so this one asks for its tip per move — erasTip only
     builds the node when it is missing. */
  const web = document.getElementById('era-web'), showWeb = (h, e) => erasTip(web)(h, e);
  const sel = document.getElementById('era-school'), gate = document.getElementById('era-gate');
  const paint = () => { web.innerHTML = erasWeb(sel.value, +gate.value); wireOpens(); };
  sel.onchange = paint; gate.onchange = paint; paint();
  web.addEventListener('pointermove', e => {
    const n = e.target.closest('.era-node'), l = e.target.closest('.era-link');
    if (n) {
      const o = byId.get(+n.getAttribute('data-open').split(':')[1]);
      if (!o) return showWeb(null);
      showWeb(`<b>${esc(short(o.name))}</b><br>${o.first_season}–${o.last_season} · ${dec1(o.elo)}` +
        `<br>${int0(o.rounds)} rounds · ${dec1(o.win_pct)}%`, e);
    } else if (l) {
      const t = (ERAS.web || [])[+l.dataset.e]; if (!t) return showWeb(null);
      showWeb(`<b>${esc(t.team)}</b><br>${esc(t.seasons)}<br>${int0(t.rounds)} rounds · ${dec1(t.win_pct)}%` +
        `<br>together <span class="${t.synergy >= 0 ? 'up' : 'dn'}">${signed(t.synergy)}</span>`, e);
    } else showWeb(null);
  });
  web.addEventListener('pointerleave', () => showWeb(null));

  wireOpens();
  const cnt = document.createElement('div');
  cnt.className = 'count';
  cnt.textContent = `${seasonRanks.length.toLocaleString()} season rows and ${teams.length.toLocaleString()} `
    + `partnerships, folded up in ${dec1(ms)} ms`;
  el.appendChild(cnt);
}
