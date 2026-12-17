// Per-user preferences (#53): the shell state (theme, Party Mode, the Mental Break monitor's volume) that follows a signed-in user across sessions and devices. The server record is the
// source of truth; localStorage (theme.js, sound.js) stays as the no-flash cache the pre-paint script reads. Loaded on signed-in pages only, so the
// login page and the public board keep using the local copy alone.
//   - on load, per preference: the server's value (embedded in the page, so no request to read it) wins where set and is adopted into the local
//     copy; where the server has none, the local choice (if the user ever made one) is uploaded, only-where-unset, so it can never overwrite
//     another device's choice
//   - a change writes through: the local copy at once, the server behind it, in the order made
//   - Party Mode is the exception to that upload: its initial state is the account's own (sound.js reads it from the server-drawn <html data-party>, never from the browser-wide cache), so its
//     stored() is null until the server's value is adopted and nothing local is ever uploaded for it: one account's choice cannot seed another's on a shared browser
//   - there is no replay of a write that failed: the local copy is a cache shared by every account that uses this browser, so a later load cannot
//     tell what was this user's own unsent choice from another account's value or from a choice another device has since superseded. The server's
//     saved value wins on the next load, as #53 specifies
//   - a name changed on this page is never overwritten by a reply to a request that began before the change
(function () {
  const node = document.getElementById("moab-preferences");
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (!node || !meta) return;
  const csrf = meta.content;
  let state;
  try { state = JSON.parse(node.textContent); } catch { return; }
  const server = state.values || {};
  const adapters = { theme: window.MoabTheme, display_theme: window.MoabDisplayTheme, party: window.MoabParty, game_volume: window.MoabGameVolume };  // each: stored(), adopt(value), in the shape the server keeps
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);  // a value is a boolean, a string or (game_volume) a small object

  const touched = new Set();  // names the user changed on this page
  let queue = Promise.resolve();  // requests go out in the order they were made, so a quick toggle never lands out of order

  // Resolves to the server's reply (everything now set), or null when the request did not land.
  async function post(body) {
    try {
      const response = await fetch("/preferences", { method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body) });
      return response.ok ? (await response.json()).preferences || {} : null;
    } catch { return null; }
  }

  function adoptFrom(saved) {
    for (const [name, adapter] of Object.entries(adapters)) {
      if (adapter && name in saved && !touched.has(name) && !same(adapter.stored(), saved[name])) adapter.adopt(saved[name]);
    }
  }

  window.MoabPreferences = {
    changed(name, value) {
      touched.add(name);
      queue = queue.then(() => post({ values: { [name]: value } }));
    },
  };

  // Reconcile once, on load.
  const upload = {};
  for (const [name, adapter] of Object.entries(adapters)) {
    if (!adapter) continue;
    const local = adapter.stored();
    if (name in server) { if (!same(local, server[name])) adapter.adopt(server[name]); }
    else if (local !== null) upload[name] = local;
  }
  if (Object.keys(upload).length) {
    queue = queue.then(async () => {
      const saved = await post({ values: upload, only_unset: true });
      if (saved) adoptFrom(saved);
    });
  }
})();
