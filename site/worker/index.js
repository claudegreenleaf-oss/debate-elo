/* The access gate.
 *
 * HTTP Basic Auth, checked in the Worker before anything is served. The point of
 * doing it here rather than in the page is that a browser-side prompt guards the
 * page and nothing else: /data/bundle-core.js is a plain URL, and anyone who
 * requests it directly gets 12 MB of debater names with the gate never involved.
 * Here every request goes through this function first, assets included.
 *
 * That last part is not automatic. Workers static assets are normally served
 * straight from the edge WITHOUT invoking the Worker when the path matches a
 * file, which would bypass this entirely and leave a gate that guards only the
 * routes that do not exist. `run_worker_first = true` in wrangler.toml is what
 * makes the Worker see every request; do not remove it.
 */

const REALM = 'Debate Elo';

/** Compare without leaking the answer through timing. */
function safeEqual(a, b) {
  const ea = new TextEncoder().encode(a);
  const eb = new TextEncoder().encode(b);
  // Length is not secret, but bail before the loop so we never index past an end.
  if (ea.length !== eb.length) return false;
  let diff = 0;
  for (let i = 0; i < ea.length; i++) diff |= ea[i] ^ eb[i];
  return diff === 0;
}

// What a fetch without credentials sees. Browsers show their own prompt on the
// 401 and only render this if it is dismissed, but a chat app unfurling the link
// fetches it exactly like this, and the old plain-text body gave the preview no
// title at all. A small titled page with no data on it costs nothing and tells
// the group chat what the link is.
const UNAUTHORIZED_HTML = `<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>NPDL Parli: Debate Elo</title>
<meta name="description" content="Elo ratings for NPDL parliamentary debaters. An access code is required.">
<meta name="robots" content="noindex, nofollow">
<style>body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#000;color:#f5f5f7;
font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text","Inter",system-ui,sans-serif;text-align:center}
@media (prefers-color-scheme:light){body{background:#f5f5f7;color:#1d1d1f}}
h1{font-size:24px;font-weight:600;letter-spacing:-.02em;margin:0 0 8px}b{color:#2997ff;font-weight:600}p{margin:0;font-size:14px;opacity:.7}
button{margin-top:18px;font:500 14px/1 inherit;padding:11px 18px;border-radius:9999px;border:1px solid #2997ff;background:#2997ff;color:#fff;cursor:pointer}</style>
</head><body><div><h1>NPDL <b>Parli</b></h1><p>Elo ratings for parliamentary debate. Enter the access code to continue.</p>
<button type="button" onclick="location.reload()">Enter the code</button></div></body></html>
`;

function unauthorized() {
  return new Response(UNAUTHORIZED_HTML, {
    status: 401,
    headers: {
      // `charset="UTF-8"` so a non-ASCII code round-trips the same way everywhere.
      'WWW-Authenticate': `Basic realm="${REALM}", charset="UTF-8"`,
      'Content-Type': 'text/html; charset=utf-8',
      'Cache-Control': 'no-store',
    },
  });
}

export default {
  async fetch(request, env) {
    const expected = env.ACCESS_CODE;
    // Fail closed. A missing secret must not mean "let everyone in" — that is
    // the failure mode where a redeploy silently unpublishes the gate.
    if (!expected) {
      return new Response('Gate not configured.\n', { status: 503 });
    }

    const header = request.headers.get('Authorization') || '';
    const [scheme, encoded] = header.split(' ');
    if (scheme !== 'Basic' || !encoded) return unauthorized();

    let decoded;
    try {
      decoded = atob(encoded);
    } catch {
      return unauthorized();
    }
    // Any username is accepted with the access code. Split on the FIRST colon
    // only, since a password is allowed to contain them.
    const colon = decoded.indexOf(':');
    const user = colon < 0 ? '' : decoded.slice(0, colon);
    const pass = decoded.slice(colon + 1);
    // Named logins come from the EXTRA_LOGINS secret, "user:pass" pairs separated
    // by newlines, so they never sit in this public repo. Both halves must match.
    const named = (env.EXTRA_LOGINS || '').split('\n').some((line) => {
      const i = line.indexOf(':');
      return i > 0 && safeEqual(user, line.slice(0, i)) && safeEqual(pass, line.slice(i + 1));
    });
    if (!named && !safeEqual(pass, expected)) return unauthorized();

    const res = await env.ASSETS.fetch(request);

    // Gated content should not be cached by anything shared, and should not be
    // indexed if the code ever leaks. The assets binding already sets an ETag and
    // answers If-None-Match with a 304 (checked live), so after the hour a
    // revisit costs one conditional request per file rather than a re-download;
    // the data files are not content-hashed, so anything longer than an hour
    // would hold a stale season after a deploy.
    const out = new Response(res.body, res);
    out.headers.set('Cache-Control', 'private, max-age=3600, must-revalidate');
    out.headers.set('X-Robots-Tag', 'noindex, nofollow');
    return out;
  },
};
