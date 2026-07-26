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
  hbar:   ['h̄', null, 'Mean of the two per-debater adjustments below — the home-league term, and the strength-of-schedule term when it is switched on.'],
  alpha:  ['α', 'partner_alpha', 'How much of a team\'s strength comes from its stronger member. At 0.5 a team is the flat average of its two debaters; above that, a strong debater is modelled as lifting a weak partner further than the mean implies.'],

  // --- the speaks estimator
  lam:    ['λ', null, 'How far a debater is pulled from their win-record rating toward what their speaker points imply. Large when the win record is thin, near zero once it is long.', 'i'],
  a:      ['a', 'speak_a', 'The ceiling on that pull. At 1.0 a debater with no win record at all would be carried entirely at their speaks-implied rating.'],
  gam:    ['γ', 'speak_gamma', 'Rating points per standard deviation of speaker score. Converts a z-score into the rating scale.'],
  ke:     ['κ', 'speak_ke', 'Rounds of win record at which speaker points hold half the weight they hold for a debutant.', 'e'],
  ks:     ['κ', 'speak_ks', 'Scored rounds needed before the speaks estimate is trusted at all — it stops one good score from moving a rating.', 's'],
  zbar:   ['z̄', null, "The debater's mean speaker score, standardised within the (event, judge) cell that produced each score. Standardising inside the judge is what removes both their personal scale and the three different point scales the league has used.", 'i'],
  ni:     ['n', null, 'Rounds this debater has already played.', 'i'],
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
  ['Context', ['home_league_adj', 'prior_kappa', 'sos_adj']],
  ['Guarantees', ['monotone_result']],
];

MTH.DESC = {
  k_init: 'Step size for a brand-new debater.',
  k_final: 'Step size once established.',
  k_tau: 'Rounds over which the step decays from the first to the second.',
  time_k: 'How fast the step grows with time away from competition.',
  time_cap: 'Ceiling on that growth.',
  side_adv: 'Rating points that being Government is worth.',
  panel_exp: 'How much panel size scales a round\'s weight.',
  elim_weight: 'Weight multiplier for elimination rounds.',
  field_exp: 'How much field size scales a round\'s weight.',
  motion_shrink: 'Shrinkage on the per-motion side lean, in pseudo-rounds. 0 switches the motion correction off.',
  judge_exp_weight: 'How much a panel\'s experience scales a round\'s weight.',
  judge_parli_weight: 'How much a judge\'s parli rounds count relative to their rounds in other formats.',
  partner_alpha: 'Weight on the stronger partner in team strength.',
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
  speak_max_games: 'If set, fuse only below this many rounds. 0 means no cutoff.',
  season_carry: 'Fraction of a rating above the mean kept across a season, for a new debater.',
  season_carry_end: 'What that becomes for a veteran. Negative means no ramp.',
  season_carry_tau: 'Rounds at which it is halfway there.',
  home_league_adj: 'Rating points for competing in a debater\'s own league.',
  prior_kappa: 'Shrinkage toward a debater\'s school mean, in pseudo-rounds. 0 switches the pooling off.',
  sos_adj: 'Correction for how strong a debater\'s opposition has been. 0 switches it off.',
  monotone_result: 'Never let a debater lose rating in a round their side won, or gain in one they lost.',
};

