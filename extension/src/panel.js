/* The scouting panel: everything worth knowing about the team you are hitting.

   Opened by clicking a rating chip. Deliberately a single docked panel rather
   than a tooltip, because scouting is something you read for a minute, not
   something you glance at. */

(function (root) {
  'use strict';

  const esc = s => String(s == null ? '' : s)
    .replace(/[&<>"]/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
  const n0 = v => (v == null ? '–' : Math.round(v).toLocaleString());
  const pct = v => (v == null ? '–' : v.toFixed(1) + '%');

  const BREAKS = { 1: 'final', 2: 'semis', 4: 'quarters', 8: 'octos',
                   16: 'double octos', 32: 'triple octos' };

  function el() {
    let p = document.getElementById('de-panel');
    if (!p) {
      p = document.createElement('aside');
      p.id = 'de-panel';
      p.addEventListener('click', e => {
        if (e.target && e.target.classList.contains('de-close')) close();
      });
      document.body.appendChild(p);
    }
    return p;
  }

  function close() {
    const p = document.getElementById('de-panel');
    if (p) p.classList.remove('de-open');
  }

  /* One debater's block. Fields that the snapshot does not carry are simply
     omitted rather than shown as blank rows. */
  function personRow(p) {
    const se = typeof p.elo_se === 'number' ? ` <span class="de-se">±${Math.round(p.elo_se)}</span>` : '';
    const bits = [];
    if (p.r != null) bits.push(`${n0(p.r)} rounds`);
    if (p.wp != null) bits.push(`${pct(p.wp)} won`);
    if (p.pk != null) bits.push(`peak ${n0(p.pk)}`);
    const rec = [];
    if (p.prelim_w != null) rec.push(`prelims ${p.prelim_w}–${p.prelim_l}`);
    if (p.elim_w != null) rec.push(`elims ${p.elim_w}–${p.elim_l}`);
    if (p.best_break != null) {
      rec.push('best ' + esc(BREAKS[p.best_break] || String(p.best_break)));
    }
    if (typeof p.sos === 'number') rec.push(`opponents avg ${n0(p.sos)}`);
    return `<div class="de-person">
      <div class="de-name">${esc(p.n)}</div>
      <div class="de-rating">${n0(p.e)}${se}
        <span class="de-rank">#${n0(p.rk)}</span></div>
      <div class="de-sub">${bits.map(esc).join(' · ')}</div>
      ${rec.length ? `<div class="de-sub de-rec">${rec.join(' · ')}</div>` : ''}
    </div>`;
  }

  /* `side` is the team being scouted; `you` is the viewer's team if known. */
  function show(snap, side, opponent, ctx) {
    const p = el();
    const wp = ctx && ctx.range;
    const h2h = ctx && ctx.h2h;
    const conf = ctx && ctx.confidence;

    const warn = conf && conf !== 'exact'
      ? `<div class="de-warn">Identified by ${esc(ctx.why || conf)} — this may be
         the wrong debater.</div>` : '';

    const forecast = wp && wp.p != null ? `
      <div class="de-block">
        <div class="de-h">Forecast</div>
        <div class="de-big">${(100 * (ctx.isGov ? wp.p : 1 - wp.p)).toFixed(0)}%</div>
        <div class="de-sub">chance this side wins${
          wp.lo != null ? ` · plausible range ${(100 * Math.min(wp.lo, wp.hi)).toFixed(0)}–${(100 * Math.max(wp.lo, wp.hi)).toFixed(0)}%` : ''}</div>
      </div>` : '';

    const meetings = h2h ? `
      <div class="de-block">
        <div class="de-h">Against you</div>
        <div class="de-big">${h2h.wins}–${h2h.losses}</div>
        <div class="de-sub">${h2h.n} previous meeting${h2h.n === 1 ? '' : 's'}</div>
      </div>` : '';

    p.innerHTML = `
      <div class="de-head">
        <div>
          <div class="de-code">${esc(ctx && ctx.code || '')}</div>
          <div class="de-sub">${esc(side.map(x => x.s).filter(Boolean)[0] || '')}</div>
        </div>
        <button class="de-close" aria-label="close">×</button>
      </div>
      ${warn}
      ${side.map(personRow).join('')}
      ${forecast}
      ${meetings}
      <div class="de-foot">Ratings from the NPDL parli model${
        snap && snap.built ? ` · data to ${esc(String(snap.built).slice(0, 10))}` : ''}</div>`;
    p.classList.add('de-open');
  }

  root.DEPanel = { show, close };
})(typeof self !== 'undefined' ? self : globalThis);
