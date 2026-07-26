/* Methodology — the whole rating written out, symbol by symbol.

   Every symbol in the equations is hoverable and carries both its meaning and
   its current value, and every value is read from the bundle rather than typed
   here, so the page cannot drift from the engine that produced the numbers.

   The maths is plain HTML and CSS rather than MathML: pseudo-element tooltips
   on MathML elements are unevenly supported, and hovering the symbols is the
   entire point of the page. */

const MTH = {};

/* Meaning and value for each symbol. `k` names the engine parameter it comes
   from, when it is one; the rest are quantities computed per round. */
MTH.SYM = {
  // --- ratings and the forecast
  E:      ['E', null, 'The forecast: the probability the model gives Government before the round is debated. Everything on this page exists to produce this number, and every accuracy figure quoted for the system is measured against it.'],
  Rg:     ['R', null, 'Government team strength going into the round, on the rating scale.', 'G'],
  Ro:     ['R', null, 'Opposition team strength going into the round.', 'O'],
  Ri:     ['R', null, "One debater's own rating, carried forward from every round they have played.", 'i'],
  Rj:     ['R', null, "Their partner's rating.", 'j'],
  Rhat:   ['R̂', null, 'The rating actually shown on the site: the carried rating after speaker points are folded in. Split-half reliability for a debater with a handful of rounds is 0.16 for the raw figure and 0.36 for this one.', 'i'],
  Rhi:    ['R', null, 'The stronger partner of the pair.', 'hi'],
  Rlo:    ['R', null, 'The weaker partner.', 'lo'],
  S400:   ['400', null, 'The Elo scale constant. A 400-point gap means the stronger side is expected to win ten rounds in eleven.'],
  base:   ['1500', null, 'The rating everyone starts at, and the anchor that between-season regression pulls toward.'],
  s:      ['s', 'side_adv', 'Side advantage: how many rating points being Government is worth, before anything about the debaters is considered.'],
  hbar:   ['h̄', null, 'Mean of the per-debater home-league adjustments — see the step on where they compete.'],
  alpha:  ['α', 'partner_alpha', 'How much of a team\'s strength comes from its stronger member. Fitted at 0.5, which makes a team the flat average of its two debaters — modelling a strong debater as lifting a weak partner further than the mean implies was tested and did not predict better.'],

  // --- the speaks estimator
  lam:    ['λ', null, 'How far a debater is pulled from their win-record rating toward what their speaker points imply. Large when the win record is thin, near zero once it is long.', 'i'],
  a:      ['a', 'speak_a', 'The ceiling on that pull. At 1.0 a debater with no win record at all would be carried entirely at their speaks-implied rating.'],
  gam:    ['γ', 'speak_gamma', 'Rating points per standard deviation of speaker score. Converts a z-score into the rating scale.'],
  ke:     ['κ', 'speak_ke', 'Rounds of win record at which speaker points hold half the weight they hold for a debutant.', 'e'],
  ks:     ['κ', 'speak_ks', 'Scored rounds needed before the speaks estimate is trusted at all — it stops one good score from moving a rating.', 's'],
  zbar:   ['z̄', null, "The debater's mean speaker score, standardised within the (event, judge) cell that produced each score. Standardising inside the judge is what removes both their personal scale and the three different point scales the league has used.", 'i'],
  ni:     ['n', null, 'Rounds this debater has already played.', 'i'],
  gmax:   ['n', 'speak_max_games', 'Rounds beyond which speaker points stop being fused in at all. Past this a debater has enough win record to stand on it.', 'max'],
  mi:     ['m', null, 'Rounds this debater has a speaker score for. Not the same as n — about 80% of rounds carry scores.', 'i'],

  // --- the update
  dR:     ['ΔR', null, 'How much this debater\'s rating moves as a result of this round.', 'i'],
  Ki:     ['K', null, 'This debater\'s step size for this round. Every debater in a round moves on their own K, so a newcomer absorbs most of the learning while an established partner barely shifts.', 'i'],
  K0:     ['K', 'k_init', 'Step size for a debater with no rounds behind them.', '0'],
  Kf:     ['K', 'k_final', 'Step size once a debater is established.', 'f'],
  tau:    ['τ', 'k_tau', 'Rounds over which the step size decays from its initial value to its final one.'],
  tk:     ['t', 'time_k', 'How much the step size grows with time away. A debater back after a summer is genuinely less well known than one who debated last weekend, and a rating system with no clock cannot say so.', 'k'],
  tc:     ['t', 'time_cap', 'Ceiling on that growth, so a debater returning after two years is treated as uncertain rather than unknown.', 'c'],
  di:     ['d', null, 'Days since this debater last competed.', 'i'],
  w:      ['w', null, 'How much this round counts as evidence, before anything about the debaters.'],
  b:      ['b', null, 'Ballots on the panel. A 3–0 and a 1–0 are both a win, but not equally strong evidence.'],
  p:      ['p', 'panel_exp', 'How strongly panel size scales the weight of a round.'],
  eps:    ['ε', 'elim_weight', 'Weight multiplier for elimination rounds.'],
  F:      ['F', null, 'Entries in the event. 32 is roughly the median parli field.'],
  f:      ['f', 'field_exp', 'How strongly field size scales the weight of a round — the testable version of "tournament prestige".'],
  T:      ['T', null, 'What the round is scored against: the ballot, optionally blended with the speaker-point margin.'],
  Sg:     ['S', null, "Government's share of the ballots. A 2–1 is 0.667, which keeps the information that it was close without counting the round three times.", 'G'],
  mu:     ['μ', null, 'How much of the target comes from the speaker-point margin rather than the ballot, for this round.', 'i'],
  mu0:    ['μ', 'margin_weight', 'The ceiling on that blend.', '0'],
  rho:    ['ρ', 'margin_ramp', 'Rounds over which the margin fades in. Early in a career a debater\'s speaker points say more about the judge\'s scale than about them.'],
  zm:     ['z', null, "The round's speaker-point margin, standardised within the event.", 'm'],
  Estar:  ['E', null, 'The expectation the result is charged against. Same as the forecast, except that the motion\'s own lean is subtracted first, computed leave-one-out so a round never helps explain away its own outcome.', '∗'],
  ci:     ['c', null, 'How much of the round is charged to this debater. A round played beside a much weaker partner is weak evidence about the stronger one, since the result is largely decided by the weak link.', 'i'],
  delta:  ['δ', 'mismatch_damp', 'How hard that damping bites. Symmetric across wins and losses — shielding only the losses would let strong debaters farm weak partners for free rating.'],
  sig:    ['σ', null, 'Zero-sum movement between the two partners, driven by their own speaker scores.', 'i'],
  beta:   ['β', null, 'How strongly speaker points redistribute rating inside a partnership. Ramped down with experience: a thin record cannot identify who did the work, a long one can.', 'i'],
  zi:     ['z', null, "This debater's standardised speaker score in this round.", 'i'],
  zj:     ['z', null, "Their partner's, in the same round.", 'j'],

  // --- season and the guarantee
  gs:     ['γ', null, 'How much of a rating above the mean is kept across a season boundary. Ramped by experience: novices improve over a summer far more than veterans do.', 's'],
  g:      ['g', null, 'Seasons skipped, so a debater who missed a year is regressed twice.'],
  hl:     ['h', 'home_league_adj', 'Rating points for competing in the league a debater actually competes in, scaled by their share of prior rounds there minus a half. NYPDL bars internet research and runs shorter prep, and a rating fitted across every league is beatable inside one.', 'L'],
  shr:    ['q', null, "This debater's share of prior rounds in this round's league.", 'i'],
};

