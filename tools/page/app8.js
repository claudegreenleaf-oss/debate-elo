/* app8.js — usability, number clarity, and the feedback form.

   Three things live here.

   1. Routing and keyboard. The page had no address of its own: a debater you
      had opened could not be linked to, and the back button left the site
      entirely. Everything visible is now in the hash, so back walks the chain
      of people you clicked through and a link points at what you were reading.

   2. Number clarity. Every figure on the page carries what it is, in what
      units, over what period, and how it was worked out. D.notes (shipped by
      the rating code) says what a metric *is*; METRIC_UNITS below says the
      rest, so the two can be maintained apart.

   3. The feedback form, which has no backend and builds a prefilled GitHub
      issue instead. See FEEDBACK_TARGET.

   Fields the bundle may or may not carry yet — elo_se, prelim_w/prelim_l,
   elim_w/elim_l, best_break — are all read through helpers that fall back to
   something computed here from the round history, so nothing on the page goes
   blank while the rating code catches up.
*/

/* ================================================================
   1. WHERE FEEDBACK GOES
   ================================================================
   The site is one static file, so there is nothing to POST to. A submission
   becomes a prefilled "new issue" page on GitHub, opened in a new tab, and the
   person doing the reporting presses the green button.

   To move to a real endpoint later — Formspree, Netlify Forms, a Worker —
   change `kind` to 'post' and set `endpoint`. `sendFeedback()` below already
   branches on `kind`, so nothing else needs touching:

     const FEEDBACK_TARGET = {
       kind: 'post',
       endpoint: 'https://formspree.io/f/xxxxxxxx',   // expects JSON, CORS open
     };

   Labels only stick if they already exist in the repository; GitHub silently
   drops the rest, which is harmless.
*/
const FEEDBACK_TARGET = {
  kind: 'github-issue',
  repo: 'claudegreenleaf-oss/THOMAS',
  labels: ['site-feedback'],
  endpoint: '',
};

/* ================================================================
   2. METRIC NOTES — units, period, method
   ================================================================ */
const METRIC_UNITS = {
  /* The most important sentence on the site. Elo is an exponentially weighted
     filter, not an average: it tracks a debater who is changing rather than
     converging on a fixed number. Every place the rating is presented as a
     standing has to say so, or a 2018 debater at the top of an all-time table
     reads as a mistake. */
  elo: 'Rating points; everyone starts at 1500 and the field average stays near it. '
     + 'It is current form over a trailing window of rounds, not a verdict on a whole career — '
     + 'a debater who peaked in 2018 and stopped is still carried at the form they stopped on.',
  peak_elo: 'Rating points — the highest single reading of the career, whatever season is selected.',
  perf: 'Rating points. Worked back from the ratings of the opponents actually faced '
      + 'and the share of rounds won against them, so one lucky season shows up here before it shows up in Elo.',
  sos: 'Rating points — the mean rating of every opponent faced, one round one vote, each of them '
     + 'counted at the rating they carried INTO that round rather than the one they finished their career on. '
     + '1500 is an average field; 1700 is a national-circuit schedule.',
  form: 'Rating points gained or lost across the last ten rounds played. Zero is no change.',
  win_pct: 'Percent of rounds won, 0–100, over the rounds in the current season view. '
         + 'A split panel counts as the share of ballots taken, so a 2–1 is 0.67 of a win.',
  z_adj_mean: 'Standard deviations from the mean speaker score at the same tournament, '
            + 'after correcting for how generous the judge is. 0.0 is average, +1.0 is one deviation above.',
  percentile: 'Percent of rated debaters this debater sits above, 0–100.',
  glicko2: 'Rating points on the Glicko-2 scale, which also starts at 1500.',
  glicko2_rd: 'Rating points. Roughly one standard error: about two thirds of the time the true rating is inside one band, 95% inside two.',
};
/* Metrics this file adds, which the bundle has no note for. */
const EXTRA_NOTES = {
  se: 'The ± is how far this rating could be out, in rating points, measured by splitting the '
    + 'debater\u2019s match record in half at random and reading how far the two halves disagree. '
    + 'Two debaters whose bands overlap are not separated by the results: a 71-point gap can sit '
    + 'inside one error bar. It is LARGER for experienced debaters, whose ratings range over a far '
    + 'wider band, and that is measured rather than assumed \u2014 it is not a count of how much '
    + 'record is behind the number. Rounds is that.',
  rel: 'How much of this rating is signal rather than noise, from 0 to 1, measured by splitting the '
     + 'match record in half at random and correlating the two halves. Across the whole database it '
     + 'runs from about 0.32 to 0.58. It PEAKS at around twenty rounds and falls away on both sides, '
     + 'so it is not a reward for turning up: a 250-round career is measured very slightly less '
     + 'cleanly than a 40-round one, because the rating is tracking form that is genuinely moving.',
  last_season: 'The last season this debater has a round in. 2018 means the 2018\u201319 season. '
             + 'This table is all-time unless a season is chosen in the header, so a name at the top '
             + 'may have stopped competing years ago.',
  rank_band: 'Where this debater could plausibly sit in the table, not where they happen to land. '
           + 'The range is every position they would hold if their rating were one standard error higher or lower, '
           + 'against the field as it stands. A wide band means the order here is not evidence.',
  prelim_rec: 'Wins–losses in preliminary rounds only, over the rounds in the current season view. '
            + 'A win is ballot share, not a match count: a 2–1 decision is 0.67 of a win to one side and '
            + '0.33 to the other, which is why a record can read 18.3–7.7. That is the same arithmetic '
            + 'behind Win %, so the two always agree.',
  elim_rec: 'Wins–losses in elimination rounds only, over the rounds in the current season view, '
          + 'counted in ballot share the same way as the prelim record. '
          + 'A debater with nothing here has never broken.',
  best_break: 'The deepest elimination round this debater has ever debated in — reached, not won. '
            + 'Tabroom labels elimination rounds with bare numbers, so the depth is worked out from how many '
            + 'rooms the round ran: one room is the final, two the semifinals, four the quarterfinals. '
            + 'A partial break rounds up — a three-room round is quarters.',
  rounds: 'Debates on record in the current season view; every round counts once, prelim or elim. '
        + 'This is how much record is behind the rating, which is the question people usually mean '
        + 'when they ask how well established it is \u2014 a different question from how precisely '
        + 'it is measured, and the ± does not answer it.',
  ballots: 'Number of individual judge ballots, so a three-judge panel is three.',
};
function mnote(k, extra) {
  return [(D.notes || {})[k], METRIC_UNITS[k] || EXTRA_NOTES[k], extra].filter(Boolean).join(' ');
}
const mtip = (k, extra) => tip(mnote(k, extra));

