/* NPDLSearch — the search the engine actually measured, running on the page.

   The site shipped `B.search` in bundle-core.js and never read it: the palette
   used its own indexOf scan over `d.name.toLowerCase()`, which is why "Doran
   Katie" returned nothing at all while "Katie Doran" returned one row.
   reports/search_eval.json measures that gap on 11,220 generated queries —
   reversed names recall@1 0.23% -> 39.9%, nicknames 27.0% -> 59.5% — and this
   file is what puts the measured side of it in front of a reader.

   It is a port of two halves, and they come from different places:

     DATA    npdl_elo/search.py — fold(), short(), aliases(), acronyms(),
             NICKNAMES, BASE/SPAN. `search.compact()` ships only what is not
             derivable (prominence, the nickname table, the fold punctuation
             map), so every folded string, every alias form and all of the
             context is rebuilt here at load. That rebuild is the bulk of the
             index cost; see ensureIndex.
     SCORER  tools/search_eval.py:46-93 — hit_score, seq_score, score_entity.
             NOT tools/page/app.js's scorer, which is a different scale
             entirely (hitScore 700-1000 against this one's ~100, context at
             -260 against a flat 12.0). Prominence is a 12-point tiebreaker
             fitted against the 100-point scale (HANDOFF §3: a 140-360 span cut
             exact-name recall@1 from 84.3% to 56.2%), so it only means what it
             was measured to mean on top of these numbers.

   What DOES come from tools/page/app.js, verbatim in shape, is the machinery
   that makes it survivable on a keystroke — its own comment records that
   scoring 32,000 entities per keystroke took ~15 ms in node and several times
   that in a browser:

     BIGRAMS  packed-integer bigram -> entry ids. A string containing the query
              as a substring contains every one of the query's bigrams, so the
              shortest posting list is a sound superset of the substring hits.
     MASK     the 28-bit set of characters each entity uses. A subsequence
              match needs every query character present, so one AND rejects
              almost everything before the tier that cannot be indexed.
     CAP/floor  "an" matches 13,191 entities and shows 28 of them; once the
              list runs past 8x the limit it is trimmed and the trim score
              rejects everything below it for one comparison.

   Deliberate deviations from the measured configuration, each with its reason:

     * teams and rounds are not indexed. find()'s contract is four kinds and
       the palette renders anything else as a judge row (index.dc.html:4980),
       so `B.search.codes` and `B.search.rounds` — 1.17 MB raw of the 1.79 MB
       B.search — have no surface here to land on.
     * the season fan-out is left out of context. The engine puts every season
       a debater competed in into ctx as a bare year; a context hit scores a
       flat 12.0, so "2023" would return 48 entities all tied at 12.0, and
       indexing it cost 19,256 x ~20 characters for that.
     * judges carry no context. The engine gives them the names of up to six
       tournaments they sat at; `B.judge_hist` is a per-season count vector,
       so those names are the one context field the bundle cannot rebuild.
     * no phonetic tier fires while anything else matched. Misspellings are
       measured in reports/search_smart.json against a STANDALONE ranker
       ordered by `prom - |len difference|`, with the string score never
       consulted — fusing that into this scorer is a different experiment, and
       inventing a score for it would collide with the 100-point scale the
       prominence tiebreaker was fitted against. It runs only when the measured
       engine would have returned nothing at all, where it cannot reorder
       anything.
*/
(function () {
  'use strict';

  var LIM = 48;               // what find() caches and what the reservation fills
  var MEMO_MAX = 12;          // index.dc.html:2360 cleared wholesale at 12; same here

  /* ---------------- folding ----------------
     HANDOFF §6: the query and the indexed text go through the IDENTICAL
     function. A fold on one side only silently stops exact matching, which is
     how the debater stored with U+00B4 for an apostrophe became unfindable.
     The punctuation map is read from the bundle rather than written out here
     so the page's folder and the engine's cannot drift apart. */
  var PUNCT_RE = null, PUNCT_MAP = null;
  var FALLBACK_PUNCT = { '’': "'", '‘': "'", '´': "'", '`': "'",
                         'ʼ': "'", '–': '-', '—': '-', '−': '-',
                         ' ': ' ' };
  function foldInit(B) {
    var p = (B && B.search && B.search.fold && B.search.fold.punct) || null;
    PUNCT_MAP = {};
    if (p) { for (var hex in p) PUNCT_MAP[String.fromCharCode(parseInt(hex, 16))] = p[hex]; }
    else { for (var c in FALLBACK_PUNCT) PUNCT_MAP[c] = FALLBACK_PUNCT[c]; }
    var cls = '';
    for (var ch in PUNCT_MAP) cls += '\\u' + ('000' + ch.charCodeAt(0).toString(16)).slice(-4);
    PUNCT_RE = new RegExp('[' + cls + ']', 'g');
  }
  var MARKS = /\p{M}/gu, KEEP = /[^a-z0-9'\- ]+/g, WS = /\s+/g;
  function fold(s) {
    if (!s) return '';
    s = String(s);
    if (PUNCT_RE) s = s.replace(PUNCT_RE, function (c) { return PUNCT_MAP[c]; });
    // Order is load-bearing and matches search.py:66-81 exactly: punctuation
    // map, NFKD, drop combining marks, lowercase, strip, collapse. Note the
    // apostrophe and the hyphen SURVIVE — "menlo-atherton" stays hyphenated.
    s = s.normalize('NFKD').replace(MARKS, '').toLowerCase();
    return s.replace(KEEP, ' ').replace(WS, ' ').trim();
  }
  // The trailing " (School)" that debater_ratings.name carries, on 14,330 of
  // 19,256 rows. Folding the raw name instead makes a school name score as
  // though it were part of a person's name. Schools are the exception: the
  // engine does not apply this to them.
  var SUFFIX = /\s*\([^)]*\)\s*$/;
  function short(s) { return String(s == null ? '' : s).replace(SUFFIX, '').trim(); }

  /* ---------------- alias forms ----------------
     The whole reversed-name and nickname gain lives here. 74,245 of the
     engine's 74,245 alias forms are derivable from the folded name plus the
     64-entry nickname table, which is why only the table ships. */
  var NICK = null, REV = null;
  function nickInit(B) {
    var src = (B && B.search && B.search.nicknames) || {};
    NICK = {}; REV = {};
    for (var full in src) {
      var forms = src[full];
      NICK[full] = forms;
      for (var i = 0; i < forms.length; i++) {
        (REV[forms[i]] || (REV[forms[i]] = [])).push(full);
      }
    }
    for (var k in REV) REV[k].sort();
  }
  function aliases(f) {
    var parts = f ? f.split(' ') : [];
    if (!parts.length || !parts[0]) return [];
    var first = parts[0], last = parts[parts.length - 1], tail = parts.slice(1);
    var out = Object.create(null), i;
    var nn = NICK[first]; if (nn) for (i = 0; i < nn.length; i++) out[[nn[i]].concat(tail).join(' ')] = 1;
    var rv = REV[first]; if (rv) for (i = 0; i < rv.length; i++) out[[rv[i]].concat(tail).join(' ')] = 1;
    if (parts.length > 1) {
      out[last] = 1;                       // "doran"
      out[last + ' ' + first] = 1;         // "doran katie" — 0.23% -> 39.9% on its own
      out[first.charAt(0) + ' ' + last] = 1;
      // The forename alone, gated at four characters so "al", "jo" and "ed" do
      // not become entity magnets.
      if (first.length >= 4) out[first] = 1;
    }
    delete out[f];
    return Object.keys(out).sort();
  }

  /* ---------------- tournament initialisms ----------------
     "MLK" is how everyone refers to the James Logan Martin Luther King Jr
     Invitational and it appears nowhere in that string. The noise list is NOT
     in the bundle payload — it is hand-carried from search.py:124-126, and
     without it "mlk" stops resolving. */
  var NOISE = (function () {
    var w = ('invitational tournament tourney classic memorial championship ' +
      'championships open of the and jr sr high school hs debate parli ' +
      'parliamentary annual season fall spring winter round robin varsity novice').split(' ');
    var s = Object.create(null);
    for (var i = 0; i < w.length; i++) s[w[i]] = 1;
    return s;
  })();
  function acronyms(f) {
    var all = f ? f.split(' ') : [], words = [], i, k;
    for (i = 0; i < all.length; i++) if (all[i].length > 1 && !NOISE[all[i]]) words.push(all[i]);
    var out = Object.create(null);
    for (var width = 2; width <= 4; width++) {
      for (i = 0; i + width <= words.length; i++) {
        var a = '';
        for (k = i; k < i + width; k++) a += words[k].charAt(0);
        out[a] = 1;
      }
    }
    if (words.length >= 2 && words.length <= 4) {
      var b = '';
      for (i = 0; i < words.length; i++) b += words[i].charAt(0);
      out[b] = 1;
    }
    var res = [];
    for (var key in out) if (key.length >= 2) res.push(key);
    return res.sort();
  }

  /* ---------------- the scorer (tools/search_eval.py:46-93) ----------------
     Every constant here is the measured one. hit_score goes NEGATIVE once the
     match lands past roughly character 24 — hit_score(25,20) = -3.0 — so such
     an entity fails the `best > 0` test and is dropped unless the query is
     also in its context. That is behaviour, not a bug. */
  function hitScore(pos, len) { return 100 - pos * 4 - len * 0.15; }
  function seqScore(q, s) {
    var i = 0, gaps = 0, last = -1, n = q.length;
    for (var c = 0; c < n; c++) {
      var j = s.indexOf(q.charAt(c), i);
      if (j < 0) return 0;
      if (last >= 0 && j > last + 1) gaps++;
      last = j; i = j + 1;
    }
    var v = 40 - gaps * 3 - s.length * 0.1;
    return v > 1 ? v : 1;                 // the floor: ANY subsequence match is > 0
  }

  // Scratch for "did this component already match as a substring?", so the two
  // passes below cost one indexOf per component rather than two.
  var POS = new Int32Array(512);
  /* score_entity's `best`: the best of the whole folded name, each name part at
     -4, and each alias form at -6, where each is a substring hit if it has one
     and a subsequence score if it does not.

     The substring pass runs first for every component and the subsequence pass
     is skipped when it can no longer win — seq_score tops out at 40 for the
     whole name, 36 for a part and 34 for an alias. That is an exact shortcut,
     not an approximation, and it is what keeps the common case (a real name
     typed properly, scoring 95-99) off the subsequence path entirely. */
  var SUB_BEST = 0;        // was the winning evidence contiguous? read by searchAll
  function bestScore(e, q) {
    var f = e.f, parts = e.p, aka = e.a, np = parts.length, na = aka.length;
    var best = 0, v, j, k;
    if (np + na > POS.length) POS = new Int32Array(np + na + 64);
    var pf = f.indexOf(q);
    if (pf >= 0) { v = hitScore(pf, f.length); if (v > best) best = v; }
    for (k = 0; k < np; k++) {
      j = parts[k].indexOf(q); POS[k] = j;
      if (j >= 0) { v = hitScore(j, parts[k].length) - 4; if (v > best) best = v; }
    }
    for (k = 0; k < na; k++) {
      j = aka[k].indexOf(q); POS[np + k] = j;
      if (j >= 0) { v = hitScore(j, aka[k].length) - 6; if (v > best) best = v; }
    }
    SUB_BEST = best;
    if (best < 40) {
      if (pf < 0) { v = seqScore(q, f); if (v > best) best = v; }
      if (best < 36) for (k = 0; k < np; k++) if (POS[k] < 0) {
        v = seqScore(q, parts[k]) - 4; if (v > best) best = v;
      }
      if (best < 34) for (k = 0; k < na; k++) if (POS[np + k] < 0) {
        v = seqScore(q, aka[k]) - 6; if (v > best) best = v;
      }
    }
    return best;
  }

  /* ---------------- the index ---------------- */
  var SEARCH = [];
  var BIGRAMS = null, MASK = null, SEEN = null, PROM = null, PHON = null, GEN = 0;
  var STATS = null, TABLES = null, SCHEDULED = false;

  function charBit(code) {
    if (code >= 97 && code <= 122) return 1 << (code - 97);
    if (code >= 48 && code <= 57) return 1 << 26;
    return 1 << 27;
  }
  function maskOf(s) {
    var m = 0;
    for (var i = 0; i < s.length; i++) m |= charBit(s.charCodeAt(i));
    return m;
  }

  /* ---------------- phonetics (tools/page/app.js:177-254, verbatim) ----------------
     Metaphone (Philips 1990) plus a bounded Damerau-Levenshtein, so a name
     heard right and spelled wrong still finds its owner. Only reached when the
     measured engine would have returned an empty list. */
  function VOWEL(c) { return c === 'A' || c === 'E' || c === 'I' || c === 'O' || c === 'U'; }
  function metaphone(word) {
    var w = String(word || '').toUpperCase().replace(/[^A-Z]/g, '');
    if (!w) return '';
    if (/^(AE|GN|KN|PN|WR)/.test(w)) w = w.slice(1);
    else if (w[0] === 'X') w = 'S' + w.slice(1);
    else if (w.indexOf('WH') === 0) w = 'W' + w.slice(2);
    var out = '';
    for (var i = 0; i < w.length; i++) {
      var c = w[i], prev = w[i - 1] || '', next = w[i + 1] || '', after = w[i + 2] || '';
      if (c === prev && c !== 'C') continue;
      if (VOWEL(c)) { if (i === 0) out += c; continue; }
      switch (c) {
        case 'B': if (!(i === w.length - 1 && prev === 'M')) out += 'B'; break;
        case 'C':
          if (next === 'I' && after === 'A') out += 'X';
          else if (next === 'H') { out += prev === 'S' ? 'K' : 'X'; i++; }
          else if (next === 'I' || next === 'E' || next === 'Y') { if (prev !== 'S') out += 'S'; }
          else out += 'K';
          break;
        case 'D':
          if (next === 'G' && (after === 'E' || after === 'Y' || after === 'I')) { out += 'J'; i++; }
          else out += 'T';
          break;
        case 'G':
          if (next === 'H') { if (i + 2 >= w.length || VOWEL(after)) { out += 'K'; i++; } }
          else if (next === 'N') break;
          else if (next === 'I' || next === 'E' || next === 'Y') out += 'J';
          else out += 'K';
          break;
        case 'H':
          if (VOWEL(prev) && !VOWEL(next)) break;
          if ('CSPTG'.indexOf(prev) >= 0) break;
          out += 'H'; break;
        case 'K': if (prev !== 'C') out += 'K'; break;
        case 'P': if (next === 'H') { out += 'F'; i++; } else out += 'P'; break;
        case 'Q': out += 'K'; break;
        case 'S':
          if (next === 'I' && (after === 'O' || after === 'A')) out += 'X';
          else if (next === 'H') { out += 'X'; i++; }
          else out += 'S';
          break;
        case 'T':
          if (next === 'I' && (after === 'O' || after === 'A')) out += 'X';
          else if (next === 'H') { out += '0'; i++; }
          else if (!(next === 'C' && after === 'H')) out += 'T';
          break;
        case 'V': out += 'F'; break;
        case 'W': case 'Y': if (VOWEL(next)) out += c; break;
        case 'X': out += 'KS'; break;
        case 'Z': out += 'S'; break;
        default: out += c;
      }
    }
    return out;
  }
  function editDistance(a, b, max) {
    var n = a.length, m = b.length;
    if (Math.abs(n - m) > max) return max + 1;
    var prev2 = null, prev = new Array(m + 1), cur = new Array(m + 1), j;
    for (j = 0; j <= m; j++) prev[j] = j;
    for (var i = 1; i <= n; i++) {
      cur[0] = i;
      var best = cur[0];
      for (j = 1; j <= m; j++) {
        var cost = a.charCodeAt(i - 1) === b.charCodeAt(j - 1) ? 0 : 1;
        var v = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost);
        if (i > 1 && j > 1 && a[i - 1] === b[j - 2] && a[i - 2] === b[j - 1])
          v = Math.min(v, prev2[j - 2] + 1);
        cur[j] = v;
        if (v < best) best = v;
      }
      if (best > max) return max + 1;
      prev2 = prev; prev = cur; cur = new Array(m + 1);
    }
    return prev[m];
  }

  /* ---------------- building the entries ----------------
     Everything except `prom` is derived here, because `search.compact()` ships
     only what is not derivable. That derivation — 19,256 folds, ~140,000 alias
     forms and the context strings — is most of the build cost. */
  function entry(kind, o, foldStr, akaArr, ctxStr, prom) {
    if (!foldStr) return;
    SEARCH.push({ k: kind, o: o, f: foldStr, p: foldStr.split(' '),
                  a: akaArr, c: ctxStr, m: prom });
  }

  function promLookup(B) {
    var src = (B && B.search && B.search.prom) || {};
    var shape = (B && B.search && B.search.prom_shape) || null;
    var base = (shape && shape.base) || { debater: 300, school: 80, tournament: 40, judge: 12 };
    var maps = {};
    for (var kind in src) {
      var s = src[kind], m = new Map();
      for (var i = 0; i < s.ref.length; i++) m.set(s.ref[i], s.prom[i]);
      maps[kind] = m;
    }
    // The prom tables are built pre-scope, so they carry refs the bundle has no
    // row for (6,320 debaters, 4,805 judges, one literal null judge ref) and
    // miss one school outright — schools are keyed by the RAW school string,
    // 1,380 of which collapse to 1,190 table rows. A miss must fall back to the
    // kind's BASE: undefined into a Float64Array is NaN, every NaN comparison
    // is false, and the row would vanish from the results with no error.
    return function (kind, ref) {
      var m = maps[kind];
      var v = m ? m.get(ref) : undefined;
      return v === undefined ? base[kind] : v;
    };
  }

  function buildEntries(T) {
    var B = T.B, promOf = promLookup(B), i, k;

    // Partner names, for the context field. The engine uses the RAW names,
    // still carrying their " (School)" suffix.
    var byId = new Map(), partners = new Map();
    for (i = 0; i < T.debaters.length; i++) byId.set(T.debaters[i].person_id, T.debaters[i]);
    var teams = (B && B.teams) || null;
    if (teams) {
      var TF = {}, tf = teams.fields;
      for (i = 0; i < tf.length; i++) TF[tf[i]] = i;
      var ia = TF.person_a, ib = TF.person_b;
      for (i = 0; i < teams.rows.length; i++) {
        var r = teams.rows[i], a = byId.get(r[ia]), b = byId.get(r[ib]);
        if (!a || !b) continue;
        var la = partners.get(r[ia]); if (!la) partners.set(r[ia], la = []);
        var lb = partners.get(r[ib]); if (!lb) partners.set(r[ib], lb = []);
        la.push(b.name); lb.push(a.name);
      }
    }
    var titleLabel = {};
    var titles = (B && B.titles) || [];
    for (i = 0; i < titles.length; i++) titleLabel[titles[i][0]] = titles[i][1];

    // Emission order is build()'s own — debaters, schools, tournaments, judges
    // — because equal scores are broken by index, and the engine's index order
    // is what reports/search_eval.json measured.
    for (i = 0; i < T.debaters.length; i++) {
      var d = T.debaters[i];
      var f = fold(short(d.name));
      var bits = [d.school || ''];
      var ps = partners.get(d.person_id);
      if (ps && ps.length) { ps.sort(); bits = bits.concat(ps.slice(0, 6)); }
      if (d.title) { bits.push(d.title); if (titleLabel[d.title]) bits.push(titleLabel[d.title]); }
      if (d.region) bits.push(d.region);
      if (d.best_break) bits.push(d.best_break);
      if (d.divisions) bits.push(String(d.divisions).replace(/,/g, ' '));
      entry('Debater', d, f, aliases(f), fold(bits.join(' ')),
            promOf('debater', d.person_id));
    }
    // Schools carry no alias and no context at all, in the engine and here.
    for (i = 0; i < T.schools.length; i++) {
      var s0 = T.schools[i];
      entry('School', s0, fold(s0.school), [], '', promOf('school', s0.school));
    }
    for (i = 0; i < T.tournaments.length; i++) {
      var t = T.tournaments[i];
      var tf2 = fold(short(t.name));
      var tb = [t.state || ''];
      if (t.season) tb.push(String(t.season), t.season + '-' + String(t.season + 1).slice(2));
      entry('Tournament', t, tf2, acronyms(tf2), fold(tb.join(' ')),
            promOf('tournament', t.tourn_id));
    }
    for (i = 0; i < T.judges.length; i++) {
      var j = T.judges[i];
      var jf = fold(short(j.name));
      entry('Judge', j, jf, aliases(jf), '', promOf('judge', j.judge_id));
    }
  }

  function buildStructures() {
    var n = SEARCH.length, i, k;
    BIGRAMS = new Map(); MASK = new Int32Array(n); PHON = new Map();
    SEEN = new Int32Array(n); PROM = new Float64Array(n);
    var keys = 0, postings = 0, forms = 0, chars = 0;
    for (i = 0; i < n; i++) {
      var e = SEARCH[i];
      // Name, alias forms and context joined by NULs, which no query can hold:
      // walking one string means "is the last id pushed already i?" keeps each
      // posting list free of duplicates, and no bigram straddles a boundary.
      // The alias forms MUST be in here. shortlist() offers candidates from one
      // posting list, so an alias that is scored but not indexed is unreachable
      // — "doran katie" would still return nothing while the code looked right.
      var s = e.a.length ? e.f + '\u0000' + e.a.join('\u0000') + '\u0000' + e.c
                         : e.f + '\u0000' + e.c;
      chars += s.length; forms += e.a.length;
      for (var j = 0; j + 1 < s.length; j++) {
        // Numeric keys: building a million two-character strings here cost three
        // times as much as packing the pair into one integer.
        var key = s.charCodeAt(j) * 65536 + s.charCodeAt(j + 1);
        var arr = BIGRAMS.get(key);
        if (!arr) { BIGRAMS.set(key, [i]); keys++; postings++; }
        else if (arr[arr.length - 1] !== i) { arr.push(i); postings++; }
      }
      // The mask covers the name and the alias forms and NOT the context: the
      // subsequence tier never reads context (score_entity tests it with a
      // plain substring, which the bigram tier already covers), so including it
      // would only admit candidates the scorer then throws away.
      var m = maskOf(e.f);
      for (k = 0; k < e.a.length; k++) m |= maskOf(e.a[k]);
      MASK[i] = m;
      PROM[i] = e.m;
      // Short codes collide hopelessly — "Lee" and "Liu" are both just L — so
      // only name parts with three or more sounds get a phonetic entry.
      for (k = 0; k < e.p.length; k++) {
        var code = metaphone(e.p[k]);
        if (code.length < 3) continue;
        var a2 = PHON.get(code);
        if (!a2) PHON.set(code, [i]); else if (a2[a2.length - 1] !== i) a2.push(i);
      }
    }
    STATS = { entities: n, bigram_keys: keys, postings: postings,
              alias_forms: forms, indexed_chars: chars, phon_keys: PHON.size };
  }

  function ensureIndex(tables) {
    if (SEARCH.length) return true;         // idempotent: app.js:289
    var T = tables || TABLES;
    if (!T) return false;
    var t0 = (typeof performance !== 'undefined' ? performance.now() : Date.now());
    foldInit(T.B); nickInit(T.B);
    buildEntries(T);
    var t1 = (typeof performance !== 'undefined' ? performance.now() : Date.now());
    buildStructures();
    var t2 = (typeof performance !== 'undefined' ? performance.now() : Date.now());
    STATS.entries_ms = t1 - t0;
    STATS.structures_ms = t2 - t1;
    STATS.total_ms = t2 - t0;
    return true;
  }

  /* ---------------- the query ---------------- */
  function shortlist(q) {
    var best = null;
    for (var i = 0; i + 1 < q.length; i++) {
      var a = BIGRAMS.get(q.charCodeAt(i) * 65536 + q.charCodeAt(i + 1));
      if (!a) return null;                  // a pair nobody has — no substring match
      if (!best || a.length < best.length) best = a;
    }
    return best;
  }

  // The subsequence tier's ceiling: seq_score maxes at 40 and the largest
  // prominence in the corpus is a debater's. Below this the tier cannot place
  // anything in the top `limit`, which is the only reason it is ever skipped —
  // app.js gates it on the result COUNT instead, and that would drop a
  // subsequence-matched debater (~301 with prominence) that legitimately
  // outranks a substring-matched school (~185).
  var SEQ_CEILING = 40 + 312;

  /* ---------------- how the three kinds of evidence are ordered ----------------
     The measured configuration is TIER_SUB = TIER_CTX = 0: one flat scale, on
     which a bare subsequence hit collects the full kind bonus (a debater's
     prominence is 303-311) while a substring hit in another kind carries only
     its own (a school's is 83-91). That is internally consistent for the
     evaluation, which samples targets per kind and only ever asks where the
     intended entity landed, and visibly wrong on the page: "menlo" answered
     with "Malena Bloom" — m,a,l,e,n,a,b,l,o,o,m contains m-e-n-l-o in order —
     above the school itself, and "mlk" never reached the tournament whose
     initialism it is.

     The cause is a scale mismatch that neither half of the port owns.
     tools/search_eval.py's string score spans ~100 with a 59-point gap between
     the best substring hit and the best subsequence one; search.py's BASE
     spans 288 from debater to judge, because it was lifted unchanged from
     tools/page/app.js, whose own string score spans ~800 and swamps it. Put
     the 100-point scorer under the 288-point kind prior and kind decides every
     cross-kind query.

     So the two constants below rank the evidence before the score does:
     a contiguous substring beats an exact context hit, which beats letters
     that merely appear in order. WITHIN each tier the ordering is the measured
     one, arithmetic untouched, prominence still the 12-point tiebreaker
     HANDOFF §3 fitted. Both numbers exceed 352 = 40 + the largest prominence,
     so the tiers cannot interleave. Measured paired against the flat scale in
     reports/search_eval_js.json; set them to 0 to get the flat engine back. */
  var TIER_SUB = 2000, TIER_CTX = 1000;

  /* Prominence, scaled. Only the eval harness moves this, and only to answer
     one question: how much of a shape's recall is the 12-point tiebreaker?
     It matters because the benchmark samples its targets UNIFORMLY, so ranking
     the prominent Chen first is a LOSS there and a win for a reader — the same
     asymmetry HANDOFF §3 records for `prom_norm`, where the learned ranker
     fitted -6.56 and was clamped to 0 for exactly this reason. A number that
     moves when this is zeroed is measuring the sampler, not the matcher. */
  var PROM_SCALE = 1;

  /* Typing an entity's WHOLE name should find that entity, whatever else is
     called something similar. hitScore rewards a short string - 1000 minus its
     length - so an exact "ella" (996) already beats "ella baker" (990), but by
     6, and the prominence tiebreaker spans 12, so the bigger school took the
     slot and the school actually named Ella fell off the list. Same for "Shi".
     A bonus wider than that span settles it in the right direction without
     touching SPAN, which HANDOFF §3 fitted and which is doing its job
     everywhere else. Only ever applies to a whole-string equality, so it cannot
     reorder anything that is not literally the thing asked for. */
  var EXACT = 16;

  /* The best hit of each kind, whatever the global cutoff did to it.
     find() reserves one row per kind at the top — the site's own rule — but it
     can only reserve what searchAll returned, and searchAll returns the top
     `limit` by score. Once alias forms went in, a school whose name is also a
     common forename ("Johnson", "Maya", "Ella", "Smith") is outranked by more
     than a listful of people, so it never reached the reservation and fell off
     the palette entirely: 14 schools became unfindable that had been findable,
     and school/outranked went 132 -> 162 in tools/verify_site_fanout.sh. The
     old matcher had no such problem because it scored every entity and kept
     every match, so its reservation always had a school to choose.
     Tracked before the floor test, which is the whole point — these are exactly
     the rows the floor is about to discard. */
  var KBI = null, KBS = null;

  function searchAll(q, limit) {
    var out = [], g = ++GEN;
    var CAP = Math.max(limit * 8, 64), floor = -Infinity;
    var byScore = function (a, b) { return b.s - a.s || a.i - b.i; };
    KBI = {}; KBS = {};
    function add(i, s) {
      // Two plain maps rather than a per-candidate object: add() runs once per
      // candidate, and allocating there took the whole eval from 4.4s to 13.5s.
      var k = SEARCH[i].k;
      if (KBS[k] === undefined || s > KBS[k]) { KBS[k] = s; KBI[k] = i; }
      if (s <= floor) return;
      out.push({ i: i, s: s });
      if (out.length >= CAP) {
        out.sort(byScore); out.length = limit; floor = out[limit - 1].s;
      }
    }
    var cand = shortlist(q), i, e, b;
    if (cand) for (var c = 0; c < cand.length; c++) {
      i = cand[c]; e = SEARCH[i];
      b = bestScore(e, q);
      if (b > 0) { SEEN[i] = g; add(i, (SUB_BEST > 0 ? TIER_SUB : 0) + b
                     + (e.f === q ? EXACT : 0) + PROM[i] * PROM_SCALE); }
      // Context is a refinement, not a way to be the answer: a flat 12.0 with
      // NO prominence and NO kind bonus. With one, debaters whose school is
      // Palo Alto scored 322 on "palo alto" while the school scored 186.
      else if (e.c && e.c.indexOf(q) >= 0) { SEEN[i] = g; add(i, TIER_CTX + 12); }
    }
    if (out.length < limit || floor < SEQ_CEILING) {
      var qm = maskOf(q);
      for (i = 0; i < SEARCH.length; i++) {
        if (SEEN[i] === g || (MASK[i] & qm) !== qm) continue;
        b = bestScore(SEARCH[i], q);
        // Nothing here can be a substring hit: an entity holding the query
        // contiguously carries all of its bigrams and was offered above.
        if (b > 0) { SEEN[i] = g; add(i, b + PROM[i] * PROM_SCALE); }
      }
    }
    // Only when the measured engine has nothing at all: a misspelling, which it
    // never modelled (search_eval's typo row is 0.0 for BOTH arms). Nothing can
    // be reordered here because there is nothing to reorder.
    if (!out.length) misspelt(q, g, add);
    out.sort(byScore);
    if (out.length > limit) out.length = limit;
    return out;
  }

  function misspelt(q, g, add) {
    var all = q.split(' '), terms = [], t;
    for (t = 0; t < all.length; t++) if (all[t].length > 2) terms.push(all[t]);
    if (!terms.length) return;
    var seen = new Set();
    for (t = 0; t < terms.length; t++) {
      var budget = terms[t].length >= 6 ? 2 : 1;
      var list = PHON.get(metaphone(terms[t]));
      if (!list) continue;
      for (var n = 0; n < list.length; n++) {
        var i = list[n];
        if (SEEN[i] === g || seen.has(i)) continue;
        seen.add(i);
        var e = SEARCH[i], best = 99;
        for (var k = 0; k < e.p.length; k++) {
          var dd = editDistance(terms[t], e.p[k], budget);
          if (dd < best) best = dd;
        }
        if (best > budget) continue;
        // Scored BELOW every real match (hit_score bottoms out around 1 and
        // gains prominence on top) so that if this ever runs beside one, it
        // loses. Prominence still orders the survivors among themselves.
        var whole = editDistance(q, e.f, budget) <= budget;
        add(i, (whole ? 0.9 : 0.6) - 0.2 * best + PROM[i] * 0.001 * PROM_SCALE);
      }
    }
  }

  /* ---------------- the shim ----------------
     find()'s contract, unchanged: an array of [folded, kind, obj] triples, kind
     one of the four capitalised literals, obj the very same row object tbl()
     returned — tbl() decorates debaters with band_top/band_foot (index.dc.html
     2244-2257) that the panels print, so a re-expanded copy would silently drop
     the rank band. */
  var MEMO = new Map();
  var EMPTY = [];

  function schedule(get) {
    if (SCHEDULED) return;
    SCHEDULED = true;
    var run = function () { try { TABLES = TABLES || get(); ensureIndex(TABLES); } catch (e) { SCHEDULED = false; } };
    // ~290 ms of work on a desktop box and plausibly a second on a phone, so it
    // must not run on the boot path. The first painted render calls find('')
    // with an empty query, which is where this is armed. requestIdleCallback is
    // still missing on Safari/iOS, hence the timeout.
    if (typeof requestIdleCallback === 'function') requestIdleCallback(run, { timeout: 3000 });
    else setTimeout(run, 1200);
  }

  function find(q, cap, get) {
    schedule(get);
    // Fold the query with the identical function, on the same side of short().
    // The palette hands this an already-lower-cased string (index.dc.html:4927)
    // and every other caller hands it a raw one, so the folder is idempotent.
    var s = fold(short(String(q == null ? '' : q)));
    if (s.length < 2) return EMPTY;
    var hit = MEMO.get(s);
    // The memo is a correctness requirement, not an optimisation: one render of
    // the head-to-head tab makes four to six find() calls, and palGo() and the
    // arrow keys index into a list obtained by a separate call. Two calls with
    // the same query must return the same list in the same order.
    if (hit) return cap == null ? hit : hit.slice(0, cap);
    if (!TABLES) { try { TABLES = get(); } catch (e) { return EMPTY; } }
    if (!ensureIndex(TABLES)) return EMPTY;

    var ranked = searchAll(s, LIM), out = [], seen = {}, i, r;
    /* One best hit reserved per kind at the top, then the rest in score order.
       This is the site's own rule (index.dc.html:2352-2356) and its comment
       says why: "menlo" used to be answered by the first 28 Menlo debaters and
       the programme itself never made the cut. It never changes rank 1 — the
       top-scoring row is the first of its own kind — only ranks 2-4. The eval
       cannot arbitrate it because it never measured it. */
    for (i = 0; i < ranked.length; i++) {
      r = SEARCH[ranked[i].i];
      if (seen[r.k]) continue;
      seen[r.k] = 1; out.push(ranked[i].i);
    }
    // Kinds that matched but were cut by the score floor. Appended after the
    // reserved rows and in score order among themselves, so the top of the list
    // still descends and rank 1 is untouched.
    // ...but only where the kind is genuinely NAMED that. Gated on the
    // substring tier, because a rescue is worth a slot at the top only when the
    // row actually contains the query: "Johnson" and "Maya" are schools whose
    // whole name is the query and they were falling off the list entirely,
    // while "chen" can always find some school with those letters in order, and
    // reserving that one costs a real debater their place. Ungated this was
    // -1.3 points of surname recall@5 for nothing.
    var missed = [], k;
    for (k in KBS) if (!seen[k] && KBS[k] >= TIER_SUB) missed.push(k);
    missed.sort(function (a, b) { return KBS[b] - KBS[a] || KBI[a] - KBI[b]; });
    for (i = 0; i < missed.length; i++) { seen[missed[i]] = 1; out.push(KBI[missed[i]]); }
    for (i = 0; i < ranked.length && out.length < LIM; i++) {
      if (out.indexOf(ranked[i].i) < 0) out.push(ranked[i].i);
    }
    var triples = out.map(function (ix) {
      var e = SEARCH[ix];
      return [e.f, e.k, e.o];               // element 0 is read by no caller
    });
    if (MEMO.size > MEMO_MAX) MEMO.clear();
    MEMO.set(s, triples);
    return cap == null ? triples : triples.slice(0, cap);
  }

  window.NPDLSearch = {
    find: find,
    // Everything below is for the benches and the eval harness, not the page.
    provide: function (t) { TABLES = t; },
    ensureIndex: function (t) { return ensureIndex(t); },
    stats: function () { return STATS; },
    flush: function () { MEMO.clear(); },
    tiers: function (sub, ctx) { TIER_SUB = sub; TIER_CTX = ctx; MEMO.clear(); },
    prom: function (scale) { PROM_SCALE = scale; MEMO.clear(); },
    fold: fold, short: short, aliases: aliases, acronyms: acronyms,
    scoreOf: function (i, q) { return bestScore(SEARCH[i], q); },
    raw: function (q, limit) { return searchAll(q, limit || LIM); },
    entries: SEARCH
  };
})();