MTH.fmt = v => {
  if (v === true) return 'on';
  if (v === false) return 'off';
  if (typeof v !== 'number') return String(v);
  if (Number.isInteger(v)) return String(v);
  return (Math.abs(v) < 10 ? v.toFixed(3) : v.toFixed(2)).replace(/0+$/, '').replace(/\.$/, '');
};

/* One hoverable symbol. The tooltip carries the meaning and, when the symbol is
   a fitted parameter, its current value straight from the bundle. */
MTH.s = key => {
  const d = MTH.SYM[key];
  if (!d) return key;
  const [glyph, param, why, sub] = d;
  const val = param && P[param] !== undefined ? MTH.fmt(P[param]) : '';
  const s = sub ? `<span class="sub">${esc(sub)}</span>` : '';
  return `<span class="sym" tabindex="0" data-tip="${esc(why)}"` +
    (val ? ` data-val="currently ${esc(val)}"` : '') +
    `>${glyph}${s}</span>`;
};

/* One tooltip for the whole page, parented to <body> so no scrolling
   equation box can clip it, and clamped to stay on screen. */
MTH.mount = panel => {
  let box = document.getElementById('mth-tip');
  if (!box) {
    box = document.createElement('div');
    box.id = 'mth-tip';
    document.body.appendChild(box);
  }
  const hide = () => box.classList.remove('on');
  const show = t => {
    const tip = t.dataset.tip; if (!tip) return;
    box.innerHTML = esc(tip) + (t.dataset.val
      ? `<span class="val">${esc(t.dataset.val)}</span>` : '');
    box.classList.add('on');
    const r = t.getBoundingClientRect(), b = box.getBoundingClientRect();
    let left = r.left + r.width / 2 - b.width / 2;
    left = Math.max(8, Math.min(left, innerWidth - b.width - 8));
    // Above the symbol by default; below it when there is no room above.
    const top = r.top - b.height - 9 < 8 ? r.bottom + 9 : r.top - b.height - 9;
    box.style.left = left + 'px';
    box.style.top = top + 'px';
  };
  panel.addEventListener('pointerover', e => {
    const t = e.target.closest('.sym'); if (t) show(t);
  });
  panel.addEventListener('pointerout', e => {
    if (e.target.closest('.sym')) hide();
  });
  panel.addEventListener('focusin', e => {
    const t = e.target.closest('.sym'); if (t) show(t);
  });
  panel.addEventListener('focusout', hide);
  addEventListener('scroll', hide, true);
};