/* ================================================================
   3. UNCERTAINTY — the ± and the rank band
   ================================================================
   A rating is an estimate and the table has always printed it as though it
   were a measurement. `elo_se` is the honest number; until the bundle carries
   it, Glicko-2's rating deviation is the same quantity measured on the same
   scale and is a fair stand-in. Which one is in use is named in the tooltip so
   nobody has to guess.
*/
const HAS_ELO_SE = debaters.some(d => d.elo_se != null);
const eloSE = d => {
  if (!d) return null;
  if (d.elo_se != null) return d.elo_se;
  return d.glicko2_rd != null ? d.glicko2_rd : null;
};
/* Never write "more rounds, more certain" anywhere on this site. It is false
   here, and the numbers on screen contradict it: `elo_se` RISES with experience
   (75 points at three rounds, 100 at forty-plus) because a veteran's rating
   ranges far more widely, while `elo_rel` PEAKS around twenty rounds and falls
   away on both sides. Both are measured over three disjoint half-splits of the
   real match record. The honest framing is that the rating tracks form rather
   than converging on a fixed truth, and that rounds played — not either of
   these — is the number that says how much record is behind it. */
const SE_NOTE = HAS_ELO_SE ? EXTRA_NOTES.se
  : 'The ± is Glicko-2\u2019s rating deviation, which measures how far the rating could be out, '
  + 'in rating points, on the same scale as the rating itself.';

/* The trust reading the site leads with. `elo_rel` is scale-free, so nobody has
   to hold the rating scale in their head to read it; `elo_se` is in points and
   is kept only as the ± beside the number it belongs to. `elo_lcb` is in the
   bundle and is deliberately unused: C/sqrt(rounds) fits the measured error
   worse than a flat line does, so it must not rank anything. */
const HAS_ELO_REL = debaters.some(d => d.elo_rel != null);
const REL_LO = 0.30, REL_HI = 0.65;
function relCell(d) {
  const v = d.elo_rel;
  if (v == null) return '';
  const t = Math.max(0, Math.min(1, (v - REL_LO) / (REL_HI - REL_LO)));
  return `${v.toFixed(2)}<span class="rel" aria-hidden="true"><i style="width:${(t * 100).toFixed(0)}%"></i></span>`;
}

/* Rounds and last season, carried beside every rating rather than left in a
   column somewhere off to the right. Without them a 64-round 2018 rating at the
   top of an all-time table simply reads as broken. */
