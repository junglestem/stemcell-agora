// The data-source selector panel (#229; the owner-approved mockup is the behavioural reference). The server draws the panel with the viewer's saved selection, icon order and saved views
// (apps/shell/services.py selector_for); this script rolls it, toggles icons, swaps them, runs and renames saved views, and keeps the result.
//   - roll: panel and tab are one assembly, bottom-anchored in a clipped window (.selector-clip) under the header. Opening grows the window to the panel plus the tab, closing
//     shrinks it to the tab alone (CSS transitions the height, ~0.5s ease-in-out, the same both ways). The ONLY ways to open or close are the tab and Escape (and running a saved view).
//   - sound (#308): the tab's pull-down plays drawer-open.mp3, its pull-up and Escape play drawer-close.mp3 (URLs drawn as data-sound-open / data-sound-close). Only on the viewer's own action: never on load or on a
//     restored state. Both clips are preloaded, a toggle mid-clip restarts it from 0, volume is half, and Party Mode (#338, window.MoabSound.enabled()) gates them like every other sound: while it is off the drawers roll in silence. Running a saved view rolls the panel up silently.
//   - toggle: an icon in the "ready" state flips aria-pressed; greyed ones (not installed, or installed with no data source yet) do nothing.
//   - rearrange: dragging an icon (or a saved view) onto another in the SAME row swaps the two places (nothing else moves); rows never mix. Alt+Left/Right swaps with the neighbour.
//   - saved views (the viewer's pins, kept by pins.js; drawn as source-logo cards, #292; one home for all of them, documents and integrations alike, #425): click runs the view live and rolls the panel up; press and HOLD the label without moving to rename it in place (Enter or blur keeps
//     it, Escape cancels; F2 from the keyboard); the x removes it. Press-and-move is a drag: the split is the gesture.
//   - integration tiles (#289): the same hold-still gesture renames an external integration's tile (a per-user display name, kept in the state as `names`, by integration key); an empty
//     name restores the default friendly name, which the tile carries as data-default-name. The suite apps' tiles are the products' names and are never renamed. A click still toggles,
//     a press-and-move is still a drag, and F2 renames from the keyboard. The name is display only: the key, the selection and the order are untouched.
//   - keep: every change writes the whole state ({on, order, names}) through preferences.js (signed in); the server's copy is what the next page load draws. Signed out there is nowhere to keep it,
//     so the choice lives for the page.
//   - cap: the server's selection cap (`data-cap`, 0 for none) limits how many icons may be on; with a cap of 1 switching one on switches the other off (the one-source-at-a-time behaviour).
//   - the Documents drawer (#321) is a second instance of the tiles, toggles and arrangement above, mounted from the same code (`mount("documents")`), but since #341 it is the games drawer's mirror
//     (mentalbreak.js) from the LEFT side of the screen: `data-side="left"` makes `layout()` size its clipped window by WIDTH (closed: the tab alone; open: panel + tab) instead of by height, the same motion as the
//     games drawer anchored the other way. Its sounds are the same clips at 1.5x (`data-rate`), its tiles `.src.doc` (a toggle with a delete x). It has no pinned views (#425): every saved view, over documents, integrations or both, lives in the selector's Pinned Views. The three drawers
//     (this, the Documents drawer, the games drawer) are independent: opening or closing one never opens or closes another, and Escape closes the most recently opened (drawers.js keeps that order; `setOpen`
//     reports every change to it). The selection is ONE set across the selector and the Documents drawer (`keys()`, saved as `data_sources.on`), and `save()` writes both drawers' arrangement together.
//   - the context tiles (#414): a bottom-anchored stack of tiles beside the question box (`#context-tiles`, in the dock), one per source that is ON, in either drawer: a second PRESENTATION of the one selection above, not
//     a second model. `renderTiles()` redraws it from the drawers' own pressed state after every change (`save()`, a redrawn file grid, first draw), so the drawers' selected styling and the stack cannot disagree.
//     The tile's x un-picks its source exactly as clicking it in its drawer does (aria-pressed off, then `save()`). Category (the tile's colour): `suite` (an Agora Business Suite app), `app` (any other integration), `doc` (a document).
//     The stack is bottom-up (the first in drawer order lowest), hidden while nothing is selected, and works wherever a drawer does: signed in or on the public board (nothing is kept there, so the stack is the page's own).
// window.MoabSelection.keys() is the set that is on (what the question box scopes a question to); nameOf(key, fallback) is its friendly name as this viewer sees it (their own name for it, if they gave one).
(function () {
  const drawers = [];  // every drawer on the page: the selector, and (#321) the Documents drawer
  const MAX_NAME = 60;  // the longest name a tile may be given (services.MAX_NAME)
  const HOLD_MS = 550, HOLD_SLOP = 4;  // how long a still press on a saved view's label takes to begin a rename, and how far a press may drift and still count as still
  const VOLUME = 0.5;  // a UI whisper, not a notification
  const SRC = ".src", ITEM = ".src, .view";
  const within = (event, selector) => (event.target && event.target.closest ? event.target.closest(selector) : null);
  const ready = (item) => item.dataset.state === "ready";
  const on = (item) => item.getAttribute("aria-pressed") === "true";
  const sources = () => drawers.flatMap((d) => d.sources());  // every data-source tile on the page, both drawers
  const keys = () => sources().filter((item) => ready(item) && on(item)).map((item) => item.dataset.key);

  // ---- context tiles (shared, #414) ---------------------------------------------------------------------------------------------------------------------------------------
  const stack = document.getElementById("context-tiles");
  const categoryOf = (item) => (item.classList.contains("doc") ? "doc" : item.parentElement && item.parentElement.dataset.group === "suite" ? "suite" : "app");
  const labelOf = (item) => { const label = item.querySelector(".src-label"); return label ? label.textContent : item.dataset.key; };
  function renderTiles() {
    if (!stack) return;
    const picked = sources().filter((item) => ready(item) && on(item)).reverse();  // the column is laid out top to bottom, and the first selected sits lowest
    const have = new Map(Array.from(stack.children).map((li) => [li.dataset.key, li]));
    const wanted = new Set(picked.map((item) => item.dataset.key));
    for (const [key, li] of have) if (!wanted.has(key)) { li.remove(); have.delete(key); }
    picked.forEach((item, at) => {
      const key = item.dataset.key, name = labelOf(item);
      let li = have.get(key);
      if (!li) {
        li = document.createElement("li");
        const text = document.createElement("span"), x = document.createElement("button");
        li.className = "ctx-tile"; li.dataset.key = key;
        text.className = "ctx-label";
        x.type = "button"; x.className = "ctx-x"; x.setAttribute("title", "Remove from the selection");
        x.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
        li.append(text, x);
      }
      li.dataset.cat = categoryOf(item);
      li.setAttribute("title", name);
      li.firstChild.textContent = name;
      li.lastChild.setAttribute("aria-label", "Remove " + name + " from the selection");
      if (stack.children[at] !== li) stack.insertBefore(li, stack.children[at] || null);
    });
    stack.hidden = picked.length === 0;
  }
  if (stack) stack.addEventListener("click", (event) => {  // a tile's x: the same deselection as un-picking it in its drawer
    const x = within(event, ".ctx-x"), li = within(event, ".ctx-tile");
    if (!x || !li) return;
    const item = sources().find((source) => source.dataset.key === li.dataset.key);
    const at = Array.from(stack.children).indexOf(li);
    if (item) { item.setAttribute("aria-pressed", "false"); save(); }
    const next = stack.children[Math.min(at, stack.children.length - 1)], where = next ? next.querySelector(".ctx-x") : document.getElementById("question");
    if (where && where.focus) where.focus();  // the keyboard stays in the stack, or goes back to the question box when it is empty
  });

  // ---- keep (shared) -----------------------------------------------------------------------------------------------------------------------------------------------------
  function save() {
    renderTiles();  // every change to the selection or to a name passes through here, signed in or not
    if (!window.MoabPreferences) return;
    const order = {};
    for (const d of drawers) for (const grid of d.grids) order[grid.dataset.group] = Array.from(grid.querySelectorAll(ITEM)).map((item) => item.dataset.key);
    const names = {};  // the viewer's own names for integration tiles: only the ones that differ from the default friendly name
    for (const item of sources()) {
      const label = item.querySelector(".src-label"), fallback = item.dataset.defaultName;
      if (label && fallback && label.textContent !== fallback) names[item.dataset.key] = label.textContent;
    }
    window.MoabPreferences.changed("data_sources", { on: keys(), order, names });
  }

  // ---- layout (shared): each drawer sizes its own clipped window -----------------------------------------------------------------------------------------------------------
  // The selector rolls down: the window's HEIGHT is the motion (closed: the tab alone). A side drawer (the Documents drawer, on the left) rolls out sideways like the games drawer (mentalbreak.js layout()): the
  // window's WIDTH is the motion, and --header-h (what the panel's tallest may be) is kept current. The selector is as tall as its own content; the Documents drawer is as tall as the games drawer (its mirror), measured from the games panel (`#mb-panel`).
  const twin = document.getElementById("mb-panel");  // the games drawer's panel (mentalbreak.js): the Documents drawer matches its size, and follows it when it grows (the credits unfolding)
  function layout() {
    const header = document.querySelector && document.querySelector("header.topbar");
    for (const d of drawers) {
      if (d.side) {
        if (header) document.documentElement.style.setProperty("--header-h", header.offsetHeight + "px");
        d.panel.style.minHeight = twin && twin.offsetHeight ? twin.offsetHeight + "px" : "";  // the exact mirror: as tall as the games drawer's panel, so the two side drawers (and their pulls, centred on them) are level
        if (window.MoabPanelBar) window.MoabPanelBar.settle(d.panel);  // #404: no scrollbar where there was none (drawers.js)
        d.clip.style.width = (d.isOpen() ? d.panel.offsetWidth + d.tab.offsetWidth : d.tab.offsetWidth) + "px";
        d.clip.style.height = Math.max(d.panel.offsetHeight + ((typeof getComputedStyle === "function" ? parseFloat(getComputedStyle(d.panel).marginTop) : 0) || 0), d.tab.offsetHeight) + "px";  // #404: the panel hangs below the layer's top (its margin) and is that much shorter: the bottom is unchanged
      } else {
        d.clip.style.height = (d.isOpen() ? d.panel.offsetHeight + d.tab.offsetHeight : d.tab.offsetHeight) + "px";
      }
    }
  }
  window.addEventListener("resize", layout);
  if (twin && typeof window.ResizeObserver === "function") new window.ResizeObserver(layout).observe(twin);

  function mount(prefix) {
    const root = document.getElementById(prefix);
    if (!root) return null;
    const clip = document.getElementById(prefix + "-clip"), panel = document.getElementById(prefix + "-panel"), tab = document.getElementById(prefix + "-tab");
    const grids = Array.from(root.querySelectorAll("[data-group]"));
    const items = (grid) => Array.from(grid.querySelectorAll(ITEM));
    const mySources = () => grids.flatMap((grid) => Array.from(grid.querySelectorAll(SRC)));
    const CAP = Number(root.dataset.cap) || 0;  // 0: no cap; the one place the server says how many sources a question may span
    const RATE = Number(root.dataset.rate) || 1;  // the drawer sounds' speed: 1 for the selector, 1.5 for the Documents drawer
    const SIDE = root.dataset.side === "left";  // the Documents drawer: rolls out from the left edge, sized by width (layout())
    let open = false;

    // ---- sound ----------------------------------------------------------------------------------------------------------------------------------------------------------
    function loadClip(url) {
      if (!url || typeof window.Audio !== "function") return null;
      try {
        const audio = new window.Audio(url);
        audio.preload = "auto";
        audio.volume = VOLUME;
        if (RATE !== 1) audio.playbackRate = RATE;
        if (typeof audio.load === "function") audio.load();  // fetched now, so the first click has no lag
        return audio;
      } catch { return null; }
    }
    const clips = { open: loadClip(root.dataset.soundOpen), close: loadClip(root.dataset.soundClose) };
    function play(which) {
      const audio = clips[which];
      if (!audio || (window.MoabSound && !window.MoabSound.enabled())) return;
      try {
        audio.currentTime = 0;  // toggled again mid-clip: start over
        if (RATE !== 1) audio.playbackRate = RATE;  // a browser may reset the rate when it reloads the clip
        const started = audio.play();
        if (started && typeof started.catch === "function") started.catch(() => {});  // blocked or undecodable: silent, never an error
      } catch { /* silent */ }
    }

    // ---- roll -----------------------------------------------------------------------------------------------------------------------------------------------------------
    function setOpen(next) {
      open = next;
      root.dataset.open = String(open);
      tab.setAttribute("aria-expanded", String(open));
      if (open) panel.removeAttribute("inert"); else panel.setAttribute("inert", "");  // rolled away, the icons are neither seen nor reachable
      if (window.MoabDrawers) { if (open) window.MoabDrawers.opened(prefix, onEscape); else window.MoabDrawers.closed(prefix); }  // drawers.js: Escape closes the most recently opened
      layout();
    }
    // The viewer's own roll (tab or Escape): the sound goes with it. setOpen alone (first draw, running a saved view) stays silent. Each drawer rolls on its own: no other drawer is touched.
    function roll(next) {
      play(next ? "open" : "close");
      setOpen(next);
    }
    function onEscape() {  // Escape reached this drawer (it is the most recently opened): the same as its tab
      const inside = panel.contains(document.activeElement);
      roll(false);
      if (inside) tab.focus();  // the focused icon just went inert: keep the keyboard where it can continue
    }
    tab.addEventListener("click", () => roll(!open));

    // ---- toggle -----------------------------------------------------------------------------------------------------------------------------------------------------------
    root.addEventListener("click", (event) => {
      const item = within(event, SRC);
      if (!item) return;
      const docs = window.MoabDocuments;
      if (within(event, ".doc-x")) {  // a document's own x: delete the file and its staged data (documents.js asks the server); never a toggle
        event.stopPropagation();
        if (docs && docs.remove) docs.remove(item.dataset.doc, item.querySelector(".src-label").textContent);
        return;
      }
      if (item.dataset.held) { delete item.dataset.held; return; }  // the release that ended a hold is not a click
      if (!ready(item)) return;
      const turnOn = !on(item);
      const CAPS = Math.max(0, ...drawers.map((d) => d.cap));
      if (turnOn && CAPS) {  // the selection cap (integrations.services.SELECTION_CAP, drawn as data-cap): a source going on makes room by turning the earliest others off, in either drawer
        const others = sources().filter((other) => other !== item && ready(other) && on(other));
        for (const other of others.slice(0, Math.max(0, others.length - (CAPS - 1)))) other.setAttribute("aria-pressed", "false");
      }
      item.setAttribute("aria-pressed", String(turnOn));
      save();
    });
    root.addEventListener("keydown", (event) => {  // a document tile is a div with role=button: Enter and Space press it, as a button's would
      const item = within(event, ".src.doc");
      if (!item || event.target !== item || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); item.click(); }
      else if (event.key === "Delete") { event.preventDefault(); const x = item.querySelector(".doc-x"); if (x) x.click(); }
    });

    // ---- rearrange --------------------------------------------------------------------------------------------------------------------------------------------------------
    // Two items trade places; every other item stays where it is. Marker nodes hold the two slots while the pair is moved.
    function swap(a, b) {
      const parent = a.parentElement;
      if (!parent || b.parentElement !== parent || a === b) return false;
      const markA = document.createTextNode(""), markB = document.createTextNode("");
      parent.replaceChild(markA, a);
      parent.replaceChild(markB, b);
      parent.replaceChild(b, markA);
      parent.replaceChild(a, markB);
      return true;
    }
    let dragging = null;
    const sameRow = (item) => dragging && dragging !== item && dragging.parentElement === item.parentElement;
    root.addEventListener("dragstart", (event) => {
      const item = within(event, ITEM);
      if (!item) return;
      cancelHold();  // a press that moved is a drag, never a rename
      cancelTileHold();
      dragging = item;
      if (event.dataTransfer) { event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", item.dataset.key); }  // Firefox starts no drag without data
      setTimeout(() => item.classList.add("dragging"), 0);
    });
    const clearMarks = () => root.querySelectorAll(".dropmark, .dragging").forEach((node) => node.classList.remove("dropmark", "dragging"));
    root.addEventListener("dragend", () => { clearMarks(); dragging = null; layout(); });
    root.addEventListener("dragover", (event) => {
      const item = within(event, ITEM);
      if (!item || !sameRow(item)) return;  // no drop outside the dragged item's own row
      event.preventDefault();
      item.classList.add("dropmark");
    });
    root.addEventListener("dragleave", (event) => {
      const item = within(event, ITEM);
      if (item) item.classList.remove("dropmark");
    });
    root.addEventListener("drop", (event) => {
      const item = within(event, ITEM);
      if (!item) return;
      event.preventDefault();
      item.classList.remove("dropmark");
      if (sameRow(item) && swap(dragging, item)) save();
    });
    root.addEventListener("keydown", (event) => {
      const item = within(event, ITEM);
      if (!item || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
      const list = items(item.parentElement), at = list.indexOf(item), other = list[at + (event.key === "ArrowRight" ? 1 : -1)];
      event.preventDefault();
      if (other && swap(item, other)) { (item.querySelector(".view-label") || item).focus(); save(); }
    });

    // ---- integration tiles (#289) -----------------------------------------------------------------------------------------------------------------------------------------
    // Hold a tile still to rename it, as a saved view is renamed. The tile is a button, which cannot hold editable text in every browser, so the editor is an input laid over the tile's
    // label (a sibling of the tile in its row). Enter or blur keeps the name, Escape cancels; an empty name restores the default friendly name.
    const renamable = (item) => Boolean(item && item.dataset.defaultName);  // only an external integration's tile carries its default name: the suite apps' tiles never do
    let tileHold = null;  // the pending press on a tile: {timer, x, y, item}
    function cancelTileHold() { if (tileHold) { clearTimeout(tileHold.timer); tileHold = null; } }

    function beginTileRename(item) {
      if (!renamable(item) || item.classList.contains("renaming")) return;
      const label = item.querySelector(".src-label"), original = label.textContent, grid = item.parentElement;
      const input = document.createElement("input");
      input.type = "text"; input.className = "src-edit"; input.maxLength = MAX_NAME; input.value = original; input.setAttribute("aria-label", "Name for this data source (empty restores the default)");
      input.style.left = item.offsetLeft + "px"; input.style.top = item.offsetTop + "px"; input.style.width = item.offsetWidth + "px";
      item.classList.add("renaming");
      item.draggable = false;
      grid.append(input);
      input.focus();
      input.select();
      let finished = false;
      function finish(keep) {
        if (finished) return;
        finished = true;
        input.remove();
        item.classList.remove("renaming");
        item.draggable = true;
        if (!keep) return;
        const typed = input.value.replace(/\s+/g, " ").trim().slice(0, MAX_NAME), name = typed || item.dataset.defaultName;  // empty: back to the default
        if (name === original) return;
        label.textContent = name;
        const mono = item.querySelector(".mono");
        if (mono) mono.textContent = name.slice(0, 2);
        save();
      }
      input.addEventListener("keydown", (event) => {
        event.stopPropagation();  // an Escape here cancels the rename, it does not roll the panel up
        if (event.key === "Enter") { event.preventDefault(); finish(true); item.focus(); }
        else if (event.key === "Escape") { event.preventDefault(); finish(false); item.focus(); }
      });
      input.addEventListener("blur", () => finish(true));
    }
    root.addEventListener("pointerdown", (event) => {
      const item = within(event, SRC);
      if (item) delete item.dataset.held;  // a fresh press: whatever an earlier hold left behind is over
      if (!renamable(item) || item.classList.contains("renaming") || (event.button !== undefined && event.button !== 0)) return;
      cancelTileHold();
      tileHold = { x: event.clientX, y: event.clientY, item, timer: setTimeout(() => { const held = tileHold && tileHold.item; tileHold = null; if (held) { held.dataset.held = "1"; beginTileRename(held); } }, HOLD_MS) };
    });
    root.addEventListener("pointermove", (event) => {
      if (tileHold && Math.hypot(event.clientX - tileHold.x, event.clientY - tileHold.y) > HOLD_SLOP) cancelTileHold();  // press-and-move is a drag
    });
    for (const type of ["pointerup", "pointercancel", "pointerleave"]) root.addEventListener(type, cancelTileHold);
    root.addEventListener("keydown", (event) => {
      const item = within(event, SRC);
      if (event.key !== "F2" || !renamable(item) || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      event.preventDefault();
      beginTileRename(item);
    });

    // ---- saved views ------------------------------------------------------------------------------------------------------------------------------------------------------
    const views = document.getElementById(prefix + "-views"), emptyNote = document.getElementById("views-empty");
    const pins = () => window.MoabPins;
    const labelOf = (view) => view.querySelector(".view-label");
    const viewIsEditing = (view) => view.classList.contains("renaming");
    let hold = null;  // the pending press-and-hold: {timer, x, y}
    function cancelHold() { if (hold) { clearTimeout(hold.timer); hold = null; } }

    function run(view) {
      if (!window.MoabShell || !window.MoabShell.openPin) return;
      setOpen(false);  // running a saved view rolls the panel up
      window.MoabShell.openPin(view.dataset.key, labelOf(view).textContent);
    }

    function selectAll(node) {
      const selection = window.getSelection && window.getSelection();
      if (!selection || !document.createRange) return;
      const range = document.createRange();
      range.selectNodeContents(node);
      selection.removeAllRanges();
      selection.addRange(range);
    }

    // Inline rename: the label itself becomes editable. Enter or blur keeps it (when it changed and is not empty), Escape puts the old words back.
    function beginRename(view) {
      if (viewIsEditing(view)) return;
      const label = labelOf(view), original = label.textContent;
      view.classList.add("renaming");
      view.draggable = false;
      label.contentEditable = "true";
      label.removeAttribute("role");
      label.focus();
      selectAll(label);
      let finished = false;
      function finish(keep) {
        if (finished) return;
        finished = true;
        label.removeEventListener("keydown", onKey);
        label.removeEventListener("blur", onBlur);
        label.contentEditable = "false";
        label.setAttribute("role", "button");
        view.classList.remove("renaming");
        view.draggable = true;
        const title = label.textContent.replace(/\s+/g, " ").trim().slice(0, 120);
        label.textContent = original;  // until the server has kept the new name, the old one stands
        if (!keep || !title || title === original) return;
        label.textContent = title;
        if (!pins() || !pins().rename) { label.textContent = original; return; }
        pins().rename(view.dataset.key, title).then((ok) => { if (!ok) label.textContent = original; });
      }
      function onKey(event) {
        event.stopPropagation();  // an Escape here cancels the rename, it does not roll the panel up
        if (event.key === "Enter") { event.preventDefault(); finish(true); label.blur(); }
        else if (event.key === "Escape") { event.preventDefault(); finish(false); label.blur(); }
      }
      function onBlur() { finish(true); }
      label.addEventListener("keydown", onKey);
      label.addEventListener("blur", onBlur);
    }

    function viewHandlers() {
      if (!views) return;
      // One press per pointer. A single slot cannot tell two fingers apart: the second × overwrites it, and the first finger's release then settles the second press and leaves the first card undraggable (#506 review).
      const xPress = new Map();  // pointerId -> a primary press that started on that pointer's saved view's x
      const ateX = new Set();    // pointerIds whose following click must not run the view or remove: that pointer's pointerup already did, or the pointer left the x
      // Capture retargets the click at the x. The coordinates are where the pointer is: a heading remeasure can move the x while a still pointer stays put.
      const overX = (event, view) => {
        const button = view.querySelector(".view-x");
        const under = document.elementFromPoint && document.elementFromPoint(event.clientX, event.clientY);
        return !!(button && under && button.contains(under));
      };
      const endPress = (event) => {
        if (!xPress.has(event.pointerId)) return null;
        const press = xPress.get(event.pointerId);
        xPress.delete(event.pointerId);
        return press;
      };
      views.addEventListener("pointerdown", (event) => {
        const label = within(event, ".view-label"), view = within(event, ".view"), button = within(event, ".view-x");
        if (view) delete view.dataset.held;  // a fresh press: whatever an earlier hold left behind is over
        if (button && view && (event.button === undefined || event.button === 0)) {
          // The card is draggable, and a layout shift between down and up (the games drawer remeasuring a heading) moves the x out from under the pointer. The click is then retargeted and never removes. Capture the pointer and decide on pointerup from where the pointer itself is.
          xPress.set(event.pointerId, { view, x: event.clientX, y: event.clientY, draggable: view.draggable });
          view.draggable = false;
          if (typeof button.setPointerCapture === "function" && event.pointerId !== undefined) {
            try { button.setPointerCapture(event.pointerId); } catch { /* the pointer ended already */ }
          }
          return;
        }
        if (!label || !view || viewIsEditing(view) || (event.button !== undefined && event.button !== 0)) return;
        cancelHold();
        hold = { x: event.clientX, y: event.clientY, view, timer: setTimeout(() => { const held = hold && hold.view; hold = null; if (held) { held.dataset.held = "1"; beginRename(held); } }, HOLD_MS) };
      });
      views.addEventListener("pointermove", (event) => {
        if (hold && Math.hypot(event.clientX - hold.x, event.clientY - hold.y) > HOLD_SLOP) cancelHold();  // press-and-move is a drag
      });
      for (const type of ["pointerup", "pointercancel", "pointerleave"]) views.addEventListener(type, cancelHold);
      views.addEventListener("pointerup", (event) => {
        const press = endPress(event);
        if (!press || !press.view.isConnected) return;
        press.view.draggable = press.draggable;
        const moved = Math.hypot(event.clientX - press.x, event.clientY - press.y) > HOLD_SLOP;
        ateX.add(event.pointerId);
        const id = event.pointerId;
        setTimeout(() => { ateX.delete(id); }, 0);  // click is dispatched after pointerup, still in this turn
        if (moved && !overX(event, press.view)) return;  // the pointer left the x: capture would still deliver the click there, and that click must not remove
        if (pins() && pins().remove) pins().remove(press.view.dataset.key);
      });
      views.addEventListener("pointercancel", (event) => {
        const press = endPress(event);
        if (press && press.view.isConnected) press.view.draggable = press.draggable;
      });
      views.addEventListener("click", (event) => {
        const view = within(event, ".view");
        const id = event.pointerId;
        // A click with no pointer id is the older mouse path: it is the one click that follows the only press this turn.
        let eaten = false;
        if (id !== undefined) eaten = ateX.delete(id);
        else if (ateX.size) eaten = ateX.delete(ateX.values().next().value);
        if (eaten) { if (view) event.stopPropagation(); return; }  // this pointer's pointerup already settled the press: do not remove again, and do not run the view
        if (!view) return;
        if (within(event, ".view-x")) {
          event.stopPropagation();
          if (pins() && pins().remove) pins().remove(view.dataset.key);  // keyboard, or a click with no captured press (a press removes on pointerup)
          return;
        }
        if (view.dataset.held) { delete view.dataset.held; return; }  // the release that ended a hold is not a click
        if (viewIsEditing(view)) return;
        run(view);
      });
      views.addEventListener("keydown", (event) => {
        const label = within(event, ".view-label"), view = within(event, ".view");
        if (!label || !view || viewIsEditing(view) || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
        if (event.key === "Enter" || event.key === " ") { event.preventDefault(); run(view); }
        else if (event.key === "F2") { event.preventDefault(); beginRename(view); }
      });
    }
    viewHandlers();

    // The shelf changed (a response pinned, a view removed or renamed, anywhere): draw the saved views to match. Views already here keep their places, new ones come last.
    // A card's logo row (#292): one mark per source the view spans, copied from that source's own tile in the panel above (the same logo, or the monogram when it has none, and the same colour
    // tint), so the cards always match the icons. A source with no tile here (one this viewer cannot see) draws nothing.
    function marksFor(keys) {
      const row = document.createElement("span");
      row.className = "view-marks";
      for (const key of Array.from(new Set(keys || []))) {
        const tile = sources().find((item) => item.dataset.key === key);
        if (!tile) continue;
        const mark = document.createElement("span"), art = tile.querySelector("img"), mono = tile.querySelector(".mono"), paper = tile.querySelector(".doc-icon");
        mark.className = "view-mark"; mark.dataset.hue = tile.dataset.hue || "7"; mark.dataset.source = key;
        const label = tile.querySelector(".src-label");
        if (label) mark.setAttribute("title", label.textContent);
        if (paper) { mark.classList.add("view-mark-doc"); mark.append(paper.cloneNode(true)); }  // a document's mark is its own paper icon (#321)
        else if (art) { const img = document.createElement("img"); img.src = art.getAttribute("src"); img.alt = ""; img.width = 16; img.height = 16; img.draggable = false; if (art.classList.contains("on-dark")) img.className = "on-dark"; mark.append(img); }
        else if (mono) { const letters = document.createElement("span"); letters.className = "mono"; letters.setAttribute("aria-hidden", "true"); letters.textContent = mono.textContent; mark.append(letters); }
      row.append(mark);
      }
      return row;
    }
    function drawViews(shelf) {
      if (!views) return;
      const mine = shelf;  // every pin files in the selector's Pinned Views (#425); the Documents drawer has no views container, so only the selector gets here
      const byId = new Map(mine.map((pin) => [String(pin.id), pin]));
      for (const view of Array.from(views.querySelectorAll(".view"))) {
        const pin = byId.get(view.dataset.key);
        if (!pin) { view.remove(); continue; }
        byId.delete(view.dataset.key);
        view.dataset.state = pin.state;
        if (pin.note) view.setAttribute("title", pin.note); else view.removeAttribute("title");
        if (!viewIsEditing(view) && labelOf(view).textContent !== pin.title) labelOf(view).textContent = pin.title;
        view.querySelector(".view-x").setAttribute("aria-label", "Remove saved view: " + pin.title);
      }
      for (const pin of byId.values()) {
        const view = document.createElement("span"), label = document.createElement("span"), x = document.createElement("button");
        view.className = "view"; view.draggable = true; view.dataset.key = String(pin.id); view.dataset.state = pin.state;
        if (pin.note) view.setAttribute("title", pin.note);
        label.className = "view-label"; label.setAttribute("role", "button"); label.setAttribute("tabindex", "0"); label.setAttribute("title", "Run this view. Hold to rename"); label.textContent = pin.title;
        x.type = "button"; x.className = "view-x"; x.setAttribute("title", "Remove"); x.setAttribute("aria-label", "Remove saved view: " + pin.title);
        x.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
        view.append(marksFor(pin.sources), label, x);
        views.insertBefore(view, emptyNote);
      }
      if (emptyNote) emptyNote.hidden = mine.length > 0;
      layout();  // the row may have grown or shrunk
    }
    if (views && pins() && pins().subscribe) pins().subscribe(drawViews);

    // ---- the drawer's handle for the page ---------------------------------------------------------------------------------------------------------------------------------
    const self = { prefix, root, panel, clip, tab, grids, side: SIDE, cap: CAP, sources: mySources, isOpen: () => open, setOpen };
    drawers.push(self);
    return self;
  }

  // Redraw one group's tiles from server-rendered HTML (the Documents drawer's file grid after an upload, or a delete, documents.js): which tiles are ON survives the redraw (a tile
  // that is gone drops out of the selection, and that is saved), and the panel is re-measured.
  function replaceGroup(group, html) {
    for (const d of drawers) {
      const grid = d.grids.find((g) => g.dataset.group === group);
      if (!grid) continue;
      const pressed = new Set(Array.from(grid.querySelectorAll(SRC)).filter(on).map((item) => item.dataset.key));
      grid.innerHTML = html;
      const kept = new Set();
      for (const item of grid.querySelectorAll(SRC)) if (pressed.has(item.dataset.key)) { item.setAttribute("aria-pressed", "true"); kept.add(item.dataset.key); }
      layout();
      renderTiles();
      if (kept.size !== pressed.size) save();  // a document that was on is gone
      return true;
    }
    return false;
  }

  mount("selector");
  mount("documents");
  layout();
  renderTiles();
  const nameOf = (key, fallback) => { const item = sources().find((i) => i.dataset.key === key); const label = item && item.querySelector(".src-label"); return label ? label.textContent : fallback !== undefined ? fallback : key; };
  window.MoabSelection = { keys, cap: () => Math.max(0, ...drawers.map((d) => d.cap)), nameOf, replaceGroup, renderTiles, drawer: (prefix) => drawers.find((d) => d.prefix === prefix) || null };
})();
