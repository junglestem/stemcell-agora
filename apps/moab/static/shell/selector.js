// Shared source selection, documents and pinned view controls for the Orient pages.
(function () {
  if (!window.MoabBind) return;
  const signal = window.MoabBind("selector");
  const drawers = [];  // every drawer on the page: the selector, and (#321) the Documents drawer
  const MAX_NAME = 60;  // the longest name a tile may be given (services.MAX_NAME)
  const HOLD_MS = 550, HOLD_SLOP = 4;  // how long a still press on a saved view's label takes to begin a rename, and how far a press may drift and still count as still
  const SRC = ".src[data-key]";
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
    const picked = sources().filter((item) => ready(item) && on(item)).reverse();
    const baseline = document.getElementById("scope-baseline");
    const isDefault = picked.length === 0;
    if (baseline) {
      baseline.setAttribute("aria-pressed", String(isDefault));
      if (isDefault) {
        baseline.setAttribute("aria-current", "true");
        picked.push(baseline);
      } else {
        baseline.removeAttribute("aria-current");
      }
    }
    const tagKey = (item) => item.dataset.key || "";
    const have = new Map(Array.from(stack.children).map((li) => [li.dataset.key, li]));
    const wanted = new Set(picked.map(tagKey));
    for (const [key, li] of have) if (!wanted.has(key)) { li.remove(); have.delete(key); }
    picked.forEach((item, at) => {
      const isBaseline = item === baseline, key = tagKey(item), name = labelOf(item);
      let li = have.get(key);
      if (!li) {
        li = document.createElement("li");
        const text = document.createElement("span");
        li.className = "ctx-tile"; li.dataset.key = key;
        text.className = "ctx-label";
        li.append(text);
        if (!isBaseline) {
          const x = document.getElementById("context-remove-control").content.firstElementChild.cloneNode(true);
          li.append(x);
        }
      }
      li.dataset.cat = isBaseline ? "suite" : categoryOf(item);
      li.setAttribute("title", name);
      li.firstChild.textContent = name;
      if (!isBaseline) {
        li.lastChild.title = "Remove " + name + " from the selection";
        li.lastChild.setAttribute("aria-label", li.lastChild.title);
      }
      if (stack.children[at] !== li) stack.insertBefore(li, stack.children[at] || null);
    });
    stack.hidden = picked.length === 0;
    stack.dispatchEvent(new Event("contextchange"));
  }
  if (stack) stack.addEventListener("click", (event) => {  // a tile's x: the same deselection as un-picking it in its drawer
    const x = within(event, ".ctx-x"), li = within(event, ".ctx-tile");
    if (!x || !li) return;
    const item = sources().find((source) => source.dataset.key === li.dataset.key);
    const at = Array.from(stack.children).indexOf(li);
    if (item) {
      const key = li.dataset.key;
      const name = item.querySelector(".src-label").textContent;
      item.setAttribute("aria-pressed", "false");
      save();
      window.abosUndo(`Removed ${name} from the selection.`, () => {
        const available = sources().find((source) => source.dataset.key === key && ready(source));
        const cap = window.MoabSelection.cap();
        if (!available || (!on(available) && cap && sources().filter((source) => ready(source) && on(source)).length >= cap)) {
          throw new Error("The selection cannot be restored");
        }
        available.setAttribute("aria-pressed", "true");
        save();
      });
    }
    const next = stack.children[Math.min(at, stack.children.length - 1)], where = next?.querySelector(".ctx-x") || document.getElementById("question");
    if (where && where.focus) where.focus();  // the keyboard stays in the stack, or goes back to the question box when it is empty
  });

  function save() {
    renderTiles();
  }

  // shell.js holdContext is the one navigation guard. It reads a pending Apps order from here.
  // This script loads first, so the click listener that navigates stays in shell.js.
  let readPendingOrder = () => null;

  function mount(prefix) {
    const root = document.getElementById(prefix);
    if (!root) return null;
    const clip = document.getElementById(prefix + "-clip"), panel = document.getElementById(prefix + "-panel"), tab = document.getElementById(prefix + "-tab");
    const grids = Array.from(root.querySelectorAll("[data-group]"));
    const items = (grid) => Array.from(grid.querySelectorAll(SRC));
    const mySources = () => grids.flatMap((grid) => Array.from(grid.querySelectorAll(SRC)));
    const CAP = Number(root.dataset.cap) || 0;  // 0: no cap; the one place the server says how many sources a question may span
    let open = false;

    const card = root.closest("#scope-card");
    function setOpen(next) {
      open = card ? true : next;
      root.dataset.open = String(open);
      if (tab) tab.setAttribute("aria-expanded", String(open));
      if (panel) {
        panel.hidden = !open;
        panel.inert = !open;
      }
      if (card && typeof card.showModal === "function") {
        if (next && !card.open) openScope(card);
        else if (!next && card.open) card.close();
      }
    }
    if (tab) tab.addEventListener("click", () => setOpen(!open));
    root.addEventListener("keydown", event => {
      if (event.key === "Escape" && open && !card) {
        setOpen(false);
        if (tab) tab.focus();
      }
    });

    // ---- toggle -----------------------------------------------------------------------------------------------------------------------------------------------------------
    root.addEventListener("click", (event) => {
      const item = within(event, SRC);
      if (!item) return;
      const docs = window.MoabDocuments;
      if (within(event, ".abos-delete")) {  // a document's trashcan: delete the file and its staged data (documents.js asks the server); never a toggle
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
      window.MoabShell?.closePin();
      item.setAttribute("aria-pressed", String(turnOn));
      save();
    });
    root.addEventListener("keydown", (event) => {  // a document tile is a div with role=button: Enter and Space press it, as a button's would
      const item = within(event, ".src.doc");
      if (!item || event.target !== item || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); item.click(); }
      else if (event.key === "Delete") { event.preventDefault(); const x = item.querySelector(".abos-delete"); if (x) x.click(); }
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
    // One Apps order at a time while the viewer stays, so a slow earlier save cannot land last.
    // Each order takes the next seq. The server keeps the highest, so an earlier response can
    // still arrive after a later order. A steady save is not keepalive: unload cancels it, and the
    // next Apps page reads the preference row. Ordinary links and sign-out wait in shell.js
    // holdContext, together with a selection save. An uncontrolled leave cannot wait, so pagehide
    // sends the latest order again with keepalive.
    const orderGrid = grids.find((grid) => grid.dataset.orderUrl);
    let orderSeq = 0, desiredOrder = null, desiredSeq = 0, sentSeq = 0, acknowledgedSeq = 0, inflight = null, lastSaveFailed = false;
    function nextOrderSeq() {
      const now = Date.now();
      orderSeq = now > orderSeq ? now : orderSeq + 1;
      return orderSeq;
    }
    const orderKey = (order) => JSON.stringify(order || []);
    function postOrder(order, seq, keepalive) {
      const csrf = document.querySelector('meta[name="csrf-token"]').content;
      return fetch(orderGrid.dataset.orderUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ values: { apps_order: order }, seq }),
        keepalive: Boolean(keepalive),
      });
    }
    function finishOrder(order, seq, ok) {
      if (inflight && inflight.seq === seq) inflight = null;
      const current = orderKey(order) === orderKey(desiredOrder);
      if (!ok) {
        // A keepalive copy of this same save may already have landed. Do not treat that as a newer order failing.
        if (current && acknowledgedSeq < seq) lastSaveFailed = true;
        else if (!current) writeOrder();
        return false;
      }
      if (seq >= acknowledgedSeq) {
        acknowledgedSeq = seq;
        if (current) lastSaveFailed = false;
      }
      writeOrder();
      return true;
    }
    // `own` is false when the latest order goes out while an earlier save is still in flight.
    // That send must not take over `inflight`: the page is still waiting on the first request.
    function sendOrder(order, seq, keepalive, own) {
      if (own) {
        inflight = { seq };
        lastSaveFailed = false;
      }
      sentSeq = Math.max(sentSeq, seq);
      const done = postOrder(order, seq, keepalive).then((response) => {
        const ok = response.ok;
        if (!ok) console.error(new Error("Could not save Apps order"));
        if (own) return finishOrder(order, seq, ok);
        const current = orderKey(order) === orderKey(desiredOrder);
        if (ok && seq >= acknowledgedSeq) {
          acknowledgedSeq = seq;
          if (current) lastSaveFailed = false;
        } else if (!ok && current && acknowledgedSeq < seq) lastSaveFailed = true;
        return ok;
      }, (error) => {
        console.error(error);
        if (own) return finishOrder(order, seq, false);
        if (orderKey(order) === orderKey(desiredOrder) && acknowledgedSeq < seq) lastSaveFailed = true;
        return false;
      });
      if (own && inflight && inflight.seq === seq) inflight.done = done;
      return done;
    }
    function writeOrder() {
      if (!orderGrid || inflight || desiredOrder === null) return;
      if (acknowledgedSeq >= desiredSeq && !lastSaveFailed) return;
      if (desiredSeq <= sentSeq && !lastSaveFailed) return;
      sendOrder(desiredOrder, desiredSeq, false, true);
    }
    // A newer order has not been put on the wire. One that is already in flight is not unsent:
    // leaving still has to wait for it, because that request has no keepalive and unload cancels it.
    function latestUnsent() {
      if (!orderGrid || desiredSeq === 0) return false;
      if (inflight && inflight.seq === desiredSeq) return false;
      if (desiredSeq <= sentSeq && !lastSaveFailed) return false;
      if (acknowledgedSeq >= desiredSeq && !lastSaveFailed) return false;
      return true;
    }
    function uncommitted() {
      if (!orderGrid || desiredSeq === 0) return false;
      return !(acknowledgedSeq >= desiredSeq && !lastSaveFailed);
    }
    function deliverLatest(keepalive) {
      return sendOrder(desiredOrder, desiredSeq, keepalive, !inflight);
    }
    // The promise shell.js waits on. Null when the server already has the order on screen.
    // The latest unsent order goes out now, including while an earlier save is still in flight.
    function orderHold() {
      if (!uncommitted()) return null;
      const flight = inflight;
      const pending = latestUnsent() || !flight || flight.seq !== desiredSeq || !flight.done
        ? deliverLatest(true)
        : flight.done;
      return pending.then(() => {
        if (!uncommitted()) return;
        return deliverLatest(true).then(() => undefined, () => undefined);
      }, () => undefined);
    }
    function saveSwap(item) {
      save();
      if (!orderGrid || item.parentElement !== orderGrid) return;
      const order = items(orderGrid).map((tile) => tile.dataset.key);
      if (orderKey(order) !== orderKey(desiredOrder)) lastSaveFailed = false;
      desiredOrder = order;
      desiredSeq = nextOrderSeq();
      writeOrder();
    }
    if (orderGrid) {
      readPendingOrder = orderHold;
      window.addEventListener("pagehide", () => {
        if (uncommitted()) deliverLatest(true);
      }, {signal});
    }

    let dragging = null;
    const sameRow = (item) => dragging && dragging !== item && dragging.parentElement === item.parentElement;
    root.addEventListener("dragstart", (event) => {
      const item = within(event, SRC);
      if (!item) return;
      cancelTileHold();
      dragging = item;
      if (event.dataTransfer) { event.dataTransfer.effectAllowed = "move"; event.dataTransfer.setData("text/plain", item.dataset.key); }  // Firefox starts no drag without data
      setTimeout(() => item.classList.add("dragging"), 0);
    });
    const clearMarks = () => root.querySelectorAll(".dropmark, .dragging").forEach((node) => node.classList.remove("dropmark", "dragging"));
    root.addEventListener("dragover", (event) => {
      const item = within(event, SRC);
      if (!item || !sameRow(item)) return;  // no drop outside the dragged item's own row
      event.preventDefault();
      item.classList.add("dropmark");
    });
    root.addEventListener("dragleave", (event) => {
      const item = within(event, SRC);
      if (item) item.classList.remove("dropmark");
    });
    root.addEventListener("drop", (event) => {
      const item = within(event, SRC);
      if (!item) return;
      event.preventDefault();
      item.classList.remove("dropmark");
      if (sameRow(item) && swap(dragging, item)) saveSwap(item);
    });
    root.addEventListener("keydown", (event) => {
      const item = within(event, SRC);
      if (!item || !event.altKey || event.ctrlKey || event.metaKey || event.shiftKey || (event.key !== "ArrowLeft" && event.key !== "ArrowRight")) return;
      const list = items(item.parentElement), at = list.indexOf(item), other = list[at + (event.key === "ArrowRight" ? 1 : -1)];
      event.preventDefault();
      if (other && swap(item, other)) { (item.querySelector(".view-label") || item).focus(); saveSwap(item); }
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
      const suffix = item.dataset.nameSuffix || "";
      const input = document.createElement("input");
      input.type = "text"; input.className = "src-edit"; input.maxLength = MAX_NAME; input.value = original.slice(0, original.length - suffix.length); input.setAttribute("aria-label", "Name for this data source (empty restores the default)");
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
        const typed = input.value.replace(/\s+/g, " ").trim().slice(0, MAX_NAME), name = (typed || item.dataset.defaultName) + suffix;  // empty: back to the default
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

    // ---- the drawer's handle for the page ---------------------------------------------------------------------------------------------------------------------------------
    const self = { prefix, root, panel, clip, tab, grids, cap: CAP, sources: mySources, isOpen: () => open, setOpen };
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
      window.ABOSLocalTime?.localize(grid);
      const kept = new Set();
      for (const item of grid.querySelectorAll(SRC)) if (pressed.has(item.dataset.key)) { item.setAttribute("aria-pressed", "true"); kept.add(item.dataset.key); }
      renderTiles();
      if (kept.size !== pressed.size) save();  // a document that was on is gone
      return true;
    }
    return false;
  }

  function mountPinnedViews() {
    const views = document.getElementById("pinned-views"), emptyNote = document.getElementById("views-empty");
    if (!views) return;
    const pins = () => window.MoabPins;
    const labelOf = (view) => view.querySelector(".view-label");
    const viewIsEditing = (view) => view.classList.contains("renaming");
    let hold = null;  // the pending press-and-hold: {timer, x, y}
    function cancelHold() { if (hold) { clearTimeout(hold.timer); hold = null; } }

    function run(view) {
      if (!window.MoabShell) return;
      const title = labelOf(view).textContent;
      views.closest("dialog").close();
      if (view.dataset.system === "true" && window.MoabShell.openTemplate) {
        window.MoabShell.openTemplate(view.dataset.key, title);
        return;
      }
      if (!window.MoabShell.openPin) return;
      window.MoabShell.openPin(view.dataset.key, title);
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
      if (view.dataset.system === "true" || viewIsEditing(view)) return;
      const label = labelOf(view), original = label.textContent;
      view.classList.add("renaming");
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
          xPress.set(event.pointerId, { view, x: event.clientX, y: event.clientY });
          if (typeof button.setPointerCapture === "function" && event.pointerId !== undefined) {
            try { button.setPointerCapture(event.pointerId); } catch { /* the pointer ended already */ }
          }
          return;
        }
        if (!label || !view || view.dataset.system === "true" || viewIsEditing(view) || (event.button !== undefined && event.button !== 0)) return;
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
        const moved = Math.hypot(event.clientX - press.x, event.clientY - press.y) > HOLD_SLOP;
        ateX.add(event.pointerId);
        const id = event.pointerId;
        setTimeout(() => { ateX.delete(id); }, 0);  // click is dispatched after pointerup, still in this turn
        if (moved && !overX(event, press.view)) return;  // the pointer left the x: capture would still deliver the click there, and that click must not remove
        if (pins() && pins().remove) pins().remove(press.view.dataset.key);
      });
      views.addEventListener("pointercancel", (event) => {
        endPress(event);
      });
      views.addEventListener("click", (event) => {
        if (within(event, ".shell-checkbox")) return;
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

    pins().subscribe((shelf) => {
      const existing = new Map(Array.from(views.querySelectorAll(".view"), view => [view.dataset.key, view]));
      const template = document.getElementById("pin-card-template");
      const baseline = document.getElementById("scope-baseline");
      const icons = new Map(Array.from(document.querySelectorAll("#selector-integrations .src, #documents-files .src"), row =>
        [row.dataset.key || row.dataset.context, row.querySelector("img, .mono, .doc-icon")]));
      for (const pin of shelf) {
        const key = String(pin.id);
        let view = existing.get(key);
        existing.delete(key);
        if (!view) {
          view = template.content.firstElementChild.cloneNode(true);
          view.dataset.key = key;
          const marks = view.querySelector(".view-marks");
          for (const source of pin.sources.length ? pin.sources : [baseline?.dataset.context]) {
            const icon = icons.get(source);
            if (icon) marks.append(icon.cloneNode(true));
          }
          views.insertBefore(view, emptyNote);
        }
        view.dataset.state = pin.state;
        if (pin.system) view.dataset.system = "true";
        else delete view.dataset.system;
        if (pin.note) view.title = pin.note;
        else view.removeAttribute("title");
        if (!viewIsEditing(view)) labelOf(view).textContent = pin.title;
        let badge = view.querySelector(".badge");
        if (pin.system) {
          if (!badge) {
            badge = document.createElement("span");
            badge.className = "badge";
            labelOf(view).insertAdjacentElement("afterend", badge);
          }
          badge.textContent = pin.label || "System";
          view.querySelector(".view-x")?.remove();
        } else if (badge) {
          badge.remove();
        }
        const remove = view.querySelector(".view-x");
        if (remove) {
          remove.title = "Remove saved view: " + pin.title;
          remove.setAttribute("aria-label", remove.title);
        }
      }
      for (const view of existing.values()) view.remove();
      emptyNote.hidden = shelf.length > 0;
      const result = document.getElementById("pinned-result");
      const active = shelf.find(pin => String(pin.id) === result.dataset.pin);
      if (active) result.querySelector("h2").textContent = active.title;
      else if (!result.hidden) window.MoabShell.closePin();
    });
  }

  function openScope(card) {
    const active = sources().filter(item => ready(item) && on(item)).at(-1);
    const selected = document.getElementById("pinned-result").dataset.pin
      ? document.getElementById("scope-pins")
      : active?.closest(".scope-section") || document.getElementById("scope-apps");
    for (const section of card.querySelectorAll(".scope-section")) section.open = section === selected;
    card.showModal();
  }

  mountPinnedViews();
  const selector = mount("selector");
  const documents = mount("documents");
  const panel = selector?.root.dataset.initialPanel || documents?.root.dataset.initialPanel;
  if (panel === "source") (selector || documents)?.setOpen(true);
  const opener = document.getElementById("open-scope");
  const card = document.getElementById("scope-card");
  if (opener && card) opener.addEventListener("click", () => { if (!card.open) openScope(card); });
  const baseline = document.getElementById("scope-baseline");
  function selectSources(selected) {
    let changed = false;
    for (const item of sources()) {
      const pressed = ready(item) && selected.includes(item.dataset.key);
      if (pressed === on(item)) continue;
      item.setAttribute("aria-pressed", String(pressed));
      changed = true;
    }
    if (changed) save();
  }
  function selectOnly(target) {
    window.MoabShell.closePin();
    for (const item of sources()) item.setAttribute("aria-pressed", String(item === target));
    save();
  }
  baseline?.addEventListener("click", () => selectOnly(baseline));
  function cycle(step) {
    if (!baseline) return;
    const options = [baseline, ...sources().filter(ready)];
    const current = options.findLastIndex(on);
    selectOnly(options[(current + step + options.length) % options.length]);
  }
  renderTiles();
  const nameOf = (key, fallback) => { const item = sources().find((i) => i.dataset.key === key); const label = item && item.querySelector(".src-label"); return label ? label.textContent : fallback !== undefined ? fallback : key; };
  window.MoabSelection = {
    keys, cycle, selectSources, cap: () => Math.max(0, ...drawers.map((d) => d.cap)), nameOf, replaceGroup, renderTiles,
    drawer: (prefix) => drawers.find((d) => d.prefix === prefix) || null,
    pendingOrderHold() { return readPendingOrder(); },
  };
})();