function recordLine(d) {
  const bits = [];
  if (d.rounds != null) bits.push(int0(d.rounds) + ' rounds');
  if (d.last_season != null)
    bits.push('last ' + d.last_season + '\u2013' + String(d.last_season + 1).slice(2));
  return bits.length ? `<span class="rk rec">${bits.join(' \u00b7 ')}</span>` : '';
}

/* A rating with its error bar. */
function withSE(v, d, fmt = int0) {
  if (v == null) return '';
  const se = eloSE(d);
  return fmt(v) + (se == null ? '' : ` <span class="se">±${Math.round(se)}</span>`);
}

/* Ratings of the current field, ascending, for turning a rating into a place.
   Rebuilt only when the season changes. */
let BAND_KEY = '', BAND_SORTED = null;
function bandSorted() {
  const list = currentDebaters();
  const key = SEASON + '|' + list.length;
  if (BAND_KEY === key && BAND_SORTED) return BAND_SORTED;
  BAND_KEY = key;
  const vals = [];
  for (const d of list) if (d.elo != null) vals.push(d.elo);
  BAND_SORTED = Float64Array.from(vals).sort();
  return BAND_SORTED;
}
// How many entries sit strictly above v — one binary search, so a whole column
// of bands costs nothing.
function countAbove(arr, v) {
  let lo = 0, hi = arr.length;
  while (lo < hi) { const m = (lo + hi) >> 1; if (arr[m] > v) hi = m; else lo = m + 1; }
  return arr.length - lo;
}
function rankBand(d) {
  const se = eloSE(d);
  if (d.elo == null || se == null) return null;
  const arr = bandSorted();
  const best = countAbove(arr, d.elo + se) + 1;      // if they are really that good
  const worst = countAbove(arr, d.elo - se) + 1;     // if they are really that bad
  return { best, worst, n: arr.length };
}
/* The rank cell: the place it lands, and beneath it the places it could hold.
   Printing "#14" alone claims a precision the ratings do not have. */
function rankCell(d) {
  const r = d.rank;
  const b = rankBand(d);
  if (r == null && !b) return '';
  const head = r == null ? '' : '#' + Number(r).toLocaleString();
  if (!b) return head;
  const band = b.best === b.worst ? '#' + b.best.toLocaleString()
    : `#${b.best.toLocaleString()}–${b.worst.toLocaleString()}`;
  return `${head || band}<span class="rk band">${band}</span>`;
}

/* The headline rating on a debater's page: the number, its error bar, where it
   places them, and the places it could just as well have placed them. */
function ratingStat(value, d, rank, total) {
  const b = rankBand(d);
  const sub = [];
  if (rank) sub.push('#' + Number(rank).toLocaleString() + (total ? ' of ' + total.toLocaleString() : ''));
  if (b && b.best !== b.worst) sub.push(`could be #${b.best.toLocaleString()}\u2013${b.worst.toLocaleString()}`);
  return withSE(value, d) + (sub.length ? `<span class="rk band">${sub.join(' \u00b7 ')}</span>` : '')
    + recordLine(d);
}

/* A line above a season-sensitive table saying, in words, what its rows are.
   The season selector lives in the far corner of the header and people do not
   see it, so an all-time table reads as a current one and a name that stopped
   competing in 2018 sitting at the top reads as a fault. This says which table
   you are looking at and switches between the two, which is also the quickest
   way to notice that the selector up there does anything at all. */
function scopeBar(host, rows) {
  const latest = Math.max(...D.seasons);
  const el = document.createElement('div');
  el.className = 'scope';
  const n = rows.length.toLocaleString();
  el.innerHTML = SEASON === 'all'
    ? `<b>All time</b><span>${n} debaters, every season since ${Math.min(...D.seasons)}. `
      + `A rating is current form over a trailing window of rounds, so the top of this table `
      + `can belong to someone who last competed years ago \u2014 the rounds and last season `
      + `beside each rating say which.</span>`
      + `<button class="scope-go" data-season="${latest}">show ${latest}\u2013${String(latest + 1).slice(2)} only</button>`
    : `<b>${SEASON}\u2013${String(+SEASON + 1).slice(2)}</b><span>${n} debaters who competed that season, `
      + `rated on where they stood at the end of it.</span>`
      + `<button class="scope-go" data-season="all">show all time</button>`;
  host.insertBefore(el, host.firstChild);
  el.querySelector('.scope-go').onclick = e => {
    const sel = document.getElementById('season');
    sel.value = e.currentTarget.dataset.season;
    sel.dispatchEvent(new Event('change'));
  };
}

