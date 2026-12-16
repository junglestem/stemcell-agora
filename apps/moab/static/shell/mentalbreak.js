// Mental Break (#333): the games drawer on the right side of the board, and the chalk CRT monitor a game plays on. The server draws both (templates/shell/_mentalbreak.html and
// _mentalbreak_crt.html, from apps/shell/mentalbreak.py); this script rolls the drawer, launches a cartridge on the monitor and powers it off. It runs for every viewer: signed in, the
// public board, the kiosk. Everything stays in the browser (a game's saves are its own: Parchment keeps a text adventure's in localStorage; the best score of an arcade game is kept here,
// localStorage "moab-mb-best") with ONE deliberate, owner-directed exception (#363): a FINISHED game's final score and result go to this deployment's server (apps/leaderboard), for the
// leaderboard, and the drawer reads the current board back. Nothing else is ever sent: no gameplay, no state. A failed post is swallowed: a game never depends on it.
// A second one (#370): a signed-in viewer's open drawer asks how many networked chess matters wait on them (the badge on the Chess cartridge).
//   - drawer: the selector drawer's mechanics (selector.js) on the right. Panel and tab are one assembly in a clipped window; the window's WIDTH is the whole motion (closed: the tab alone;
//     open: tab + panel), set here and transitioned by CSS. The tab and Escape are the only ways to open and close it. Its sounds are the standard drawer clips (#430, the announcer voices of #338 are gone): the pull-out and
//     the pull-back (data-sound-open / data-sound-close) at the side-drawer 1.5x (data-rate, #341), only on the viewer's own action, gated by Party Mode (window.MoabSound).
//   - locked (#338): the drawer is Party Mode's. While it is off (the default) the tab stays visible but a click, or Enter on it, does not open the drawer: it plays the door-lock clip (data-sound-locked),
//     the one sound allowed while the mode is off (MoabSound.playLocked), and the tab is aria-disabled. Its pull is drawn exactly as when unlocked (#420): no padlock, no dimming. Turning Party Mode off with the
//     drawer out rolls it away at once and in silence.
//     The drawer is always shelf size. Since #341 it is one of three independent drawers (the app drawer, the Documents drawer on the left, this): its tab toggles it alone, nothing else opens or closes with it, and
//     Escape closes the most recently opened of the three (drawers.js keeps the order; setOpen reports every change). Its handle is the standard drawer pull (the selector's two-line glyph, on its side), no text.
//   - theatrics (#394, Party Mode only, every sound gated by window.MoabSound like the rest): the green glow along the drawer's full height, over it open or shut (#456), is CSS (shell.css). A cartridge click plays the slot-in clunk
//     (data-sound-insert) as it dips into the slot. With the drawer CLOSED the choir hums from inside it (data-sound-hum, looped): its volume follows the mouse pointer's distance to the pull, silent
//     beyond HUM_REACH, loudest on the pull, eased so it swells rather than steps. It stops when the drawer opens, the party ends, the pointer leaves the page, or the page is hidden; a touch pointer
//     never drives it (no hover on a touchscreen). The choir is fetched the first time it is wanted, not for a viewer who never turns Party Mode on.
//   - launch: a cartridge click powers the monitor on over the board: the board behind it goes inert (no key, click or Tab reaches the composer or the header), the game page loads in the monitor's
//     iframe and takes keyboard focus. Clicking the board behind does nothing (no backdrop close: a mid-game click must not end the game).
//   - power off: Escape (from the game, through bridge.js's {mb: "escape"}, or from the page) or the chalk power button. The screen collapses to a line and then a dot (a short CSS animation;
//     none under prefers-reduced-motion), the iframe is emptied (stopping the game and its sound) and focus returns to the cartridge that launched it.
//   - sound: the game's audio follows Party Mode: bridge.js, inside the game page, asks window.parent.MoabSound.enabled() and gates every sound the game makes.
//   - volume (#365): the strip's three left buttons (mute, down, up) drive window.MoabGameVolume (sound.js: the level and mute, kept per user). The bridge reads it and scales the GAME's
//     audio only; the drawer, the chalk, the modem and the TV power clips here never read it. A press re-applies it in the game page at once and shows the on-screen display (a chalk
//     bar of ten blocks and a speaker icon, fading after a moment).
//   - scores: a game page posts {mb: "score", n}; the best per game is kept and shown under its cartridge.
//   - leaderboard (#363): a game page posts {mb: "over", n, result} once per finished game. Signed in, that is ONE post under the person's account (a run id makes a retry the same event); on the
//     public board (the shared jungleSTEM Demo identity) the monitor first asks for three arcade initials, per score, and posts them with it (Skip posts nothing). The trophy under a scored cartridge
//     opens that game's standings in the drawer (the day's published board, with its date: this deployment's own, and nothing from anywhere else, #380); the gamer tag is a field at the bottom of the jungleGYM drawer (#402; not in this
//     one) that shows the tag in effect and saves in place.
//   - jungleGYM (#381): every change of the drawer's state fires `mb:drawer` ({detail:{open}}) on #mb. The leaderboard panel on the left (arcade.js) listens and follows ~0.25s later; nothing else couples them.
// window.MentalBreak (read-only; for tests): playing() is the game key on the monitor or null, drawerOpen() tells whether the drawer is out.
(function () {
  const root = document.getElementById("mb");
  const crt = document.getElementById("mb-crt");
  if (!root || !crt) return;
  const clip = document.getElementById("mb-clip"), panel = document.getElementById("mb-panel"), tab = document.getElementById("mb-tab");
  const tv = crt.querySelector(".mb-tv"), screen = document.getElementById("mb-screen"), frame = document.getElementById("mb-frame"), power = document.getElementById("mb-power");
  const captionTitle = document.getElementById("mb-caption-title"), captionControls = document.getElementById("mb-caption-controls");
  const volButtons = Array.from(crt.querySelectorAll(".mb-volbtn")), osd = document.getElementById("mb-osd");
  const osdBlocks = osd ? Array.from(osd.querySelectorAll(".mb-osd-bar i")) : [];
  const BEST_KEY = "moab-mb-best";
  const OSD_MS = 1700;  // how long the volume bar stays up after a press
  const OFF_MS = 560;  // the power-off animation (shell.css, mb-off) plus the board's fade; a fallback in case animationend never comes
  const reduced = () => Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches);
  let open = false, playing = null, launcher = null, leaving = false, inerted = [];
  const mode = root.dataset.arcade || "demo";  // "account" (signed in) or "demo" (the public board, under the shared jungleSTEM Demo identity)
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const initialsForm = document.getElementById("mb-initials"), initialsInput = document.getElementById("mb-in-input"), initialsError = document.getElementById("mb-in-error");
  let scored = false;  // the cartridge on the monitor keeps scores (an adventure or the easter egg does not)
  let pending = null;  // a finished game waiting for its initials (the public board only)

  // ---- sound (the drawer's pull; a game's own sound is bridge.js's) -----------------------------------------------------------------------------------------------------
  const VOLUME = 0.5, TV_VOLUME = 0.6, LOCK_VOLUME = 0.5;  // the drawer clips, the TV power clips, and the door lock
  const RATE = Number(root.dataset.rate) || 1;  // the drawer clips' speed (1.5, like the Documents drawer); the TV clips are not drawer sounds and stay at 1
  function loadClip(url, volume = VOLUME, rate = 1) {
    if (!url || typeof window.Audio !== "function") return null;
    try {
      const audio = new window.Audio(url);
      audio.preload = "auto";
      audio.volume = volume;
      if (rate !== 1) audio.playbackRate = rate;
      if (typeof audio.load === "function") audio.load();
      return audio;
    } catch { return null; }
  }
  const INSERT_VOLUME = 0.6, HUM_MAX = 0.45;  // the cartridge slotting in; the choir at the pull itself
  const clips = { open: loadClip(root.dataset.soundOpen, VOLUME, RATE), close: loadClip(root.dataset.soundClose, VOLUME, RATE), insert: loadClip(root.dataset.soundInsert, INSERT_VOLUME) };  // insert is not a drawer pull: normal speed
  const tvClips = { on: loadClip(crt.dataset.soundOn, TV_VOLUME), off: loadClip(crt.dataset.soundOff, TV_VOLUME) };
  function play(which) {
    const audio = clips[which];
    if (!audio || (window.MoabSound && !window.MoabSound.enabled())) return;
    start(audio, which === "insert" ? 1 : RATE);  // the drawer pull is at RATE; the cartridge insert is not a pull
  }
  function playTv(which) {  // the monitor's power-on zap and power-off collapse
    const audio = tvClips[which];
    if (!audio || (window.MoabSound && !window.MoabSound.enabled())) return;
    start(audio);
  }
  function start(audio, rate = 1) {
    try {
      audio.currentTime = 0;
      if (rate !== 1) audio.playbackRate = rate;  // a browser may reset the rate when it reloads the clip
      const started = audio.play();
      if (started && typeof started.catch === "function") started.catch(() => {});
    } catch { /* silent */ }
  }

  // ---- the hum (#394) -------------------------------------------------------------------------------------------------------------------------------------------
  const HUM_REACH = 360, HUM_TICK = 40, HUM_WATCH = 1000;  // px from the pull beyond which the choir is silent; the ease's step in ms; how often a settled, audible hum is checked still to be playing
  let hum = null, humAt = null, humVolume = 0, humTimer = null, humStarting = false;  // the looping clip (made on first need), the pointer's last place [x, y] (null: unknown or gone), the volume now
  function humTarget() {  // what the volume is heading for: nothing unless Party Mode is on and the drawer is closed; else it rises (quadratically) as the pointer nears the pull
    if (!humAt || open || playing || !party() || (window.MoabSound && !window.MoabSound.enabled()) || document.visibilityState === "hidden") return 0;
    const box = tab.getBoundingClientRect();
    const near = 1 - Math.min(1, Math.hypot(Math.max(box.left - humAt[0], 0, humAt[0] - box.right), Math.max(box.top - humAt[1], 0, humAt[1] - box.bottom)) / HUM_REACH);
    return HUM_MAX * near * near;
  }
  function humStep() {
    humTimer = null;
    const target = humTarget();
    humVolume += (target - humVolume) * 0.35;
    if (Math.abs(target - humVolume) < 0.004) humVolume = target;
    if (humVolume > 0) {
      if (!hum) { hum = loadClip(root.dataset.soundHum, 0); }
      if (hum) {
        hum.loop = true;  // asserted every step: the choir repeats for as long as the pointer is in range (#460)
        hum.volume = Math.min(1, humVolume);
        if (hum.paused !== false && !humStarting) {
          try {
            const started = hum.play();
            if (started && typeof started.then === "function") {
              humStarting = true;
              const settled = () => { humStarting = false; };
              started.then(() => { settled(); if (humVolume === 0) humSilence(); }, settled);  // play() resolves late on a real element (the first fetch): if the hum was told to stop meanwhile, stop it now
            }
          } catch { /* silent */ }
        }
      }
    } else humSilence();
    // Easing: tick fast until the volume arrives. Arrived and still audible (a parked pointer fires no events): a slow watchdog re-enters
    // this step, which restarts the clip if the browser ended or paused it, and stops it the moment the target is gone (#460).
    if (humVolume !== target) humTimer = setTimeout(humStep, HUM_TICK);
    else if (humVolume > 0) humTimer = setTimeout(humStep, HUM_WATCH);
  }
  function humSilence() {  // never read `paused`: a real element stays paused=true until play() resolves, so a pending start would be missed
    if (!hum) return;
    humStarting = false;
    try { hum.volume = 0; hum.pause(); } catch { /* silent */ }
  }
  function humWake() {
    if (humVolume === 0 && (open || playing || !party())) return;  // nothing to start and nothing to stop: no layout read for a viewer who is not partying
    clearTimeout(humTimer);
    humStep();
  }
  function humHush() {  // the party ended: nothing plays while the mode is off, so it stops at once rather than fading
    clearTimeout(humTimer); humTimer = null;
    humVolume = 0;
    humSilence();
  }
  document.addEventListener("pointermove", (event) => {
    humAt = event.pointerType && event.pointerType !== "mouse" && event.pointerType !== "pen" ? null : [event.clientX, event.clientY];
    humWake();
  }, { passive: true });
  document.addEventListener("mouseout", (event) => { if (!event.relatedTarget) { humAt = null; humWake(); } });  // the pointer left the page
  document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") humHush(); else humWake(); });  // a hidden tab throttles timers, so stop at once rather than ease down
  window.addEventListener("blur", () => { humAt = null; humWake(); });

  // ---- drawer ---------------------------------------------------------------------------------------------------------------------------------------------------------
  function layout() {
    const header = document.querySelector("header.topbar");
    if (header) document.documentElement.style.setProperty("--header-h", header.offsetHeight + "px");  // the panel's tallest: what is left under the header
    if (window.MoabPanelBar) window.MoabPanelBar.settle(panel);  // #404: before anything is measured, so the panel's width is the one it always had
    clip.style.width = (open ? panel.offsetWidth + tab.offsetWidth : tab.offsetWidth) + "px";
    const drop = (typeof getComputedStyle === "function" ? parseFloat(getComputedStyle(panel).marginTop) : 0) || 0;  // #404: the panel hangs --side-drop below the layer's top and is that much shorter, so its bottom is where it always was; the frame (window, pull) is measured from the layer's top
    clip.style.height = Math.max(panel.offsetHeight + drop, tab.offsetHeight) + "px";
    // #367: the pull belongs to the drawer's frame, not its content. Its place is the middle of the panel as the shelf is with the credits folded, and the credits unfolding or folding (which
    // grows or shrinks the panel) never moves it. --mb-tab-top is shared by both side drawers' pulls (.mb-tabcol), so the Documents drawer's pull stays level with this one.
    const unfolded = !creditsBody.hidden;
    const settle = () => { if (window.MoabPanelBar) window.MoabPanelBar.settle(panel); };  // #404: the bar the panel has depends on what it holds, so each state is settled before it is measured
    if (unfolded) { creditsBody.hidden = true; settle(); }  // measured folded, synchronously (no paint between)
    const folded = panel.offsetHeight;
    if (unfolded) { creditsBody.hidden = false; settle(); }
    document.documentElement.style.setProperty("--mb-tab-top", Math.max(0, Math.round((folded + drop - tab.offsetHeight) / 2)) + "px");
    fitHeadings();
    fitHeadingsAfterFrame();
  }
  // A title is left-aligned over its cartridge and may run across the empty header cells beside it. Measured with the
  // pull class off: one whose right edge would cross the tray (TABLE AND BOARD in the last column, when the tracks fit
  // tightly) is right-aligned to that column so the whole heading stays inside. A later resize measures again and puts it back.
  // The first measure can run before the width transition has finished, or before a scrollbar the new width grew has
  // settled, so the same check runs again on the next frame and when the drawer's width transition ends.
  function fitHeadings() {
    const tray = panel.querySelector(".mb-shelf");
    if (!tray || typeof tray.getBoundingClientRect !== "function") return;
    const labels = tray.querySelectorAll(".mb-slot > .mb-rowlabel");
    for (const label of labels) label.classList.remove("mb-rowlabel-end");
    const limit = tray.getBoundingClientRect().right;
    for (const label of labels) {
      const box = typeof label.getBoundingClientRect === "function" ? label.getBoundingClientRect() : null;
      if (box && box.right > limit + 0.5) label.classList.add("mb-rowlabel-end");
    }
  }
  let headingFrame = false;
  function fitHeadingsAfterFrame() {
    if (headingFrame || typeof requestAnimationFrame !== "function") return;
    headingFrame = true;
    requestAnimationFrame(() => { headingFrame = false; fitHeadings(); });
  }
  let onDrawerOpen = null;  // set by the gamer tag block: a fresh open shows the tag in effect
  function setOpen(next) {
    const opening = next && !open;
    open = next;
    root.dataset.open = String(open);
    tab.setAttribute("aria-expanded", String(open));
    if (opening && onDrawerOpen) onDrawerOpen();
    if (open) panel.removeAttribute("inert"); else panel.setAttribute("inert", "");  // rolled away, the cartridges are neither seen nor reachable
    if (window.MoabDrawers) { if (open) window.MoabDrawers.opened("mb", onEscape); else window.MoabDrawers.closed("mb"); }  // drawers.js: Escape closes the most recently opened of the three
    layout();
    humWake();  // #394: out, the drawer takes the hum with it; closed again, it resumes wherever the pointer is
    root.dispatchEvent(new CustomEvent("mb:drawer", { detail: { open } }));  // #381: the jungleGYM panel (arcade.js) is slaved to this event, never to the tab; it fires only when the drawer really changed state (a locked pull never gets here)
  }
  function roll(next) {
    play(next ? "open" : "close");
    setOpen(next);
    if (next) checkWaiting();
  }
  const party = () => !window.MoabParty || window.MoabParty.on();  // a page without sound.js has no mode to wait on
  function lock() {  // the tab, locked: Party Mode is off. aria-disabled (not disabled: the click still has to answer with the lock)
    tab.setAttribute("aria-disabled", String(!party()));
  }
  function onEscape() {  // Escape reached this drawer (the most recently opened): the same as its tab
    const inside = panel.contains(document.activeElement);
    roll(false);
    if (inside) tab.focus();
  }
  // The Chess cartridge's badge (#370): challenges to answer, games where it is your move, draw offers to answer. Asked when the drawer opens and every WAITING_MS while it stays open;
  // only a signed-in page carries the URL (the public board and a kiosk have no networked chess).
  const WAITING_MS = 15000;
  const badge = root.querySelector('[data-badge-for="chess"]');
  async function checkWaiting() {
    const url = root.dataset.chessWaiting;
    if (!url || !badge || document.visibilityState === "hidden") return;
    let data = null;
    try { const response = await fetch(url, { credentials: "same-origin", cache: "no-store" }); data = response.ok ? await response.json() : null; } catch { return; }
    const n = data && Number.isFinite(data.waiting) ? data.waiting : 0;
    badge.textContent = String(n);
    badge.hidden = n === 0;
    badge.title = n === 1 ? "1 thing waiting on you in Chess" : n + " things waiting on you in Chess";
  }
  setInterval(() => { if (open && !playing) checkWaiting(); }, WAITING_MS);
  tab.addEventListener("click", () => {
    if (party()) { roll(!open); return; }
    if (window.MoabSound) window.MoabSound.playLocked(root.dataset.soundLocked, LOCK_VOLUME);  // locked: no open, only the door
  });
  const FADE_MS = 2000;  // #467: the same two seconds as shell.css's fade (the root's data-party-fading carries the drawer's part of it); the roll-away follows, so the flag is held a little longer
  let fadeTimer = null;
  function endFade() {
    clearTimeout(fadeTimer); fadeTimer = null;
    if (document.documentElement.removeAttribute) document.documentElement.removeAttribute("data-party-fading");
  }
  function fadeOut() {
    clearTimeout(fadeTimer);
    document.documentElement.setAttribute("data-party-fading", "");
    fadeTimer = setTimeout(endFade, FADE_MS + 700);
  }
  if (window.MoabParty) window.MoabParty.onChange(() => {
    lock();
    if (!party()) humHush(); else humWake();
    if (party()) endFade();
    else if (open) { fadeOut(); setOpen(false); }  // the party ended with the drawer out: it is shut at once (locked, out of the Escape order) but dims out over 2 s before it rolls away, silently (#467; play() would be gated anyway)
  });
  lock();  // the first draw is the server's, from the saved choice; the browser's own copy of it may differ
  window.addEventListener("resize", layout);
  clip.addEventListener("transitionend", (event) => { if (event.propertyName === "width") fitHeadings(); });  // the window's width eases for half a second; the tray's final edge is the one to measure
  if (document.fonts && document.fonts.ready && typeof document.fonts.ready.then === "function") document.fonts.ready.then(fitHeadings);  // the heading's width is the font's; remeasure once it has loaded
  const creditsToggle = document.getElementById("mb-credits-toggle"), creditsBody = document.getElementById("mb-credits-body");
  creditsToggle.addEventListener("click", () => {  // the credits section: a button, not a details element
    const next = creditsToggle.getAttribute("aria-expanded") !== "true";
    creditsToggle.setAttribute("aria-expanded", String(next));
    creditsBody.hidden = !next;
    layout();  // expanding or folding changes the panel's height
  });
  layout();

  // ---- best scores ----------------------------------------------------------------------------------------------------------------------------------------------------
  function bests() {
    try { const value = JSON.parse(localStorage.getItem(BEST_KEY)); return value && typeof value === "object" && !Array.isArray(value) ? value : {}; } catch { return {}; }
  }
  function showBest(key, n) {
    const label = root.querySelector(`[data-best-for="${key}"]`);
    if (!label) return;
    label.textContent = "Best " + Number(n).toLocaleString("en-US");
    label.hidden = false;
  }
  for (const [key, n] of Object.entries(bests())) if (Number.isFinite(n) && n > 0) showBest(key, n);
  function record(key, n) {
    const all = bests();
    if (!(n > (Number(all[key]) || 0))) return;
    all[key] = n;
    try { localStorage.setItem(BEST_KEY, JSON.stringify(all)); } catch { /* shown for this page only */ }
    showBest(key, n);
  }

  // ---- the leaderboard (#363) ----------------------------------------------------------------------------------------------------------------------------------------
  function postJson(url, body) {
    return fetch(url, { method: "POST", credentials: "same-origin", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body) });
  }
  function runId() {
    if (window.crypto && typeof window.crypto.randomUUID === "function") return window.crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (c) => { const r = Math.floor(Math.random() * 16); return (c === "x" ? r : (r & 3) | 8).toString(16); });
  }
  function send(entry) {  // fire and forget: a failed post never touches the game session
    try { postJson(root.dataset.scoreUrl, entry).catch(() => {}); } catch { /* a game does not depend on it */ }
  }
  function finished(key, n, result) {
    record(key, n);  // the shelf's best, even when the last once-a-second tick missed the final points
    if (!root.dataset.scoreUrl) return;
    const entry = { game: key, score: n, result: result || "", run: runId() };
    if (mode === "account") send(entry);
    else if (n > 0 && !pending) askInitials(entry);  // nobody enters initials for nothing
  }
  function askInitials(entry) {
    pending = entry;
    document.getElementById("mb-in-score").textContent = entry.score.toLocaleString("en-US");
    initialsInput.value = "";
    initialsError.textContent = "";
    initialsForm.hidden = false;
    setTimeout(() => { try { initialsInput.focus(); } catch { /* gone */ } }, 0);
  }
  function closeInitials(refocus) {
    pending = null;
    initialsForm.hidden = true;
    if (refocus && playing) focusGame();
  }
  initialsInput.addEventListener("input", () => { initialsInput.value = initialsInput.value.replace(/[^A-Za-z]/g, "").toUpperCase(); initialsError.textContent = ""; });
  initialsForm.addEventListener("submit", (event) => {
    event.preventDefault();
    const initials = initialsInput.value.toUpperCase();
    if (!/^[A-Z]{3}$/.test(initials)) { initialsError.textContent = "Three letters, A to Z."; initialsInput.focus(); return; }
    send({ ...pending, initials });
    closeInitials(true);
  });
  document.getElementById("mb-in-skip").addEventListener("click", () => closeInitials(true));

  const tagBox = document.getElementById("mb-tag");
  if (tagBox) {  // the gamer tag (signed in only), at the bottom of the jungleGYM drawer (jungleGYM, #402; found by id, it is not inside #mb). The field always holds the tag in effect; a save completes in place: it never navigates, reloads or closes the drawer.
    const input = document.getElementById("mb-tag-input"), save = document.getElementById("mb-tag-save"), note = document.getElementById("mb-tag-note");
    let saved = input.value, quiet = null, saving = false;  // `saved`: what the server holds for this player
    const say = (text, ok) => {
      clearTimeout(quiet);
      note.textContent = text;
      note.dataset.state = text ? (ok ? "ok" : "bad") : "";
      if (ok) quiet = setTimeout(() => say(""), 3000);  // a brief confirmation
      layout();
      if (window.JungleGym) window.JungleGym.layout();  // the field is at the bottom of the jungleGYM panel (#402): its window is sized to the status line too
    };
    async function saveTag() {
      if (saving) return;
      saving = true; save.disabled = true;
      say("Saving...", true);
      clearTimeout(quiet);
      try {
        const response = await postJson(root.dataset.tagUrl, { tag: input.value.trim() });
        const data = await response.json().catch(() => ({}));
        if (response.ok && typeof data.tag === "string") { saved = input.value = data.tag; say(data.tag ? "Saved" : "Cleared", true); }
        else { say(data.error || "That tag could not be saved.", false); }  // refused: nothing was saved, the field keeps what was typed so it can be fixed
      } catch { say("Could not save the tag. Try again.", false); }
      saving = false; save.disabled = false;
    }
    onDrawerOpen = () => { if (saving) return; input.value = saved; say(""); };  // reopening the drawer: the saved tag, never a refused or unsaved edit, and no stale save outcome
    save.addEventListener("click", saveTag);
    input.addEventListener("keydown", (event) => { if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); saveTag(); } });
    input.addEventListener("input", () => { if (note.textContent && !saving) say(""); });
    window.addEventListener("pageshow", (event) => { if (event.persisted) input.value = saved; });  // a page restored from the back-forward cache shows the tag in effect
  }

  const standings = document.getElementById("mb-standings"), stTitle = document.getElementById("mb-st-title"), stRows = document.getElementById("mb-st-rows");
  const stDate = document.getElementById("mb-st-date"), stEmpty = document.getElementById("mb-st-empty");
  let stGame = null, stData = null, stTrigger = null;
  function dayText(iso) {
    const d = /^\d{4}-\d{2}-\d{2}$/.test(iso || "") ? new Date(iso + "T00:00:00Z") : null;
    return d && !Number.isNaN(d.getTime()) ? d.toLocaleDateString("en-US", { year: "numeric", month: "short", day: "numeric", timeZone: "UTC" }) : "";
  }
  function renderStandings() {
    const board = stData;
    stRows.replaceChildren();
    if (!board) { stDate.textContent = ""; stEmpty.textContent = "The standings could not be loaded."; stEmpty.hidden = false; layout(); return; }
    const day = dayText(board.date);
    stDate.textContent = day ? "Board of " + day : "";
    for (const row of board.rows) {
      const li = document.createElement("li");
      li.className = "mb-st-row" + (row.mine ? " mine" : "");
      if (row.mine) li.setAttribute("aria-current", "true");
      for (const [cls, text] of [["rk", String(row.rank)], ["nm", row.name], ["sc", Number(row.score).toLocaleString("en-US")]]) {  // textContent only: a name is a tag or initials, never trusted as markup
        const span = document.createElement("span");
        span.className = cls;
        span.textContent = text;
        li.appendChild(span);
      }
      stRows.appendChild(li);
    }
    const none = board.rows.length === 0;
    stEmpty.hidden = !none;
    if (none) stEmpty.textContent = "No scores on the board yet. Finish a game and yours appears here.";
    layout();
  }
  async function showStandings(key, trigger) {
    stGame = key; stTrigger = trigger; stData = null;
    stTitle.textContent = trigger.dataset.title + ": standings";
    standings.hidden = false;
    stEmpty.hidden = true; stRows.replaceChildren(); stDate.textContent = "Loading...";
    layout();
    try {
      const response = await fetch(root.dataset.boardUrl + "?game=" + encodeURIComponent(key), { credentials: "same-origin", headers: { Accept: "application/json" } });
      if (stGame !== key) return;  // another trophy was pressed meanwhile
      stData = response.ok ? await response.json() : null;
    } catch { stData = null; }
    if (stGame === key) renderStandings();
    standings.scrollIntoView({ block: "nearest" });
  }
  function hideStandings() {
    standings.hidden = true; stGame = null;
    layout();
    if (stTrigger && document.contains(stTrigger)) { try { stTrigger.focus({ preventScroll: true }); } catch { /* gone */ } }
  }
  document.getElementById("mb-st-close").addEventListener("click", hideStandings);
  for (const trophy of root.querySelectorAll(".cart-trophy")) trophy.addEventListener("click", () => showStandings(trophy.dataset.trophy, trophy));

  // ---- volume (the game's audio only: the drawer and TV clips above never read it) ------------------------------------------------------------------------------------------
  let osdTimer = null;
  const mute = document.getElementById("mb-vol-mute");
  function syncVolume() {  // the buttons' state, from the stored setting (it may have been adopted from the server since the last press)
    const volume = window.MoabGameVolume;
    if (!volume || !mute) return;
    mute.setAttribute("aria-pressed", String(volume.muted()));
    const label = volume.muted() ? "Unmute the game" : "Mute the game";
    mute.setAttribute("aria-label", label);
    mute.title = label;
  }
  function applyVolume() {  // tell the game page now, rather than at its next poll
    try { frame.contentWindow.MentalBreak.applySound(); } catch { /* the page is not up yet: its own poll and its first play pick the setting up */ }
  }
  function showVolume() {
    const volume = window.MoabGameVolume;
    if (!volume || !osd) return;
    const shown = volume.muted() ? 0 : volume.level();
    osdBlocks.forEach((block, i) => block.classList.toggle("on", i < shown));
    osd.dataset.icon = shown === 0 ? "mute" : shown <= volume.max / 2 ? "low" : "high";
    let spoken = osd.querySelector(".mb-osd-sr");
    if (!spoken) { spoken = document.createElement("span"); spoken.className = "mb-osd-sr"; osd.appendChild(spoken); }
    spoken.textContent = volume.muted() ? "Game muted" : "Game volume " + volume.level() + " of " + volume.max;
    osd.dataset.show = "true";
    clearTimeout(osdTimer);
    osdTimer = setTimeout(() => { osd.dataset.show = "false"; }, OSD_MS);
  }
  function pressVolume(which) {
    const volume = window.MoabGameVolume;
    if (!volume || !playing || leaving) return;
    if (which === "mute") volume.toggleMute(); else volume.step(which === "up" ? 1 : -1);
    syncVolume();
    applyVolume();
    showVolume();
  }
  for (const button of volButtons) {
    button.addEventListener("click", (event) => {
      pressVolume(button.dataset.vol);
      if (event.detail > 0) focusGame();  // a mouse press gives the keys back to the game; a keyboard press keeps focus here so it can be pressed again
    });
  }

  // ---- the monitor ----------------------------------------------------------------------------------------------------------------------------------------------------
  function lockBoard(on) {
    if (on) {
      inerted = Array.from(document.body.children).filter((el) => el !== crt && el.tagName !== "SCRIPT" && el.tagName !== "TEMPLATE" && !el.inert);
      for (const el of inerted) el.inert = true;  // the header (and the drawer inside it), the thread and the composer: nothing behind the monitor takes a key or a click
    } else {
      for (const el of inerted) el.inert = false;
      inerted = [];
    }
  }
  function focusGame() {
    try { frame.focus(); frame.contentWindow && frame.contentWindow.focus(); } catch { /* cross-origin never; the pages are ours */ }
  }
  function powerOn(cart) {
    if (playing || leaving) return;
    playing = cart.dataset.key;
    scored = cart.dataset.scored === "true";
    launcher = cart;
    captionTitle.textContent = cart.dataset.title + ".";
    captionControls.textContent = cart.dataset.controls || "";
    frame.title = cart.dataset.title;
    lockBoard(true);
    syncVolume();
    clearTimeout(osdTimer);
    if (osd) osd.dataset.show = "false";
    crt.hidden = false;
    tv.dataset.power = "on";
    playTv("on");
    frame.src = cart.dataset.src;
    tv.focus({ preventScroll: true });
    focusGame();
  }
  function done() {
    if (!playing) return;
    closeInitials(false);  // a prompt left unanswered when the monitor goes off posts nothing
    frame.src = "about:blank";  // unloads the game: its loop, its saves-in-progress and its sound stop with it
    crt.hidden = true;
    tv.dataset.power = "off";
    lockBoard(false);
    const back = launcher;
    playing = null; launcher = null; leaving = false;
    if (back && document.contains(back)) { try { back.focus({ preventScroll: true }); } catch { /* gone */ } }
  }
  function powerOff() {
    if (!playing || leaving) return;
    leaving = true;
    tv.dataset.power = "off";  // the LED goes out at once; CSS plays the collapse
    playTv("off");  // with the collapse, whether Escape or the power button asked
    if (reduced()) { done(); return; }
    let finished = false;
    const finish = () => { if (finished) return; finished = true; done(); };
    screen.addEventListener("animationend", () => setTimeout(finish, OFF_MS - 380), { once: true });
    setTimeout(finish, OFF_MS + 200);
  }

  root.addEventListener("click", (event) => {
    const cart = event.target.closest ? event.target.closest(".cart") : null;
    if (!cart) return;
    if (!playing && !leaving) play("insert");  // #394: the cartridge seats, inside the click that is the gesture the browser needs
    if (reduced()) { powerOn(cart); return; }
    cart.classList.add("inserting");  // the cartridge dips into the slot, then the monitor comes on
    setTimeout(() => { cart.classList.remove("inserting"); powerOn(cart); }, 170);
  });
  power.addEventListener("click", powerOff);
  // The board behind the monitor takes no click: a stray click mid-game must not end it (the scrim has no handler, and it covers everything).
  frame.addEventListener("load", () => { if (playing && !leaving && !pending) focusGame(); });

  document.addEventListener("keydown", (event) => {
    if (playing) {
      if (pending) {  // the initials prompt has the keys: Escape skips it, Tab and typing are the form's
        if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); closeInitials(true); }
        return;
      }
      if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); powerOff(); return; }
      const onButton = event.target === power || (event.target.closest && event.target.closest(".mb-volbtn"));
      if (event.key === "Tab" || (onButton && (event.key === "Enter" || event.key === " "))) return;  // Tab moves between the game and the strip's buttons; a button's own activation
      if (event.target !== frame) { event.preventDefault(); focusGame(); }  // focus drifted to the bezel: the game, never the composer, gets the keys
    }
  }, true);  // with no game on the monitor, Escape belongs to the drawers (drawers.js)

  // Messages from the game page (bridge.js): the same origin, and only from the monitor's own frame.
  window.addEventListener("message", (event) => {
    if (event.origin !== window.location.origin || event.source !== frame.contentWindow) return;
    const data = event.data;
    if (!data || typeof data !== "object") return;
    if (data.mb === "escape") powerOff();
    else if (data.mb === "score" && playing && Number.isFinite(data.n)) record(playing, data.n);
    else if (data.mb === "over" && playing && !leaving && scored && Number.isFinite(data.n) && data.n >= 0) finished(playing, Math.floor(data.n), data.result === "win" || data.result === "loss" ? data.result : "");
  });

  window.MentalBreak = { playing: () => playing, drawerOpen: () => open, initialsOpen: () => Boolean(pending), hum: () => ({ volume: humVolume, target: humTarget(), singing: Boolean(hum && hum.paused === false) }) };
})();