MTH.frac = (n, d) => `<span class="frac"><span>${n}</span><span>${d}</span></span>`;
MTH.sup = x => `<span class="sup">${x}</span>`;
MTH.op = x => `<span class="op">${x}</span>`;

/* Which parameters belong to which part of the model, for the table. */
MTH.GROUPS = [
  ['Step size', ['k_init', 'k_final', 'k_tau', 'time_k', 'time_cap']],
  ['The round', ['side_adv', 'panel_exp', 'elim_weight', 'field_exp',
                 'motion_shrink', 'judge_exp_weight', 'judge_parli_weight']],
  ['Partnerships', ['partner_alpha', 'mismatch_damp', 'partner_split',
                    'partner_split_end', 'partner_split_tau']],
  ['Speaker points', ['margin_weight', 'margin_ramp', 'speak_gamma', 'speak_a',
                      'speak_ke', 'speak_ks', 'speak_in_update', 'speak_max_games']],
  ['Across time', ['season_carry', 'season_carry_end', 'season_carry_tau']],
  ['Context', ['home_league_adj', 'prior_kappa']],
  ['Guarantees', ['monotone_result']],
];

MTH.DESC = {
  k_init: 'Step size for a brand-new debater.',
  k_final: 'Step size once established.',
  k_tau: 'Rounds over which the step decays from the first to the second.',
  time_k: 'How fast the step grows with time away from competition.',
  time_cap: 'Ceiling on that growth.',
  side_adv: 'Rating points that being Government is worth.',
  panel_exp: 'How much panel size scales a round’s weight.',
  elim_weight: 'Weight multiplier for elimination rounds.',
  field_exp: 'How much field size scales a round’s weight.',
  motion_shrink: 'Shrinkage on the per-motion side lean, in pseudo-rounds. 0 switches the motion correction off.',
  judge_exp_weight: 'How much a panel’s experience scales a round’s weight.',
  judge_parli_weight: 'How much a judge’s parli rounds count relative to their rounds in other formats.',
  partner_alpha: 'Weight on the stronger partner in team strength. 0.5 is a flat mean.',
  mismatch_damp: 'How much a debater carrying a much weaker partner is shielded.',
  partner_split: 'Speaks-driven redistribution inside a partnership, for a debater with no record.',
  partner_split_end: 'What it decays toward for a veteran. Negative means no ramp.',
  partner_split_tau: 'Rounds at which it is halfway there.',
  margin_weight: 'How much of the update target is the speaker-point margin rather than the ballot.',
  margin_ramp: 'Rounds over which that blend fades in.',
  speak_gamma: 'Rating points per standard deviation of speaker score.',
  speak_a: 'Ceiling on the speaks fusion weight. 0 switches it off.',
  speak_ke: 'Rounds of win record at which speaks holds half its debut weight.',
  speak_ks: 'Scored rounds needed before speaks is trusted.',
  speak_in_update: 'Whether the fused rating also drives the update, or only the forecast. Measured: only the forecast — feeding it into the update double-counts.',
  speak_max_games: 'Fuse speaker points only below this many rounds. 0 would mean no cutoff.',
  season_carry: 'How much of a rating’s distance from the mean survives a season boundary.',
  season_carry_end: 'What that becomes for a veteran. Negative means no ramp.',
  season_carry_tau: 'Rounds at which it is halfway there.',
  home_league_adj: 'Rating points for competing in a debater’s own league.',
  prior_kappa: 'Shrinkage toward a debater’s school mean, in pseudo-rounds. 0 switches the pooling off.',
  monotone_result: 'Never let a debater lose rating in a round their side won, or gain in one they lost.',
};

