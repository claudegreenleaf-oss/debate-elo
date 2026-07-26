/* Settings: who you are, and where to refresh from. */

const $ = id => document.getElementById(id);
const URL_KEY = 'de-refresh-url';
const ME_KEY = 'de-me';

let snapshot = null;

async function loadSnapshot() {
  if (snapshot) return snapshot;
  const res = await fetch(chrome.runtime.getURL('data/snapshot.json'));
  snapshot = await res.json();
  return snapshot;
}

function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"]/g, c =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
}

async function showMe() {
  const { [ME_KEY]: me } = await chrome.storage.local.get(ME_KEY);
  if (!me || !me.length) {
    $('me-status').textContent = 'Not set — the extension will infer it.';
    return;
  }
  const snap = await loadSnapshot();
  const names = me.map(id => (snap.people[String(id)] || {}).n || id);
  $('me-status').textContent = 'Set to: ' + names.join(', ');
}

$('me').addEventListener('input', async e => {
  const q = e.target.value.trim().toLowerCase();
  const box = $('me-results');
  if (q.length < 2) { box.innerHTML = ''; return; }
  const snap = await loadSnapshot();
  const hits = [];
  for (const [id, p] of Object.entries(snap.people)) {
    if (p.n && p.n.toLowerCase().includes(q)) {
      hits.push([id, p]);
      if (hits.length >= 12) break;
    }
  }
  box.innerHTML = '<ul>' + hits.map(([id, p]) =>
    `<li><a href="#" data-id="${esc(id)}">${esc(p.n)}</a> — ${Math.round(p.e)}
     (${p.r} rounds)</li>`).join('') + '</ul>';
});

$('me-results').addEventListener('click', async e => {
  const a = e.target.closest('a[data-id]');
  if (!a) return;
  e.preventDefault();
  const { [ME_KEY]: cur } = await chrome.storage.local.get(ME_KEY);
  const set = new Set(cur || []);
  set.add(Number(a.dataset.id));
  await chrome.storage.local.set({ [ME_KEY]: [...set].slice(0, 2) });
  $('me-results').innerHTML = '';
  $('me').value = '';
  showMe();
});

$('me-clear').addEventListener('click', async () => {
  await chrome.storage.local.remove(ME_KEY);
  showMe();
});

$('save').addEventListener('click', async () => {
  const url = $('url').value.trim();
  await chrome.storage.local.set({ [URL_KEY]: url });
  $('status').textContent = url ? 'Saved.' : 'Cleared — updates are off.';
});

$('now').addEventListener('click', () => {
  $('status').textContent = 'Updating…';
  chrome.runtime.sendMessage({ type: 'refresh' }, r => {
    $('status').textContent = r && r.ok
      ? `Updated — ${r.people.toLocaleString()} debaters, data to ${String(r.built).slice(0, 10)}.`
      : `Could not update: ${(r && r.why) || 'unknown error'}.`;
  });
});

(async () => {
  const cfg = await chrome.storage.local.get(URL_KEY);
  if (cfg[URL_KEY]) $('url').value = cfg[URL_KEY];
  showMe();
})();