/* ================================================================
   4. RECORDS SPLIT BY ROUND TYPE, AND HOW FAR SOMEONE BROKE
   ================================================================
   Preferred from the bundle when it ships them; otherwise folded up from the
   round history in one pass, which is a few milliseconds over 197,000 rows and
   means these columns are never empty.

   How deep an elimination round is has to be measured, because the round label
   is only a number — "7" is a quarterfinal at one tournament and a final at
   another. The number of debaters who appeared in that round at that
   tournament says which it was.
*/
let ELIM_ROOM = null;
function elimRooms() {
  if (ELIM_ROOM) return ELIM_ROOM;
  const rooms = new Map();
  for (const pid in D.history) {
    for (const r of D.history[pid]) {
      if (!r[2]) continue;
      const k = r[0] + '|' + r[1];
      let s = rooms.get(k);
      if (!s) rooms.set(k, s = new Set());
      s.add(pid);
    }
  }
  ELIM_ROOM = new Map();
  for (const [k, s] of rooms) ELIM_ROOM.set(k, s.size);
  return ELIM_ROOM;
}
const BREAK_NAME = [[4, 'Final'], [8, 'Semis'], [16, 'Quarters'], [32, 'Octos'],
                    [64, 'Doubles'], [128, 'Triples']];
// The bundle's wording, in the page's own.
const BREAK_TEXT = { final: 'Final', semis: 'Semis', quarters: 'Quarters', octos: 'Octos',
                     'double octos': 'Doubles', 'triple octos': 'Triples' };
function breakName(n) {
  if (!n) return '';
  for (const [lim, name] of BREAK_NAME) if (n <= lim) return name;
  return 'Elims';
}
/* Round labels ship as bare numbers, so the page has been printing "7" and
   leaving the reader to work out that it was a quarterfinal here and a final
   there. The room size says which it was. */
function roundName(r) {
  const lab = String(r[1] == null ? '' : r[1]);
  const plain = /^\d+$/.test(lab) ? 'Round ' + lab : lab;
  if (!r[2]) return plain;
  return breakName(elimRooms().get(r[0] + '|' + r[1])) || plain;
}
/* The name is the label where there is one, and the "elim" tag only survives on
   a round the room count could not name — "Final elim" is not an improvement on
   "Final". */
function roundCell(r) {
  const n = roundName(r);
  return esc(n) + (r[2] && /^Round /.test(n) ? ' <span class="elim">elim</span>' : '');
}
// The same, for a heading that only has the tournament and the label.
function elimHeading(tIdx, label) {
  return breakName(elimRooms().get(tIdx + '|' + label))
    || (/^\d+$/.test(String(label)) ? 'Round ' + label : String(label));
}

const SPLIT_CACHE = new Map();
function splitRecords() {
  const key = String(SEASON);
  let m = SPLIT_CACHE.get(key);
  if (m) return m;
  const rooms = elimRooms();
  m = new Map();
  for (const pid in D.history) {
    const e = { pw: 0, pl: 0, ew: 0, el: 0, br: 0 };
    for (const r of D.history[pid]) {
      if (SEASON !== 'all' && !(tourns[r[0]] && tourns[r[0]].season === +SEASON)) continue;
      const w = r[4], l = 1 - w;
      if (r[2]) {
        e.ew += w; e.el += l;
        const n = rooms.get(r[0] + '|' + r[1]) || 0;
        if (n && (!e.br || n < e.br)) e.br = n;
      } else { e.pw += w; e.pl += l; }
    }
    m.set(+pid, e);
  }
  SPLIT_CACHE.set(key, m);
  return m;
}
// A split panel leaves fractional wins, so a whole number is printed whole.
const recNum = v => Math.abs(v - Math.round(v)) < 0.05 ? String(Math.round(v)) : v.toFixed(1);
const recPair = (w, l) => (w || l) ? `${recNum(w)}–${recNum(l)}` : '';

function prelimRec(d) {
  if (SEASON === 'all' && d.prelim_w != null)
    return recPair(d.prelim_w, d.prelim_l == null ? 0 : d.prelim_l);
  const e = splitRecords().get(d.person_id);
  return e ? recPair(e.pw, e.pl) : '';
}
function elimRec(d) {
  if (SEASON === 'all' && d.elim_w != null)
    return recPair(d.elim_w, d.elim_l == null ? 0 : d.elim_l);
  const e = splitRecords().get(d.person_id);
  return e ? recPair(e.ew, e.el) : '';
}
/* Sort keys: a text record cannot be ordered, so the table sorts on the number
   of elim wins and on how deep the break went. */
