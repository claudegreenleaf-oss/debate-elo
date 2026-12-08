/* The shipped prediction model, in the browser.
 *
 * This is a line-for-line port of `npdl_elo/predictor.py`. It is a port rather
 * than an approximation on purpose: `tools/predict_conformance.py` runs both on
 * a thousand real matchups and fails the build if any probability differs by
 * more than 1e-9, so a change to one that is not made to the other is caught
 * rather than quietly served.
 *
 * The model, written out in full:
 *
 *   x      = assemble(gov, opp, context)          39 features, order fixed
 *   z      = intercept + sum_i coef[i] * (x[i] - mean[i]) / scale[i]
 *   p_model = 1 / (1 + exp(-z))
 *   p_elo  = 1 / (1 + 10 ^ ((S_opp - S_gov - side_adv) / 400))
 *   w      = gate[bucket of the least-experienced debater's prior rounds]
 *   P(Gov) = w * p_model + (1 - w) * p_elo
 *
 * where S is the partnership's team strength: alpha on the stronger partner and
 * (1 - alpha) on the weaker, with alpha = params.partner_alpha.
 *
 * A debater is supplied as a snapshot object with the fields listed in
 * SNAPSHOT_FIELDS below, which is what `bundle.params.predictor` documents and
 * what `npdl_elo.predictor.PersonState.to_row` emits.
 *
 * Usage:
 *   const P = makePredictor(B.params.predictor);
 *   P.predict([govA, govB], [oppA, oppB], ctx);   // -> P(Government wins)
 */