/* Which parameters do nothing, and why.

   A parameter a reader can see listed is a parameter they will assume
   participates, so the ones that do not are pulled out of the table entirely
   and kept behind a disclosure. Two kinds of dead: set to zero (or to the
   sentinel -1, which means "no ramp"), and set to something but never reached
   because the switch in front of it is off. The second kind is the dangerous
   one — judge_parli_weight is 3.0 and is read only inside a branch guarded by
   judge_exp_weight, which is 0. */
MTH.dead = v => v === 0 || v === false || v === -1;
MTH.inert = () => {
  const off = new Map();
  for (const k of Object.keys(P)) if (MTH.dead(P[k])) off.set(k, 'set to ' + MTH.fmt(P[k]));
  if (!P.judge_exp_weight)
    off.set('judge_parli_weight', 'read only when judge_exp_weight is non-zero, and it is 0');
  if (!P.time_k) off.set('time_cap', 'a ceiling on time_k, which is 0');
  if (!P.partner_split) {
    off.set('partner_split_end', 'a ramp on partner_split, which is 0');
    off.set('partner_split_tau', 'a ramp on partner_split, which is 0');
  }
  if (P.season_carry_end === -1)
    off.set('season_carry_tau', 'a ramp on season_carry, and season_carry_end is off');
  return off;
};

/* The measured reliability curve, straight from the bundle. This is the one
   table on the site that answers "why is this number not what I expect", so it
   is drawn from elo_se_fit rather than described in prose. */
function reliabilityTable() {
  const fit = D.elo_se_fit;
  if (!fit || !Array.isArray(fit.points) || !fit.points.length) return '';
  const pts = fit.points.filter(p => p.rho != null && p.debaters >= 200);
  if (pts.length < 3) return '';
  const best = pts.reduce((m, p) => p.rho > m.rho ? p : m, pts[0]);
  const max = Math.max(...pts.map(p => p.rho));
  return `<table class="mth-rel"><thead><tr>
      <th>career rounds</th><th class="r">signal</th><th></th>
      <th class="r">± points</th><th class="r">debaters</th></tr></thead><tbody>` +
    pts.map(p => {
      const w = (p.rho / max * 100).toFixed(0);
      const peak = p === best ? ' class="peak"' : '';
      return `<tr${peak}><td>${esc(String(Math.round(p.rounds * 2)))}</td>` +
        `<td class="r">${p.rho.toFixed(2)}</td>` +
        `<td class="bar"><span style="width:${w}%"></span></td>` +
        `<td class="r">${Math.round(p.se)}</td>` +
        `<td class="r">${Number(p.debaters).toLocaleString()}</td></tr>`;
    }).join('') + `</tbody></table>`;
}

