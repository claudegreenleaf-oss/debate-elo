/* Getting the snapshot in front of the page.

   The extension ships with a snapshot so it works on venue wifi, at a
   tournament, with no connection - which is exactly when it is wanted. A
   background job refreshes it from the published site when one is reachable.

   The snapshot is ~7 MB, which is far past the 10 MB chrome.storage.local
   quota once anything else is stored, so refreshed copies live in IndexedDB.
   The bundled copy is read straight from the extension package. */

(function (root) {
  'use strict';

  const DB_NAME = 'npdl-parli';
  const STORE = 'snapshot';
  const KEY = 'current';

  let memo = null;               // parsed snapshot, per page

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

  async function readCached() {
    try {
      const db = await idb();
      return await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, 'readonly').objectStore(STORE).get(KEY);
        tx.onsuccess = () => resolve(tx.result || null);
        tx.onerror = () => reject(tx.error);
      });
    } catch (e) { return null; }
  }

  async function writeCached(snap) {
    try {
      const db = await idb();
      await new Promise((resolve, reject) => {
        const tx = db.transaction(STORE, 'readwrite').objectStore(STORE)
          .put(snap, KEY);
        tx.onsuccess = resolve;
        tx.onerror = () => reject(tx.error);
      });
      return true;
    } catch (e) { return false; }
  }

  async function readBundled() {
    const url = chrome.runtime.getURL('data/snapshot.json');
    const res = await fetch(url);
    if (!res.ok) throw new Error(`bundled snapshot: ${res.status}`);
    return res.json();
  }

  /* Prefer a refreshed copy, fall back to the one that shipped. Never throws:
     the page should degrade to no annotations rather than break Tabroom. */
  async function load() {
    if (memo) return memo;
    let snap = null;
    const cached = await readCached();
    try {
      const bundled = await readBundled();
      snap = (cached && cached.built && bundled.built &&
              String(cached.built) > String(bundled.built)) ? cached : bundled;
    } catch (e) {
      snap = cached;
    }
    memo = snap;
    return snap;
  }

  function person(snap, id) {
    const p = snap && snap.people && snap.people[String(id)];
    return p ? Object.assign({ id: Number(id) }, p) : null;
  }

  function people(snap, ids) {
    return (ids || []).map(i => person(snap, i)).filter(Boolean);
  }

  /* Record between two debaters, from `a`'s point of view. */
  function headToHead(snap, a, b) {
    if (!snap || !snap.h2h) return null;
    const lo = Math.min(a, b), hi = Math.max(a, b);
    const rec = snap.h2h[`${lo}-${hi}`];
    if (!rec) return null;
    const [winsLow, n] = rec;
    const wins = a === lo ? winsLow : n - winsLow;
    return { wins: Math.round(wins * 10) / 10, losses: Math.round((n - wins) * 10) / 10, n };
  }

  /* Aggregate head-to-head between two TEAMS, which is what a pairing shows. */
  function teamHeadToHead(snap, ours, theirs) {
    let wins = 0, n = 0;
    for (const a of ours) {
      for (const b of theirs) {
        const h = headToHead(snap, a.id, b.id);
        if (h) { wins += h.wins; n += h.n; }
      }
    }
    if (!n) return null;
    // Each round between two pairs is counted up to four times above.
    const rounds = Math.max(1, Math.round(n / Math.max(1, ours.length * theirs.length)));
    const w = wins / Math.max(1, n) * rounds;
    return { wins: Math.round(w * 10) / 10, losses: Math.round((rounds - w) * 10) / 10,
             n: rounds };
  }

  root.DEData = { load, person, people, headToHead, teamHeadToHead,
                  writeCached, readCached, readBundled };
})(typeof self !== 'undefined' ? self : globalThis);
