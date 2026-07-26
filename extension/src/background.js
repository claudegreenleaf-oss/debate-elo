/* Keeping the shipped snapshot current.

   The extension works entirely from its bundled snapshot, so this is a
   nicety rather than a dependency: if the refresh never succeeds, nothing
   breaks, the data simply ages.

   Tabroom's staging host asks for no more than one request every five
   seconds. This job talks to the published site rather than Tabroom, but the
   same courtesy applies to any host, so refreshes are rate limited and run at
   most once a day. */

const REFRESH_URL_KEY = 'de-refresh-url';
const LAST_KEY = 'de-last-refresh';
const MIN_INTERVAL_MS = 22 * 60 * 60 * 1000;     // once a day is plenty
const ALARM = 'de-refresh';

const DB_NAME = 'npdl-parli';
const STORE = 'snapshot';
const KEY = 'current';

function idb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => {
      if (!req.result.objectStoreNames.contains(STORE)) {
        req.result.createObjectStore(STORE);
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function put(snap) {
  const db = await idb();
  await new Promise((resolve, reject) => {
    const tx = db.transaction(STORE, 'readwrite').objectStore(STORE).put(snap, KEY);
    tx.onsuccess = resolve;
    tx.onerror = () => reject(tx.error);
  });
}

async function refresh(force) {
  const cfg = await chrome.storage.local.get([REFRESH_URL_KEY, LAST_KEY]);
  const url = cfg[REFRESH_URL_KEY];
  if (!url) return { ok: false, why: 'no refresh URL set' };
  const last = cfg[LAST_KEY] || 0;
  if (!force && Date.now() - last < MIN_INTERVAL_MS) {
    return { ok: false, why: 'refreshed recently' };
  }
  try {
    const res = await fetch(url, { cache: 'no-cache' });
    if (!res.ok) return { ok: false, why: `HTTP ${res.status}` };
    const snap = await res.json();
    // Refuse anything that does not look like a snapshot, rather than
    // replacing good data with a 404 page.
    if (!snap || !snap.people || !snap.codes) {
      return { ok: false, why: 'response was not a snapshot' };
    }
    await put(snap);
    await chrome.storage.local.set({ [LAST_KEY]: Date.now() });
    return { ok: true, built: snap.built,
             people: Object.keys(snap.people).length };
  } catch (e) {
    return { ok: false, why: String(e && e.message || e) };
  }
}

chrome.runtime.onInstalled.addListener(() => {
  chrome.alarms.create(ALARM, { periodInMinutes: 60 * 24 });
});

chrome.alarms && chrome.alarms.onAlarm.addListener(a => {
  if (a.name === ALARM) refresh(false);
});

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg && msg.type === 'refresh') {
    refresh(true).then(reply);
    return true;                                  // reply is async
  }
});