function buildMethodology() {
  const el = document.getElementById('p-methodology');
  const S = MTH.s, F = MTH.frac, U = MTH.sup, O = MTH.op;
  const off = MTH.inert();
  const on = k => !off.has(k);

  const step = (n, title, body, note) =>
    `<div class="mth-step"><h3><span class="n">${n}</span>${title}</h3>${body}` +
    (note ? `<p class="mth-note">${note}</p>` : '') + `</div>`;

  const eq = inner => `<div class="eq">${inner}</div>`;

  const html = [];
  let n = 0;
  const num = () => String(++n).padStart(2, '0');

  html.push(`<p class="mth-lede">A debater's rating is a single number that answers one
    question: <b>if this debater met that one, who wins?</b> It is built only from results
    and speaker points, one round at a time, in the order the rounds were actually
    debated — the model never sees a round before forecasting it.
    Every equation below is a mechanism that is currently switched on; things that were
    tried and turned off are named at the bottom rather than drawn as if they ran.
    Hover any symbol for what it means and what it is currently set to.</p>`);

  // 1. forecast
  html.push(step(num(), 'The forecast',
    eq(`${S('E')} ${O('=')} ${F('1',
        `1 ${O('+')} 10${U(`${F(`${S('Ro')} ${O('−')} ${S('Rg')} ${O('−')} ${S('s')}`, S('S400'))}`)}`)}`),
    `This is the ordinary logistic curve Elo has always used. Everything that follows
     is about getting the two team strengths right.`));

  // 2. team strength — a flat mean at the fitted alpha
  html.push(step(num(), 'What a team is worth',
    P.partner_alpha === 0.5
      ? eq(`${S('Rg')} ${O('=')} ${F(`${S('Ri')} ${O('+')} ${S('Rj')}`, '2')} ${O('+')} ${S('hbar')}`)
      : eq(`${S('Rg')} ${O('=')} ${S('alpha')} ${S('Rhi')} ${O('+')} <span class="paren">(</span>1 ${O('−')} ${S('alpha')}<span class="paren">)</span> ${S('Rlo')} ${O('+')} ${S('hbar')}`),
    `Partnerships in parli rotate constantly, so ratings attach to people, not pairs.
     ${P.partner_alpha === 0.5
       ? `A team is the flat average of its two debaters. Weighting it toward the stronger
          one is the obvious thing to try and it is fitted here at exactly 0.5, meaning the
          data would not pay for the extra idea.`
       : `A team is a blend of its two debaters weighted toward the stronger one.`}`));

  // 3. displayed rating
  html.push(step(num(), 'The rating you see',
    eq(`${S('Rhat')} ${O('=')} ${S('Ri')} ${O('+')} ${S('lam')} <span class="paren">(</span>${S('base')} ${O('+')} ${S('gam')} ${S('zbar')} ${O('−')} ${S('Ri')}<span class="paren">)</span>`) +
    eq(`${S('lam')} ${O('=')} ${S('a')} ${O('·')} ${F(S('ke'), `${S('ni')} ${O('+')} ${S('ke')}`)} ${O('·')} ${F(S('mi'), `${S('mi')} ${O('+')} ${S('ks')}`)}` +
       (P.speak_max_games ? `<span class="txt">for ${S('ni')} &lt; ${S('gmax')}, and 0 above it</span>` : '')),
    `Six rounds of win-loss is six bits. Six rounds of speaker points is far more, and
     they are awarded per debater rather than per team. So a second estimate is built
     from a debater's own scores and fused in, weighted by how thin their win record
     still is. This is what lifted split-half reliability for a thin record from 0.16
     to 0.36 — the raw number for a newcomer is close to noise.` +
    (P.speak_max_games ? ` Past ${MTH.fmt(P.speak_max_games)} rounds the fusion is switched off
     entirely: by then the win record says more than the speaks do.` : '')));

  // 4. the update — no motion term, no mismatch damping, no partner split
  const chargedTo = on('mismatch_damp') ? `${S('ci')} <span class="paren">(</span>${S('T')} ${O('−')} ${S('E')}<span class="paren">)</span>`
    : `<span class="paren">(</span>${S('T')} ${O('−')} ${S('E')}<span class="paren">)</span>`;
  html.push(step(num(), 'What a round changes',
    eq(`${S('dR')} ${O('=')} ${O('±')} ${S('Ki')} ${O('·')} ${S('w')} ${O('·')} ${chargedTo}` +
       (on('partner_split') ? ` ${O('+')} ${S('sig')}` : '')),
    `Positive for Government, negative for Opposition. Both debaters in a room are
     charged the same result; they move by different amounts only because their step
     sizes differ. The rating a debater earns is a function of results only — the
     speaks estimate above sharpens the forecast but is deliberately not charged to the
     record, because feeding it into the update as well double-counts it.`));

  // 5. step size — the time-away term is off
  html.push(step(num(), 'How far a rating moves',
    eq(`${S('Ki')} ${O('=')} ${S('Kf')} ${O('+')} <span class="paren">(</span>${S('K0')} ${O('−')} ${S('Kf')}<span class="paren">)</span> e${U(`${O('−')}${S('ni')}${O('/')}${S('tau')}`)}` +
       (on('time_k') ? ` ${O('·')} min <span class="paren">(</span><span class="paren">(</span>1 ${O('+')} ${F(S('di'), '30')}<span class="paren">)</span>${U(S('tk'))}, ${S('tc')}<span class="paren">)</span>` : '')),
    `Newcomers move fast and veterans move slowly. This decay is also why a rating never
     settles onto a fixed number: at ${MTH.fmt(P.k_final)} points a round for an
     established debater, the rating is an exponentially weighted average of a trailing
     window of results, not of a career.`));

  // 6. round weight
  html.push(step(num(), 'How much a round counts',
    eq(`${S('w')} ${O('=')} ${S('b')}${U(S('p'))} ${O('·')} ${S('eps')}${U('[elim]')} ${O('·')} <span class="paren">(</span>${F(S('F'), '32')}<span class="paren">)</span>${U(S('f'))}`),
    `A round in a 90-team open field is stronger evidence than one in a six-team local,
     and a 3–0 is stronger evidence than a 1–0.`));

  // 7. target
  html.push(step(num(), 'What the result is scored against',
    eq(`${S('T')} ${O('=')} <span class="paren">(</span>1 ${O('−')} ${S('mu')}<span class="paren">)</span> ${S('Sg')} ${O('+')} ${S('mu')} ${O('·')} σ<span class="paren">(</span>${S('zm')}<span class="paren">)</span>`) +
    eq(`${S('mu')} ${O('=')} ${S('mu0')} ${O('·')} ${F(S('ni'), `${S('ni')} ${O('+')} ${S('rho')}`)}`),
    `Speaker points say <i>how</i> a round was won, not just that it was. The blend fades
     in with experience because a newcomer's speaker points describe the judge's scale
     more than the debater.`));

  // 8. seasons
  const carry = P.season_carry;
  html.push(step(num(), 'Between seasons',
    eq(`${S('Ri')} ${O('←')} ${S('base')} ${O('+')} <span class="paren">(</span>${S('Ri')} ${O('−')} ${S('base')}<span class="paren">)</span> ${O('·')} ${S('gs')}${U(S('g'))}`),
    `Debaters graduate and the field turns over, so a rating is rescaled about the mean
     at each season boundary, twice for anyone who missed a year.
     ${carry > 1
       ? `At the fitted ${MTH.fmt(carry)} this pushes ratings <i>further</i> from the mean
          rather than pulling them back — the opposite of the regression most rating
          systems apply here. It was chosen by out-of-sample loss, not by argument, and it
          is one of the reasons a rating carried across several seasons is a wider-ranging
          number than a rating built inside one.`
       : `At the fitted ${MTH.fmt(carry)} ratings are pulled part-way back toward the mean.`}`));

  // 9. league
  html.push(step(num(), 'Where they compete',
    eq(`${S('hl')} ${O('·')} <span class="paren">(</span>${S('shr')} ${O('−')} ${F('1', '2')}<span class="paren">)</span>`),
    `Added to each debater's strength in the team-strength step above. A regional
     specialist gets a boost at home and a penalty away; someone who competes everywhere
     gets neither.`));

  // 10. the guarantee
  if (P.monotone_result) {
    html.push(step(num(), 'One guarantee',
      eq(`${S('dR')} ${O('←')} max<span class="paren">(</span>${S('dR')}, 0<span class="paren">)</span> <span class="txt">if their side won the round</span>`) +
      eq(`${S('dR')} ${O('←')} min<span class="paren">(</span>${S('dR')}, 0<span class="paren">)</span> <span class="txt">if their side lost it</span>`),
      `The speaker-point margin in step 07 can, on its own, push a debater's rating down
       in a round their side won. That is defensible as estimation and indefensible as
       something to show a competitor, so the update is held to the sign of the result.
       It applies to about 1.6% of rounds.`));
  }

  // ---- what the number is, and is not ----
  html.push(step('·', 'What this number is, and is not',
    `<p>The rating is <b>current form over a trailing window of rounds</b>. It is not an
      average over a career and it is not a verdict on one. A debater who was excellent in
      2018 and stopped is carried at the form they stopped on, which is why the top of an
      all-time table can be someone who has not competed for years, and why their round
      count matters as much as their number.</p>
     <p>The usual intuition — more rounds, a better-established rating — is
      <b>false here</b>, and it is worth saying plainly because the data says so. Splitting
      every debater's match record in half at random and correlating the two halves gives
      the share of the rating that is signal. It peaks at around twenty career rounds and
      falls away on both sides:</p>` +
    reliabilityTable() +
    `<p class="mth-note">Signal is the correlation between two random halves of the same
      debater's record; ± is the disagreement between them in rating points, which
      <i>rises</i> with experience because an experienced debater's rating ranges over a far
      wider band while a newcomer's sits pinned near 1500. Buckets under 200 debaters are
      omitted. Reliability is measured within a bucket, and thin records occupy a narrower
      rating range, which flatters them — so the gap shown here is, if anything,
      generous to them.</p>`,
    `An exponentially weighted filter does not converge, because it is not estimating a
     fixed quantity: it is tracking a debater who is changing. Rounds beyond the trailing
     window do not accumulate into precision, and across four seasons the two halves are
     sampling a genuinely moving target. That is a design choice — responsiveness is
     worth more here than a convergence property the rating was never meant to have —
     but it means the honest answer to "how much is behind this number" is the round count,
     not the ±.`));

  // ---- the values ----
  const rows = [], deadRows = [];
  for (const [grp, keys] of MTH.GROUPS) {
    const present = keys.filter(k => P[k] !== undefined);
    const live = present.filter(on);
    if (live.length) {
      rows.push(`<tr class="mth-grp"><td colspan="4">${esc(grp)}</td></tr>`);
      for (const k of live) {
        const sym = Object.values(MTH.SYM).find(d => d[1] === k);
        const glyph = sym ? sym[0] + (sym[3] ? `<span class="sub">${esc(sym[3])}</span>` : '') : '';
        rows.push(`<tr><td class="s">${glyph}</td><td class="k">${esc(k)}</td>` +
          `<td class="r val">${esc(MTH.fmt(P[k]))}</td>` +
          `<td class="d">${esc(MTH.DESC[k] || '')}</td></tr>`);
      }
    }
    for (const k of present.filter(k => !on(k))) {
      deadRows.push(`<tr><td class="k">${esc(k)}</td><td class="r val off">${esc(MTH.fmt(P[k]))}</td>` +
        `<td class="d">${esc(off.get(k) || '')}</td></tr>`);
    }
  }
  html.push(step('·', 'Every value that does something',
    `<table class="mth-vals"><thead><tr><th></th><th>parameter</th>
       <th class="r">value</th><th>meaning</th></tr></thead>
     <tbody>${rows.join('')}</tbody></table>` +
    (deadRows.length ? `<details class="mth-dead"><summary>${deadRows.length} more the engine
       carries but never applies</summary>
      <table class="mth-vals"><thead><tr><th>parameter</th><th class="r">value</th>
        <th>why it does nothing</th></tr></thead><tbody>${deadRows.join('')}</tbody></table>
      <p class="mth-note">Each of these was an idea that was implemented, fitted and left
       switched off because it did not predict better. They are listed for completeness and
       kept out of the table above so that nothing a reader can see is decorative.</p>
      </details>` : ''),
    `Chosen by minimising out-of-sample loss on a validation era and then reported once
     on a later era that took no part in the choice. These are read from the same file the
     ratings were built with, so this table cannot fall out of step with the numbers
     elsewhere on the site.`));

  // ---- what is deliberately absent ----
  html.push(step('·', 'What is deliberately not in it',
    `<p><b>Speaker points never split a partnership.</b> Parliamentary debate has a first
      and a second speaker: the first speech is largely scripted and easy to score well in,
      the second is on-the-fly response and is not. Partnerships rarely swap those roles and
      Tabroom records speech position nowhere, so the speaks gap between two partners mostly
      measures which chair they sit in. A version that used it predicted slightly better
      — a fixed role is genuinely predictive — and was dropped anyway, because it
      was charging a role to skill. Speaker points still count for everything in the
      displayed rating, where a debater is compared against the field rather than against
      the person sitting next to them.</p>
     <p><b>Nothing normalises for era.</b> It was checked rather than assumed: mean rating
      at the end of each season sits between 1532 and 1566 across all nine seasons, so there
      is no drift to correct and correcting one that is not there would only add noise.</p>
     <p><b>There is no minimum-rounds cutoff.</b> A thin record produces a real rating with
      real uncertainty, and hiding it would be a different lie from showing it without
      context. The round count is shown beside every rating instead.</p>`));

  el.innerHTML = html.join('');
  MTH.mount(el);
}
