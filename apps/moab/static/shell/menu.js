// The profile (account) menu: a square button with the user's initial (J on the public board, #330/#396), and its dropdown. It is one menu for the signed-in
// board and the public (kiosk) board; the template draws the public one without My Settings and Kiosk mode, and with Exit kiosk where Sign out sits. Theme and Party Mode are set
// through window.MoabTheme (theme.js) and window.MoabParty (sound.js); Sign out and Exit kiosk are plain POST forms that the browser submits.
//   - the Help row (#330) opens a third submenu the same way, of links rather than radio options: User Guide and System Overview (help-viewer.js opens the written guide in a panel over the board)
//   - click the button to open; click it again, press Esc, or click anywhere outside to close
//   - Arrow Up/Down, Home and End move through the items; Tab closes the menu and carries on to the next control
//   - the Theme row opens its submenu (Render's layout: the submenu replaces the main list, with a Back row on top, then System /
//     Light / Dark); the Display theme row (#246) opens a second one the same way (Standard / Showcase / Editorial / Compact), set through
//     window.MoabDisplayTheme (display-theme.js). Back, Arrow Left or Esc return to the main list. Arrow keys walk whichever list is showing
//   - choosing a theme, a display theme or flipping Party Mode keeps the menu open, so the change is visible
//   - this script only sets aria-checked on the theme options and the Party Mode row; shell.css draws the chosen theme row (green highlight
//     and a checkmark at its right) and the clown glyph (full strength on, dimmed and slashed off)
//   - Party Mode (#338, replacing the #314 Sounds section): one row, and the row is the control (window.MoabParty.set). No switch, no submenu, no on/off text. The toggle's own sound is its feedback:
//     turning it on plays the cheer (data-sound-on) and turning it off plays the "aww" (data-sound-off), the latter BEFORE the mode flips, so no sound ever starts while the mode is off.
//     Under both, #394 layers the rocker switch's click (data-sound-click): the switch itself, with the voices as its result
//   - Sign out (#338): with Party Mode on, the click plays the power-down clip (the form's data-sound) first, and the browser submits the form when it ends or after a short delay, so the clip is not cut
//     off by the navigation. Playback starts inside the click, which is the gesture the browser needs. Party Mode off: the plain submit, no delay
(function () {
  const button = document.getElementById("profile-button");
  const menu = document.getElementById("profile-menu");
  if (!button || !menu) return;
  const root = document.getElementById("profile");
  const mainMenu = document.getElementById("menu-main");
  const allItems = Array.from(menu.querySelectorAll(".mi"));
  const partyItem = document.getElementById("party-item");
  const logoutForm = document.getElementById("logout-form");
  // The submenus (Theme, Display theme): each is a row in the main list that opens a list of radio options, with a Back row on top. `api` is the window object that
  // holds the choice (theme.js, display-theme.js), `key` the dataset name of an option's value.
  const subs = [
    { toggle: "theme-item", panel: "theme-menu", back: "theme-back", key: "themeChoice", api: () => window.MoabTheme, fallback: "system" },
    { toggle: "display-item", panel: "display-menu", back: "display-back", key: "displayChoice", api: () => window.MoabDisplayTheme, fallback: "showcase" },
    { toggle: "help-item", panel: "help-menu", back: "help-back" },  // links, not options: no `key`, so nothing is checked
  ].map((sub) => {
    const el = { ...sub, toggle: document.getElementById(sub.toggle), panel: document.getElementById(sub.panel), back: document.getElementById(sub.back) };
    el.options = sub.key ? allItems.filter((item) => item.dataset[sub.key]) : [];
    el.items = el.panel ? Array.from(el.panel.querySelectorAll(".mi")) : [];  // the Back row first, then the options (or links), in order
    return el;
  }).filter((sub) => sub.toggle && sub.panel && sub.back);  // a page may not carry every submenu
  let openSub = null;
  const isOpen = () => !menu.hidden;
  const inSub = (item) => subs.some((sub) => sub.items.includes(item));
  const items = () => (openSub ? openSub.items : allItems.filter((item) => !inSub(item)));  // only the list on show is reachable

  function sync() {
    for (const sub of subs) {
      if (!sub.api) continue;
      const api = sub.api();
      const choice = api ? api.choice() : sub.fallback;
      for (const item of sub.options) item.setAttribute("aria-checked", String(item.dataset[sub.key] === choice));
    }
    if (partyItem) partyItem.setAttribute("aria-checked", String(window.MoabParty ? window.MoabParty.on() : false));
  }

  function showSub(sub) {  // null: the main list
    openSub = sub;
    for (const each of subs) {
      each.panel.hidden = each !== sub;
      each.toggle.setAttribute("aria-expanded", String(each === sub));
    }
    mainMenu.hidden = Boolean(sub);
  }

  function open(focusFirst) {
    sync();
    showSub(null);
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    if (focusFirst) items()[0].focus();
  }

  function close(returnFocus) {
    showSub(null);
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
    if (returnFocus) button.focus();
  }

  function move(step) {
    const list = items();
    const at = list.indexOf(document.activeElement);
    const next = step === "first" ? 0 : step === "last" ? list.length - 1 : (at + step + list.length) % list.length;
    list[next].focus();
  }

  button.addEventListener("click", () => (isOpen() ? close(true) : open(true)));
  button.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" && !isOpen()) { event.preventDefault(); open(true); }
  });
  menu.addEventListener("keydown", (event) => {
    const steps = { ArrowDown: 1, ArrowUp: -1, Home: "first", End: "last" };
    const opening = subs.find((sub) => sub.toggle === event.target);
    if (event.key in steps) { event.preventDefault(); move(steps[event.key]); }
    else if (event.key === "ArrowRight" && opening) { event.preventDefault(); showSub(opening); opening.back.focus(); }
    else if (event.key === "ArrowLeft" && openSub) { event.preventDefault(); const was = openSub; showSub(null); was.toggle.focus(); }
    else if (event.key === "Tab") close(true);
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !isOpen()) return;
    event.preventDefault();
    if (openSub) { const was = openSub; showSub(null); was.toggle.focus(); }  // Esc goes Back first
    else close(true);
  });
  document.addEventListener("click", (event) => { if (isOpen() && !root.contains(event.target)) close(false); });

  for (const sub of subs) {
    sub.toggle.addEventListener("click", () => { showSub(sub); sub.back.focus(); });
    sub.back.addEventListener("click", () => { showSub(null); sub.toggle.focus(); });
    for (const item of sub.options) item.addEventListener("click", () => { sub.api().set(item.dataset[sub.key]); sync(); });
  }
  const BEAT_MS = 250, CLICK_MS = 420, CLICK_GIVE_UP_MS = 2000;  // #467: the pause after the click ends; the rocker clip's length (0.42 s), for a browser that cannot play it; the longest the switch waits on a clip
  let throwing = false;
  if (partyItem) partyItem.addEventListener("click", () => {  // no row while the tenant gate is closed to this viewer (#442: the owner's own Party Mode is off): the server does not draw it
    const party = window.MoabParty;
    if (!party) return;
    if (throwing) return;  // the switch is mid-throw: the change is already on its way, a second click would only be a second rocker
    const next = !party.on();
    const sound = window.MoabSound;
    // #467, analogue: the rocker clicks at once, and the change waits until the click has ended plus a beat (BEAT_MS). The mode itself (sounds gated, drawer locked, the gate's effects) flips at that moment, not at the click;
    // shell.css and mentalbreak.js then fade the visuals (wallpaper, glow, an open drawer) over two seconds. The clip's own `ended` is the clock; a clip that cannot play (no audio) waits its known length instead.
    const clip = sound ? sound.playSwitch(partyItem.dataset.soundClick, 0.7) : null;  // #394: the rocker switch itself; ungated, because the mode has not changed yet
    throwing = true;
    let landed = false;
    const land = () => {
      if (landed) return;
      landed = true;
      throwing = false;
      if (!next && sound) sound.play(partyItem.dataset.soundOff, 0.8);  // the "aww", while the mode is still on
      party.set(next);
      if (next && sound) sound.play(partyItem.dataset.soundOn, 0.8);  // the mode is on: the cheer
      sync();
    };
    if (clip && typeof clip.addEventListener === "function") {
      let ended = false;
      const over = () => { if (!ended) { ended = true; setTimeout(land, BEAT_MS); } };
      clip.addEventListener("ended", over);
      clip.addEventListener("error", over);
      setTimeout(land, CLICK_GIVE_UP_MS);  // a clip that never reports its end must not leave the switch stuck
    } else setTimeout(land, CLICK_MS + BEAT_MS);
  });
  if (window.MoabParty) window.MoabParty.onChange(sync);  // the server's saved choice, adopted after the page drew
  if (logoutForm) {
    const WAIT_MS = 1400;  // the power-down clip is 1.0 s: the form goes when it ends, or after this at the latest (a clip that never ends or never starts must not trap the user on the page)
    logoutForm.addEventListener("submit", (event) => {
      const clip = window.MoabSound && window.MoabSound.enabled() ? window.MoabSound.play(logoutForm.dataset.sound, 0.8) : null;
      if (!clip) return;  // Party Mode off, or no audio: the plain submit
      event.preventDefault();
      let sent = false;
      const send = () => { if (!sent) { sent = true; logoutForm.submit(); } };
      clip.addEventListener("ended", send);
      clip.addEventListener("error", send);
      setTimeout(send, WAIT_MS);
    });
  }
  sync();
})();
