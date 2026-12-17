// The chalkboard eraser (#472, home moved by #482): the wooden eraser that rests just right of the question box (templates/shell/index.html, #eraser; styles in shell.css). Present in both modes, signed in and on the public board.
//   A click erases the current view exactly as typing `erase` does: it calls window.MoabShell.erase() (shell.js), the one act behind both, so the clearing and the chalk-erase sound can never differ.
//   Party Mode OFF (the default): it is only a button. No drag, no hold, no dust, no pointer handling at all beyond the click.
//   Party Mode ON (window.MoabParty, sound.js): it can be DRAGGED anywhere on the board (it stays where it is dropped, within the board area: the viewport under the header), and a press-and-HOLD dusts it
//   off: rounds of four taps, TAP_MS (~0.5 s) apart. Each tap is one beat of three things in step: the eraser presses (a quick scale pulse, seen from above), the pound clip plays (through
//   MoabSound.play, so the same Party Mode gate as every sound), and chalk dust puffs out from all around the eraser's footprint. Releasing stops the round at once; holding through a round starts another
//   after a short pause. A press is decided one way: it becomes a DRAG when the pointer moves MOVE px, or a HOLD when it has stayed put HOLD_MS; whichever comes first. A drag or a hold never erases: only a
//   plain click (released before either) does.
//   prefers-reduced-motion: no pulse and no dust (the clip still sounds with each tap, like the other Party Mode sounds). A dragged position is kept per user (#493): the drop writes the `eraser_position` preference (x/y, viewport px) through window.MoabPreferences, the display theme's pattern (#410/#418),
//   and the server embeds it in the page for the next load. Party Mode ON puts the eraser at that position (clamped to the window as it is now; the saved value is never rewritten by the clamp); with none saved, or Party Mode OFF,
//   it rests at its home, and turning Party Mode off and on again brings the saved position back. The public board has no preferences script, so a drag there lasts for the page only.
//   HOME (#482): immediately right of the composer (#ask), with a small gap, centred on the composer's row; where it rests on load and where a drag starts from. It is worked out from the composer's own box, and kept
//   there as the page resizes (the dock's size changes with the window and the selection tiles). Where the composer fills the screen and leaves no gutter to its right, it rests above the composer's right end instead.
(function () {
  const el = document.getElementById("eraser");
  if (!el) return;
  const dust = el.querySelector(".eraser-dust");
  const HOLD_MS = 300;   // a press that stays put this long is a hold, not a click
  const MOVE = 6;        // px of travel that make a press a drag
  const TAP_MS = 500;    // one tap every half second ...
  const TAPS = 4;        // ... four to a round ...
  const REST_MS = 500;   // ... and this much extra breath before the next round, if the hold goes on
  const PUFFS = 14;      // dust puffs per tap, spread around the footprint
  const PUFF_MS = 750;   // a puff's life; the animation in shell.css is the same length
  const VOLUME = 0.9;
  const GAP = 12;        // px between the composer's right edge and the eraser at home
  const EDGE = 8;        // px kept clear of the window's edge

  // The user's saved position, from the preferences the server embedded in the page (signed-in pages only: the public board has none).
  function savedPosition() {
    try {
      const node = document.getElementById("moab-preferences");
      const at = node && JSON.parse(node.textContent).values.eraser_position;
      return at && Number.isFinite(at.x) && Number.isFinite(at.y) ? { left: at.x, top: at.y } : null;
    } catch { return null; }
  }

  const party = () => Boolean(window.MoabParty && window.MoabParty.on());
  const reduced = () => { try { return Boolean(window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches); } catch { return false; } };

  let press = null;        // the pointer gesture in progress: { id, x, y, left, top, width, height, minTop, moved, held }
  let holdTimer = null, tapTimer = null;
  let swallow = false;     // the click that ends a drag or a hold is not an erase
  let swallowTimer = null;
  let placed = false;      // the eraser has been dragged off its home
  let want = savedPosition();  // the dragged position to come back to whenever Party Mode is on: the one saved for this user (embedded in the page by the server, as the other preferences are), else null

  function pulse() {
    el.classList.remove("eraser-tap");
    void el.offsetWidth;  // restart the animation on every tap
    el.classList.add("eraser-tap");
  }

  function puff() {
    const jitter = Math.random() * (Math.PI * 2 / PUFFS);
    for (let i = 0; i < PUFFS; i += 1) {
      const angle = (Math.PI * 2 * i) / PUFFS + jitter;
      const c = Math.cos(angle), s = Math.sin(angle);
      // a point on the footprint's outline (a rounded rectangle: the cosine and sine are flattened so the points run along the edges, not an ellipse inside them), as a percentage of the box
      const x = 50 + 50 * Math.sign(c) * Math.abs(c) ** 0.4, y = 50 + 50 * Math.sign(s) * Math.abs(s) ** 0.4;
      const reach = 16 + Math.random() * 26;
      const node = document.createElement("i");
      node.className = "eraser-puff";
      node.style.setProperty("--x", x.toFixed(1) + "%");
      node.style.setProperty("--y", y.toFixed(1) + "%");
      node.style.setProperty("--dx", (c * reach).toFixed(1) + "px");
      node.style.setProperty("--dy", (s * reach).toFixed(1) + "px");
      node.style.setProperty("--s", (7 + Math.random() * 9).toFixed(1) + "px");
      dust.appendChild(node);
      setTimeout(() => node.remove(), PUFF_MS + 100);
    }
  }

  // One tap: the press, the pound and the dust, together.
  function tap() {
    if (window.MoabSound) window.MoabSound.play(el.dataset.pound, VOLUME);  // gated by Party Mode like every sound
    if (reduced()) return;
    pulse();
    puff();
  }

  function stopHold() {
    clearTimeout(holdTimer);
    clearTimeout(tapTimer);
    holdTimer = tapTimer = null;
  }

  function round(n) {
    if (!press || !press.held) return;
    tap();
    tapTimer = setTimeout(() => round(n + 1 < TAPS ? n + 1 : 0), n + 1 < TAPS ? TAP_MS : TAP_MS + REST_MS);
  }

  function clamp(left, top, b = bounds()) {
    const wide = document.documentElement.clientWidth || window.innerWidth, high = window.innerHeight;
    return [Math.min(Math.max(0, left), Math.max(0, wide - b.width)), Math.min(Math.max(b.minTop, top), Math.max(b.minTop, high - b.height))];
  }

  function bounds() {
    const rect = el.getBoundingClientRect();
    const bar = document.querySelector(".topbar");
    return { left: rect.left, top: rect.top, width: rect.width, height: rect.height, minTop: bar ? bar.getBoundingClientRect().bottom : 0 };
  }

  function place(left, top) {
    el.style.left = left + "px";
    el.style.top = top + "px";
    el.style.right = "auto";
    el.style.bottom = "auto";
    placed = true;
  }

  // The home: just right of the composer, centred on its row; with no room there, above its right end (and above the status line).
  function homeSpot() {
    const ask = document.getElementById("ask");
    const r = ask && ask.getBoundingClientRect();
    if (!r || !r.width) return null;
    const w = el.offsetWidth, h = el.offsetHeight, wide = document.documentElement.clientWidth || window.innerWidth;
    if (r.right + GAP + w + EDGE <= wide) return [r.right + GAP, r.top + (r.height - h) / 2];
    const status = document.getElementById("status");
    const above = Math.min(r.top, status ? status.getBoundingClientRect().top : r.top);
    return [Math.max(0, Math.min(r.right - w, wide - w - EDGE)), above - h - 6];
  }

  function home() {
    const spot = homeSpot();
    if (spot) {
      el.style.left = spot[0].toFixed(1) + "px";
      el.style.top = spot[1].toFixed(1) + "px";
      el.style.right = el.style.bottom = "auto";
    } else {
      for (const side of ["left", "top", "right", "bottom"]) el.style[side] = "";  // no composer to rest beside: the stylesheet's own place
    }
    placed = false;
  }

  // Where the eraser belongs while Party Mode is on: the user's dragged position, clamped to the window as it is now. `want` keeps what they chose (a smaller window shows it clamped, a larger one gives it back).
  function restore() {
    if (!want) return;
    place(...clamp(want.left, want.top));
  }

  // A drag has ended: remember where the eraser was dropped, and (signed in) keep it for this user: preferences.js writes `eraser_position` through to the server. The public board has no preferences script, so there it stays in memory.
  function keep() {
    const b = bounds();
    want = { left: Math.round(b.left * 10) / 10, top: Math.round(b.top * 10) / 10 };
    if (window.MoabPreferences) window.MoabPreferences.changed("eraser_position", { x: want.left, y: want.top });
  }

  function end() {
    stopHold();
    if (press) {
      if (press.moved && party()) keep();
      if (press.moved || press.held) {  // a drag or a hold is not a click: the click the browser sends after it is swallowed
        swallow = true;
        clearTimeout(swallowTimer);
        swallowTimer = setTimeout(() => { swallow = false; }, 50);  // no click came (the pointer was released elsewhere): a later, keyboard click must not be swallowed
      }
      try { el.releasePointerCapture(press.id); } catch { /* not captured */ }
    }
    press = null;
    el.classList.remove("eraser-dragging");
  }

  el.addEventListener("click", (e) => {
    if (swallow) { swallow = false; clearTimeout(swallowTimer); e.preventDefault(); return; }
    if (window.MoabShell) window.MoabShell.erase();
  });

  el.addEventListener("pointerdown", (e) => {
    if (!party() || (e.button !== undefined && e.button !== 0) || e.isPrimary === false) return;  // Party Mode off: nothing but the click
    end();
    swallow = false;
    press = { id: e.pointerId, x: e.clientX, y: e.clientY, moved: false, held: false, ...bounds() };
    try { el.setPointerCapture(e.pointerId); } catch { /* the gesture still works without it */ }
    holdTimer = setTimeout(() => {
      if (!press || press.moved) return;
      press.held = true;
      round(0);
    }, HOLD_MS);
  });

  el.addEventListener("pointermove", (e) => {
    if (!press || e.pointerId !== press.id || press.held) return;  // a hold keeps the eraser where it is
    const dx = e.clientX - press.x, dy = e.clientY - press.y;
    if (!press.moved) {
      if (Math.hypot(dx, dy) < MOVE) return;
      press.moved = true;
      stopHold();
      el.classList.add("eraser-dragging");
    }
    place(...clamp(press.left + dx, press.top + dy, press));
  });

  for (const type of ["pointerup", "pointercancel", "lostpointercapture"]) {
    el.addEventListener(type, (e) => { if (press && e.pointerId === press.id) end(); });
  }
  // The long press on a touch screen would open a context menu in the middle of a hold or a drag.
  el.addEventListener("contextmenu", (e) => { if (party()) e.preventDefault(); });

  // Turning the mode off ends whatever was going on and puts the eraser back at its home; turning it on again puts it back where the user left it (the saved position is never cleared by the switch). A smaller window keeps a dragged eraser on the board.
  if (window.MoabParty) {
    window.MoabParty.onChange((on) => {
      end();
      swallow = false;
      if (on) restore(); else home();
    });
  }
  window.addEventListener("resize", () => {
    if (press) return;
    if (placed) restore(); else home();
  });

  // On load: at its saved position when Party Mode is on and the user has one, else at home; at home it is kept beside the composer when the dock changes size (a status line, the selection tiles, the font arriving).
  home();
  if (party()) restore();
  window.addEventListener("load", () => { if (!placed && !press) home(); });
  if (window.ResizeObserver) {
    const watch = new ResizeObserver(() => { if (!placed && !press) home(); });
    for (const id of ["dock", "ask"]) { const n = document.getElementById(id); if (n) watch.observe(n); }
  }
})();