(function (root) {
  'use strict';

  var BASE_RATING = 1500.0;
  var SCALE = 400.0;
  var FORM_WINDOW = 20;   // kept for documentation; the window is baked into the snapshot

  /* speak_sum / speak_n are CAUSAL z-scores: each ballot standardised against an
   * expanding window of that judge's earlier ballots, shrunk toward the event
   * and then the pool. That is a different scale from the engine's own
   * load_speaks, and a row built from the wrong one evaluates fine and is
   * quietly wrong. See docs/MODELING.md section 1c. */
  var SNAPSHOT_FIELDS = ['rating', 'peak', 'rounds', 'wins', 'form_wins', 'form_n',
    'speak_sum', 'speak_n', 'gov_rounds', 'gov_wins', 'move_sum', 'move_n',
    'opp_rating_sum', 'margin_sum', 'first_day', 'last_day', 'seasons', 'last_season'];

  var FEATURES = ['elo_diff', 'elo_mean', 'gap_gov', 'gap_opp', 'exp_gov', 'exp_opp',
    'exp_diff', 'form_gov', 'form_opp', 'form_diff', 'speaks_gov', 'speaks_opp',
    'speaks_diff', 'rust_gov', 'rust_opp', 'school_diff', 'side_edge_gov',
    'side_edge_opp', 'offpeak_gov', 'offpeak_opp', 'vol_gov', 'vol_opp',
    'career_gov', 'career_opp', 'seasons_gov', 'seasons_opp', 'sos_gov', 'sos_opp',
    'sos_diff', 'mov_gov', 'mov_opp', 'mov_diff', 'same_school', 'is_elim',
    'log_ballots', 'log_field', 'round_seq', 'is_novice', 'is_jv'];

  function fromRow(row) {
    var s = {};
    for (var i = 0; i < SNAPSHOT_FIELDS.length; i++) s[SNAPSHOT_FIELDS[i]] = row[i];
    return s;
  }

  function mean(xs) {
    if (!xs.length) return 0.0;
    var t = 0.0;
    for (var i = 0; i < xs.length; i++) t += xs[i];
    return t / xs.length;
  }

  function teamStrength(ratings, alpha) {
    if (ratings.length === 2) {
      var a = ratings[0], b = ratings[1];
      return a >= b ? alpha * a + (1 - alpha) * b : alpha * b + (1 - alpha) * a;
    }
    if (ratings.length === 1) return ratings[0];
    return mean(ratings);
  }

  function expected(rGov, rOpp, sideAdv) {
    var d = (rOpp - rGov - sideAdv) / SCALE;
    if (d >= 300.0) return 0.0;
    if (d <= -300.0) return 1.0;
    return 1.0 / (1.0 + Math.pow(10.0, d));
  }

  /* The feature vector, in FEATURES order. Mirrors `predictor.assemble`. */
  function assemble(gov, opp, ctx, partnerAlpha) {
    if (!gov.length || !opp.length) throw new Error('both teams need at least one debater');

    var tGov = teamStrength(gov.map(function (s) { return s.rating; }), partnerAlpha);
    var tOpp = teamStrength(opp.map(function (s) { return s.rating; }), partnerAlpha);

    function gap(team) {
      var rs = team.map(function (s) { return s.rating; });
      return (Math.max.apply(null, rs) - Math.min.apply(null, rs)) / 100.0;
    }
    function expOf(team) {
      return Math.log1p(Math.min.apply(null, team.map(function (s) { return s.rounds; })));
    }
    function formOf(team) {
      return mean(team.map(function (s) {
        return s.form_n ? s.form_wins / s.form_n - 0.5 : 0.0;
      }));
    }
    function speaksOf(team) {
      return mean(team.map(function (s) { return s.speak_n ? s.speak_sum / s.speak_n : 0.0; }));
    }
    function rustOf(team) {
      return mean(team.map(function (s) {
        return s.rounds ? Math.log1p(Math.max(0, ctx.day - s.last_day)) : 0.0;
      }));
    }
    function sideEdge(team, isGov) {
      return mean(team.map(function (s) {
        if (s.rounds < 5 || s.gov_rounds < 2 || s.rounds - s.gov_rounds < 2) return 0.0;
        var overall = s.wins / s.rounds;
        var onSide = isGov ? s.gov_wins / s.gov_rounds
          : (s.wins - s.gov_wins) / (s.rounds - s.gov_rounds);
        return onSide - overall;
      }));
    }
    function offpeak(team) {
      return mean(team.map(function (s) { return Math.max(0.0, s.peak - s.rating) / 100.0; }));
    }
    function vol(team) {
      return mean(team.map(function (s) { return s.move_n ? s.move_sum / s.move_n / 100.0 : 0.0; }));
    }
    function career(team) {
      return mean(team.map(function (s) {
        return s.rounds ? Math.log1p(Math.max(0, ctx.day - s.first_day)) : 0.0;
      }));
    }
    function seasonsOf(team) {
      return mean(team.map(function (s) { return s.seasons; }));
    }
    function sosOf(team) {
      return mean(team.map(function (s) {
        return s.rounds ? (s.opp_rating_sum / s.rounds - BASE_RATING) / 100.0 : 0.0;
      }));
    }
    function movOf(team) {
      return mean(team.map(function (s) { return s.rounds ? s.margin_sum / s.rounds : 0.0; }));
    }

    var expGov = expOf(gov), expOpp = expOf(opp);
    var formGov = formOf(gov), formOpp = formOf(opp);
    var spGov = speaksOf(gov), spOpp = speaksOf(opp);
    var sosGov = sosOf(gov), sosOpp = sosOf(opp);
    var movGov = movOf(gov), movOpp = movOf(opp);

    return [
      (tGov - tOpp) / 100.0,
      ((tGov + tOpp) / 2.0 - BASE_RATING) / 100.0,
      gap(gov), gap(opp),
      expGov, expOpp, expGov - expOpp,
      formGov, formOpp, formGov - formOpp,
      spGov, spOpp, spGov - spOpp,
      rustOf(gov), rustOf(opp),
      (ctx.school_elo_gov - ctx.school_elo_opp) / 100.0,
      sideEdge(gov, true), sideEdge(opp, false),
      offpeak(gov), offpeak(opp),
      vol(gov), vol(opp),
      career(gov), career(opp),
      seasonsOf(gov), seasonsOf(opp),
      sosGov, sosOpp, sosGov - sosOpp,
      movGov, movOpp, movGov - movOpp,
      (ctx.school_gov && ctx.school_gov === ctx.school_opp) ? 1.0 : 0.0,
      ctx.is_elim ? 1.0 : 0.0,
      Math.log(Math.max(1, ctx.n_ballots)),
      Math.log1p(Math.max(0, ctx.field_size)),
      Math.log1p(Math.max(0, ctx.round_seq)),
      ctx.division === 'novice' ? 1.0 : 0.0,
      ctx.division === 'jv' ? 1.0 : 0.0
    ];
  }

  function makePredictor(p) {
    if (!p || !p.coef) throw new Error('predictor parameters are missing');
    if (p.features && p.features.length !== p.coef.length) {
      throw new Error('predictor parameters name ' + p.features.length +
        ' features for ' + p.coef.length + ' coefficients');
    }

    var cols = p.columns;
    if (!cols) {
      cols = [];
      for (var k = 0; k < p.coef.length; k++) cols.push(k);
    }
    if (cols.length !== p.coef.length) {
      throw new Error(cols.length + ' columns for ' + p.coef.length + ' coefficients');
    }

    /* `x` is always the full FEATURES vector; the model picks the subset it was
     * fitted on. The shipped model uses ten of the thirty-nine. */
    function score(x) {
      if (x.length !== FEATURES.length) {
        throw new Error('expected ' + FEATURES.length + ' features, got ' + x.length);
      }
      var z = p.intercept;
      for (var i = 0; i < cols.length; i++) {
        z += p.coef[i] * (x[cols[i]] - p.mean[i]) / p.scale[i];
      }
      return 1.0 / (1.0 + Math.exp(-Math.max(-40.0, Math.min(40.0, z))));
    }

    function gateWeight(minRounds) {
      for (var i = 0; i < p.gate_edges.length; i++) {
        if (minRounds < p.gate_edges[i]) return p.gate[i];
      }
      return p.gate[p.gate_edges.length];
    }

    function blend(pModel, pElo, minRounds) {
      var w = gateWeight(minRounds);
      return w * pModel + (1 - w) * pElo;
    }

    function predict(gov, opp, ctx) {
      var x = assemble(gov, opp, ctx, p.partner_alpha);
      var pModel = score(x);
      var pElo = expected(
        teamStrength(gov.map(function (s) { return s.rating; }), p.partner_alpha),
        teamStrength(opp.map(function (s) { return s.rating; }), p.partner_alpha),
        p.side_adv);
      var minRounds = Math.min.apply(null,
        gov.concat(opp).map(function (s) { return s.rounds; }));
      return blend(pModel, pElo, minRounds);
    }

    return {
      params: p, score: score, gateWeight: gateWeight, blend: blend,
      predict: predict, assemble: function (g, o, c) { return assemble(g, o, c, p.partner_alpha); }
    };
  }

  var API = {
    FEATURES: FEATURES, SNAPSHOT_FIELDS: SNAPSHOT_FIELDS, FORM_WINDOW: FORM_WINDOW,
    BASE_RATING: BASE_RATING, SCALE: SCALE,
    fromRow: fromRow, teamStrength: teamStrength, expected: expected,
    assemble: assemble, makePredictor: makePredictor
  };

  if (typeof module !== 'undefined' && module.exports) module.exports = API;
  else root.Predict = API;
})(typeof self !== 'undefined' ? self : this);