function bestBreak(d) {
  if (SEASON === 'all' && d.best_break != null) {
    // The bundle ships text ('final', 'double octos', ...); anything numeric is
    // a room size and gets named the same way the fallback names one.
    return typeof d.best_break === 'string'
      ? (BREAK_TEXT[d.best_break] || d.best_break) : breakName(d.best_break);
  }
  const e = splitRecords().get(d.person_id);
  return e ? breakName(e.br) : '';
}
/* Sortable numbers the table needs but the bundle does not carry. Written onto
   the row objects once per season so sorting stays a plain property read. */
let DECORATED = '';
function decorateDebaters() {
  const key = String(SEASON);
  if (DECORATED === key) return;
  DECORATED = key;
  const m = splitRecords();
  for (const d of currentDebaters()) {
    const e = m.get(d.person_id);
    d._prelimw = e ? e.pw : 0;
    d._elimw = e ? e.ew : 0;
    d._break = e && e.br ? 1000 - e.br : 0;
    d._se = eloSE(d);
  }
}
// The debaters table reads through this so the decoration is never stale.
function debaterRows() { decorateDebaters(); return currentDebaters(); }

/* ================================================================
   5. ROUTING — the page keeps its place in the address bar
   ================================================================
   Hash carries the tab, the season and whatever dialog is open:
     #tab=debaters&season=2024&open=d:311852
   Opening someone pushes a history entry, so the browser's back button walks
   back through the people you clicked through and then closes the dialog.
*/
const OPENERS = { d: 'openDebater', s: 'openSchool', t: 'openTourn', j: 'openJudge' };
let ROUTING = false, LAST_HASH = null, CUR_OPEN = null;