function buildMethodology() {
  const el = document.getElementById('p-methodology');
  const S = MTH.s, F = MTH.frac, U = MTH.sup, O = MTH.op;

  const step = (n, title, body, note) =>
    `<div class="mth-step"><h3><span class="n">${n}</span>${title}</h3>${body}` +
    (note ? `<p class="mth-note">${note}</p>` : '') + `</div>`;

  const eq = inner => `<div class="eq">${inner}</div>`;

  const html = [];

  html.push(`<p class="mth-lede">A debater's rating is a single number that answers one
    question: <b>if this debater met that one, who wins?</b> It is built only from results
    and speaker points, one round at a time, in the order the rounds were actually
    debated — the model never sees a round before forecasting it.
    Hover any symbol below for what it means and what it is currently set to.</p>`);

  // 1. forecast
  html.push(step('01', 'The forecast',
    eq(`${S('E')} ${O('=')} ${F('1',
        `1 ${O('+')} 10${U(`${F(`${S('Ro')} ${O('−')} ${S('Rg')} ${O('−')} ${S('s')}`, S('S400'))}`)}`)}`),
    `This is the ordinary logistic curve Elo has always used. Everything that follows
     is about getting the two team strengths right.`));

  // 2. team strength
  html.push(step('02', 'What a team is worth',
    eq(`${S('Rg')} ${O('=')} ${S('alpha')} ${S('Rhi')} ${O('+')} <span class="paren">(</span>1 ${O('−')} ${S('alpha')}<span class="paren">)</span> ${S('Rlo')} ${O('+')} ${S('hbar')}`),
    `Partnerships in parli rotate constantly, so ratings attach to people, not pairs.
     A team is a blend of its two debaters weighted toward the stronger one.`));

  // 3. displayed rating
  html.push(step('03', 'The rating you see',
    eq(`${S('Rhat')} ${O('=')} ${S('Ri')} ${O('+')} ${S('lam')} <span class="paren">(</span>${S('base')} ${O('+')} ${S('gam')} ${S('zbar')} ${O('−')} ${S('Ri')}<span class="paren">)</span>`) +
    eq(`${S('lam')} ${O('=')} ${S('a')} ${O('·')} ${F(S('ke'), `${S('ni')} ${O('+')} ${S('ke')}`)} ${O('·')} ${F(S('mi'), `${S('mi')} ${O('+')} ${S('ks')}`)}`),
    `Six rounds of win-loss is six bits. Six rounds of speaker points is far more, and
     they are awarded per debater rather than per team. So a second estimate is built
     from a debater's own scores and fused in, weighted by how thin their win record
     still is. This is what lifted split-half reliability for a thin record from 0.16
     to 0.36 — the raw number for a newcomer is close to noise.`));

  // 4. the update
  html.push(step('04', 'What a round changes',
    eq(`${S('dR')} ${O('=')} ${O('±')} ${S('Ki')} ${O('·')} ${S('w')} ${O('·')} <span class="paren">(</span>${S('ci')} <span class="paren">(</span>${S('T')} ${O('−')} ${S('Estar')}<span class="paren">)</span> ${O('+')} ${S('sig')}<span class="paren">)</span>`),
    `Positive for Government, negative for Opposition. The rating a debater earns is a
     function of results only — the speaks estimate above sharpens the forecast but is
     deliberately not charged to the record, because feeding it into the update as well
     double-counts it.`));

  // 5. step size
  html.push(step('05', 'How far a rating moves',
    eq(`${S('Ki')} ${O('=')} <span class="paren">[</span>${S('Kf')} ${O('+')} <span class="paren">(</span>${S('K0')} ${O('−')} ${S('Kf')}<span class="paren">)</span> e${U(`${O('−')}${S('ni')}${O('/')}${S('tau')}`)}<span class="paren">]</span> ${O('·')} min <span class="paren">(</span><span class="paren">(</span>1 ${O('+')} ${F(S('di'), '30')}<span class="paren">)</span>${U(S('tk'))}, ${S('tc')}<span class="paren">)</span>`),
    `Newcomers move fast and veterans move slowly, and anyone returning from a long gap
     moves faster again, because elapsed time makes a rating less trustworthy in a way
     that counting rounds cannot express.`));

  // 6. round weight
  html.push(step('06', 'How much a round counts',
    eq(`${S('w')} ${O('=')} ${S('b')}${U(S('p'))} ${O('·')} ${S('eps')}${U('[elim]')} ${O('·')} <span class="paren">(</span>${F(S('F'), '32')}<span class="paren">)</span>${U(S('f'))}`),
    `A round in a 90-team open field is stronger evidence than one in a six-team local,
     and a 3–0 is stronger evidence than a 1–0.`));

  // 7. target
  html.push(step('07', 'What the result is scored against',
    eq(`${S('T')} ${O('=')} <span class="paren">(</span>1 ${O('−')} ${S('mu')}<span class="paren">)</span> ${S('Sg')} ${O('+')} ${S('mu')} ${O('·')} σ<span class="paren">(</span>${S('zm')}<span class="paren">)</span>`) +
    eq(`${S('mu')} ${O('=')} ${S('mu0')} ${O('·')} ${F(S('ni'), `${S('ni')} ${O('+')} ${S('rho')}`)}`),
    `Speaker points say <i>how</i> a round was won, not just that it was. The blend fades
     in with experience because a newcomer's speaker points describe the judge's scale
     more than the debater.`));

  // 8. credit, and why speaker points are not used inside a partnership
  html.push(step('08', 'Who gets the credit',
    eq(`${S('ci')} ${O('=')} ${F('1', `1 ${O('+')} ${S('delta')} ${O('·')} max<span class="paren">(</span>0, ${S('Ri')} ${O('−')} ${S('Rj')}<span class="paren">)</span> ${O('/')} ${S('S400')}`)}`) +
    (P.partner_split
      ? eq(`${S('sig')} ${O('=')} ${S('beta')} <span class="paren">(</span>${S('zi')} ${O('−')} ${F(`${S('zi')} ${O('+')} ${S('zj')}`, '2')}<span class="paren">)</span>`)
      : ''),
    P.partner_split
      ? `Speaker points are used to settle who inside a partnership earned the result,
         equal and opposite across the pair.`
      : `A round played beside a much weaker partner is weak evidence about the stronger
         one, so their update is damped — symmetrically, since shielding only the losses
         would let strong debaters farm weak partners for free rating.
         <br><br>
         Nothing here splits a partnership by its members' speaker points, and that is
         deliberate. Parliamentary debate has a first and a second speaker: the first
         speech is largely scripted and easy to score well in, the second is on-the-fly
         response and is not. Partnerships rarely swap those roles and Tabroom records
         speech position nowhere, so the speaks gap between two partners mostly measures
         which chair they sit in. A version that used it predicted slightly better —
         a fixed role is genuinely predictive — and was dropped anyway, because it was
         charging a role to skill. Speaker points still count for everything in step 03,
         where a debater is compared against the field rather than against the person
         sitting next to them.`));

  // 9. seasons
  html.push(step('09', 'Between seasons',
    eq(`${S('Ri')} ${O('←')} ${S('base')} ${O('+')} <span class="paren">(</span>${S('Ri')} ${O('−')} ${S('base')}<span class="paren">)</span> ${O('·')} ${S('gs')}${U(S('g'))}`),
    `Debaters graduate, and everyone else improves over a summer. Ratings are pulled
     part-way back toward the mean at each season boundary — further for newcomers than
     for veterans, who are closer to their ceiling.`));

  // 10. league
  html.push(step('10', 'Where they compete',
    eq(`${S('hl')} ${O('·')} <span class="paren">(</span>${S('shr')} ${O('−')} ${F('1', '2')}<span class="paren">)</span>`),
    `Added to each debater's strength in step 02. A regional specialist gets a boost at
     home and a penalty away; someone who competes everywhere gets neither.`));

  // 11. the guarantee
  if (P.monotone_result) {
    html.push(step('11', 'One guarantee',
      eq(`${S('dR')} ${O('←')} max<span class="paren">(</span>${S('dR')}, 0<span class="paren">)</span> <span class="txt">if their side won the round</span>`) +
      eq(`${S('dR')} ${O('←')} min<span class="paren">(</span>${S('dR')}, 0<span class="paren">)</span> <span class="txt">if their side lost it</span>`),
      `The speaker-point margin and the partner split can both, on their own, push a
       debater's rating down in a round their side won. That is defensible as estimation
       and indefensible as something to show a competitor, so the update is held to the
       sign of the result. It applies to about 1.6% of rounds.`));
  }

  // ---- the values ----
  const rows = [];
  for (const [grp, keys] of MTH.GROUPS) {
    const live = keys.filter(k => P[k] !== undefined);
    if (!live.length) continue;
    rows.push(`<tr class="mth-grp"><td colspan="4">${esc(grp)}</td></tr>`);
    for (const k of live) {
      const v = P[k];
      const off = (v === 0 || v === false || v === -1);
      const sym = Object.values(MTH.SYM).find(d => d[1] === k);
      const glyph = sym ? sym[0] + (sym[3] ? `<span class="sub">${esc(sym[3])}</span>` : '') : '';
      rows.push(`<tr><td class="s">${glyph}</td><td class="k">${esc(k)}</td>` +
        `<td class="r val${off ? ' off' : ''}">${esc(MTH.fmt(v))}</td>` +
        `<td class="d">${esc(MTH.DESC[k] || '')}</td></tr>`);
    }
  }
  html.push(step('·', 'Every value, as currently fitted',
    `<table class="mth-vals"><thead><tr><th></th><th>parameter</th>
       <th class="r">value</th><th>meaning</th></tr></thead>
     <tbody>${rows.join('')}</tbody></table>`,
    `Chosen by minimising out-of-sample loss on a validation era and then reported once
     on a later era that took no part in the choice. Values shown greyed are switched
     off. These are read from the same file the ratings were built with, so this table
     cannot fall out of step with the numbers elsewhere on the site.`));

  el.innerHTML = html.join('');
  MTH.mount(el);
}