function readRoute() {
  const p = new URLSearchParams(location.hash.replace(/^#/, ''));
  return { tab: p.get('tab') || '', season: p.get('season') || '', open: p.get('open') || '' };
}
function writeRoute(patch) {
  if (ROUTING) return;
  const p = new URLSearchParams(location.hash.replace(/^#/, ''));
  for (const k of Object.keys(patch)) {
    const v = patch[k];
    if (v == null || v === '') p.delete(k); else p.set(k, String(v));
  }
  const h = '#' + p.toString();
  if (h === location.hash || (h === '#' && !location.hash)) return;
  LAST_HASH = h;
  location.hash = h;
}
function applyRoute() {
  const r = readRoute();
  ROUTING = true;
  try {
    const sel = document.getElementById('season');
    const want = r.season || 'all';
    if (want !== SEASON && [...sel.options].some(o => o.value === want)) {
      sel.value = want;
      sel.dispatchEvent(new Event('change'));
    }
    const tab = r.tab && TABS.some(t => t[0] === r.tab) ? r.tab : 'search';
    const cur = (document.querySelector('#tabs [aria-selected="true"]') || {}).dataset;
    if (!cur || cur.k !== tab) showTab(tab);
    if (r.open !== (CUR_OPEN || '')) {
      const i = r.open.indexOf(':');
      const kind = i < 0 ? '' : r.open.slice(0, i), val = i < 0 ? '' : r.open.slice(i + 1);
      if (!kind) { CUR_OPEN = null; if (dl.open) dl.close(); }
      else if (OPENERS[kind]) { CUR_OPEN = r.open; window[OPENERS[kind]](val); }
    }
  } finally { ROUTING = false; }
}
/* Wrapping rather than editing every call site: the tab buttons, the keyboard,
   the season selector and the route itself all end up here, and none of them
   has to remember to update the address. */
const _showTab = showTab;
window.showTab = function (k) {
  const out = _showTab.apply(this, arguments);
  if (!ROUTING) writeRoute({ tab: k === 'search' ? null : k });
  return out;
};
document.getElementById('season').addEventListener('change', () => {
  // app2's own handler has already run and moved SEASON, so this reads the new one.
  if (!ROUTING) writeRoute({ season: SEASON === 'all' ? null : SEASON });
});

// The four openers all end in a dialog, so wrapping them is the one place that
// knows something has been opened — no call site has to remember to say so.
for (const kind of Object.keys(OPENERS)) {
  const name = OPENERS[kind], orig = window[name];
  if (typeof orig !== 'function') continue;
  window[name] = function (v) {
    const out = orig.apply(this, arguments);
    if (!ROUTING && dl.open) { CUR_OPEN = kind + ':' + v; writeRoute({ open: CUR_OPEN }); }
    return out;
  };
}
dl.addEventListener('close', () => { CUR_OPEN = null; if (!ROUTING) writeRoute({ open: null }); });
window.addEventListener('hashchange', () => {
  if (location.hash === LAST_HASH) return;
  LAST_HASH = location.hash;
  applyRoute();
});

/* ================================================================
   6. COPY A LINK TO WHAT IS OPEN
   ================================================================ */
function copyText(text, btn) {
  const done = ok => {
    if (!btn) return;
    const was = btn.textContent;
    btn.textContent = ok ? 'copied' : 'press \u2318C';
    btn.classList.toggle('ok', ok);
    setTimeout(() => { btn.textContent = was; btn.classList.remove('ok'); }, 1600);
  };
  if (navigator.clipboard && location.protocol !== 'file:') {
    navigator.clipboard.writeText(text).then(() => done(true), () => done(false));
    return;
  }
  // file:// has no clipboard permission, so fall back to a selected textarea.
  const ta = document.createElement('textarea');
  ta.value = text; ta.style.position = 'fixed'; ta.style.opacity = '0';
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand('copy'); } catch { ok = false; }
  ta.remove(); done(ok);
}
// A share button beside the dialog's close button, wired once.
(function dialogShare() {
  const head = dl.querySelector('.dl-head');
  const close = head.querySelector('.close');
  const b = document.createElement('button');
  b.className = 'dl-link'; b.textContent = 'copy link';
  b.title = 'copy a link straight to this page';
  b.onclick = () => copyText(location.href, b);
  head.insertBefore(b, close);
})();

/* Head to head: picking the wrong side meant removing four people and typing
   four names again. */
(function h2hTools() {
  const swap = document.getElementById('vs-swap'), clear = document.getElementById('vs-clear');
  if (!swap || !clear) return;
  swap.onclick = () => {
    const g = picked.gov; picked.gov = picked.opp; picked.opp = g;
    slots('gov'); slots('opp'); predict();
  };
  clear.onclick = () => {
    picked.gov.length = 0; picked.opp.length = 0;
    slots('gov'); slots('opp'); predict();
  };
})();

/* ================================================================
   7. KEYBOARD
   ================================================================ */
const SHORTCUTS = [
  ['/', 'search from anywhere'],
  ['f', 'jump to the filter box on this tab'],
  ['[  ]', 'previous / next tab'],
  ['Esc', 'close what is open, or clear the box you are in'],
  ['browser back', 'step back through the people you have opened'],
  ['t', 'light or dark'],
  ['c', 'new colour scheme'],
  ['?', 'this list'],
];
function shortcutsHelp() {
  let el = document.getElementById('keys');
  if (!el) {
    el = document.createElement('dialog');
    el.id = 'keys';
    el.innerHTML = `<div class="dl-head"><div><h3>Keyboard</h3>
        <div class="counts">nothing here needs the mouse</div></div>
        <button class="close" aria-label="close">&times;</button></div>
      <div class="dl-body"><table class="keys"><tbody>` +
      SHORTCUTS.map(([k, t]) => `<tr><td><kbd>${esc(k)}</kbd></td><td>${esc(t)}</td></tr>`).join('') +
      `</tbody></table>
      <p class="muted small">Every table remembers its sort and its filter. Every debater, school,
      tournament and judge has its own link — open one and copy the address, or press
      <kbd>copy link</kbd> in the corner.</p></div>`;
    document.body.appendChild(el);
    el.querySelector('.close').onclick = () => el.close();
  }
  if (el.open) el.close(); else el.showModal();
}
// The filter box that belongs to whatever is on screen.
function activeFilter() {
  const panel = document.querySelector('.panel.on');
  return panel && panel.querySelector('input[type=search]');
}
const TYPING = el => el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA'
  || el.tagName === 'SELECT' || el.isContentEditable);

document.addEventListener('keydown', e => {
  if (e.metaKey || e.ctrlKey || e.altKey) return;
  const el = document.activeElement;
  if (e.key === 'Escape') {
    if (TYPING(el) && el.value) { el.value = ''; el.dispatchEvent(new Event('input')); e.preventDefault(); }
    else if (TYPING(el)) el.blur();
    return;
  }
  if (TYPING(el)) return;
  const k = e.key;
  if (k === '/') {
    e.preventDefault();
    showTab('search');
    const q = document.getElementById('q'); q.focus(); q.select();
  } else if (k === 'f') {
    const f = activeFilter();
    if (f) { e.preventDefault(); f.focus(); f.select(); }
  } else if (k === '[' || k === ']') {
    e.preventDefault();
    const cur = document.querySelector('#tabs [aria-selected="true"]');
    const i = TABS.findIndex(t => t[0] === (cur && cur.dataset.k));
    const j = (i + (k === ']' ? 1 : TABS.length - 1) + TABS.length) % TABS.length;
    showTab(TABS[j][0]);
    const btn = document.querySelector(`#tabs [data-k="${TABS[j][0]}"]`);
    if (btn) btn.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  } else if (k === '?') {
    e.preventDefault(); shortcutsHelp();
  } else if (k === 't') {
    document.getElementById('theme').click();
  } else if (k === 'c') {
    document.getElementById('shuffle').click();
  }
});
const helpBtn = document.getElementById('help');
if (helpBtn) helpBtn.onclick = shortcutsHelp;

/* ================================================================
   8. FEEDBACK
   ================================================================ */
const FB_KINDS = [
  ['feature', 'Something is missing', 'enhancement'],
  ['removal', 'Something should go', 'enhancement'],
  ['bug', 'Something is wrong', 'bug'],
];
const FB_DRAFT = 'feedback.draft';

function buildFeedback() {
  const el = document.getElementById('p-feedback');
  if (!el) return;
  const draft = store.get(FB_DRAFT, {}) || {};
  const pages = TABS.filter(t => t[0] !== 'feedback')
    .map(([k, t]) => `<option value="${k}">${esc(t)}</option>`).join('')
    + '<option value="misc">Something else / the site as a whole</option>';

  el.innerHTML = `<div class="fb">
    <h2>Tell me what is wrong with it</h2>
    <p class="fb-lede">There is no server behind this page, so a report becomes a prefilled issue on
      GitHub and opens in a new tab. Nothing is sent until you press the button there.</p>
    <form id="fb-form" novalidate>
      <label class="fb-field">
        <span>Which page${tip('The tab this is about. Pick "something else" for the site as a whole — the header, the colours, loading, anything that is not one tab.')}</span>
        <select id="fb-page"><option value="">choose a page…</option>${pages}</select>
        <em class="fb-err" id="fb-page-err"></em>
      </label>
      <label class="fb-field">
        <span>What kind${tip('Sorts the issue so it can be found later. Missing and should-go both land as enhancements; wrong lands as a bug.')}</span>
        <select id="fb-kind"><option value="">choose a kind…</option>${
          FB_KINDS.map(([v, t]) => `<option value="${v}">${esc(t)}</option>`).join('')}</select>
        <em class="fb-err" id="fb-kind-err"></em>
      </label>
      <label class="fb-field wide">
        <span>What happened, or what you want${tip('Be specific: which number, which debater, what you expected instead. A sentence that names something is worth ten that do not.')}</span>
        <textarea id="fb-body" rows="7" maxlength="4000"
          placeholder="The rating column on the Debaters tab…"></textarea>
        <em class="fb-count" id="fb-count">0 / 4000</em>
        <em class="fb-err" id="fb-body-err"></em>
      </label>
      <label class="fb-field wide">
        <span>Your name <i class="opt">optional</i>${tip('Only so you can be credited or asked a follow-up question. Leave it blank and the issue says anonymous.')}</span>
        <input type="text" id="fb-name" maxlength="80" autocomplete="name" placeholder="anonymous">
      </label>
      <div class="fb-actions">
        <button type="submit" class="fb-send">Open the report on GitHub</button>
        <button type="button" class="fb-copy" id="fb-copy">copy it as text instead</button>
      </div>
      <p class="fb-note muted small">Goes to
        <code>${esc(FEEDBACK_TARGET.repo)}</code>. Which season and which debater you had open are
        included so the report can be reproduced.</p>
    </form>
    <div class="fb-state" id="fb-state" hidden></div>
  </div>`;

  const F = id => document.getElementById(id);
  const page = F('fb-page'), kind = F('fb-kind'), body = F('fb-body'), name = F('fb-name');
  page.value = draft.page || ''; kind.value = draft.kind || '';
  body.value = draft.body || ''; name.value = draft.name || '';

  const count = () => { F('fb-count').textContent = `${body.value.length} / 4000`; };
  count();
  // A half-written report survives a stray tab click; it is cleared on send.
  const keep = () => {
    store.set(FB_DRAFT, { page: page.value, kind: kind.value, body: body.value, name: name.value });
  };
  [page, kind, body, name].forEach(i => i.addEventListener('input', () => { keep(); count(); clearErr(i); }));

  const clearErr = i => {
    const e = document.getElementById(i.id + '-err');
    if (e) { e.textContent = ''; }
    i.classList.remove('bad');
  };
  const setErr = (i, msg) => {
    const e = document.getElementById(i.id + '-err');
    if (e) e.textContent = msg;
    i.classList.add('bad');
  };

  F('fb-form').addEventListener('submit', ev => {
    ev.preventDefault();
    const bad = [];
    if (!page.value) { setErr(page, 'pick the page this is about'); bad.push(page); }
    if (!kind.value) { setErr(kind, 'pick what kind of report this is'); bad.push(kind); }
    const text = body.value.trim();
    if (text.length < 12) {
      setErr(body, text ? 'a few more words — say what you saw and what you expected'
                        : 'say what is wrong or what is missing');
      bad.push(body);
    }
    if (bad.length) { bad[0].focus(); fbState(false, 'Nothing was sent: ' + bad.length + ' field'
      + (bad.length === 1 ? '' : 's') + ' still to fill in.'); return; }
    sendFeedback({ page: page.value, kind: kind.value, body: text, name: name.value.trim() });
  });
  F('fb-copy').onclick = () => {
    const t = feedbackBody({ page: page.value, kind: kind.value, body: body.value.trim(), name: name.value.trim() });
    copyText(feedbackTitle({ page: page.value, kind: kind.value, body: body.value.trim() }) + '\n\n' + t, F('fb-copy'));
  };
}

const pageLabel = k => {
  if (k === 'misc') return 'the site as a whole';
  const t = TABS.find(x => x[0] === k);
  return t ? t[1] : k;
};
const kindLabel = k => { const x = FB_KINDS.find(y => y[0] === k); return x ? x[1] : k; };
const kindLabelShort = { feature: 'feature request', removal: 'removal request', bug: 'bug report' };

function feedbackTitle(f) {
  const first = String(f.body || '').split('\n')[0].trim();
  const gist = first.length > 72 ? first.slice(0, 69).trimEnd() + '…' : first;
  return `[${pageLabel(f.page)}] ${gist || kindLabelShort[f.kind] || 'feedback'}`;
}
function feedbackBody(f) {
  const where = CUR_OPEN ? CUR_OPEN.replace(/^d:/, 'debater ').replace(/^s:/, 'school ')
    .replace(/^t:/, 'tournament ').replace(/^j:/, 'judge ') : 'nothing open';
  return [
    `**Page:** ${pageLabel(f.page)}`,
    `**Kind:** ${kindLabelShort[f.kind] || f.kind}`,
    `**From:** ${f.name || 'anonymous'}`,
    '',
    f.body,
    '',
    '---',
    `season filter: ${SEASON === 'all' ? 'all time' : SEASON}  `,
    `open at the time: ${where}  `,
    `link: ${location.href}  `,
    `${(D.counts || {}).debaters || '?'} debaters, ${(D.counts || {}).matches || '?'} debates in this build`,
  ].join('\n');
}
function sendFeedback(f) {
  const title = feedbackTitle(f), body = feedbackBody(f);
  if (FEEDBACK_TARGET.kind === 'post' && FEEDBACK_TARGET.endpoint) {
    fetch(FEEDBACK_TARGET.endpoint, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, body, ...f }),
    }).then(r => {
      if (!r.ok) throw new Error(r.status);
      store.set(FB_DRAFT, {});
      fbState(true, 'Sent. Thank you — nothing else to do.');
    }).catch(err => fbState(false, 'That did not send (' + err.message + '). Copy it as text and send it by hand.'));
    return;
  }
  const labels = FEEDBACK_TARGET.labels.concat(
    (FB_KINDS.find(x => x[0] === f.kind) || [])[2] || []).join(',');
  const url = `https://github.com/${FEEDBACK_TARGET.repo}/issues/new?`
    + new URLSearchParams({ title, body, labels }).toString();
  // GitHub truncates a very long querystring, so an over-long report is caught
  // here rather than silently arriving cut in half.
  if (url.length > 7500) {
    fbState(false, 'That report is too long to hand over in a link. Shorten it, or press '
      + '"copy it as text instead" and paste it into a new issue.');
    return;
  }
  const w = window.open(url, '_blank', 'noopener');
  if (w) {
    store.set(FB_DRAFT, {});
    fbState(true, 'Opened GitHub in a new tab. Press the green <b>Create</b> button there and it is filed — '
      + 'nothing has been sent yet.', url);
  } else {
    fbState(false, 'The new tab was blocked. Use this link instead:', url);
  }
}
function fbState(ok, msg, url) {
  const el = document.getElementById('fb-state');
  if (!el) return;
  el.hidden = false;
  el.className = 'fb-state ' + (ok ? 'ok' : 'bad');
  el.innerHTML = `<b>${ok ? 'Ready' : 'Not sent'}</b> <span>${msg}</span>`
    + (url ? ` <a href="${esc(url)}" target="_blank" rel="noopener">open the issue</a>` : '');
  el.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
}

/* ================================================================
   9. START
   ================================================================ */
if (location.hash.length > 1) applyRoute();
