// The three drawers' shared bookkeeping (#341): which drawers are open, and in what order they were opened. The app drawer (selector.js), the Documents drawer on the left (selector.js, mounted
// from the same code) and the Mental Break games drawer on the right (mentalbreak.js) are independent: each one's own tab opens and closes it, and opening or closing one never touches another.
// The one thing they share is Escape, which closes the drawer opened most recently. This file is only that: a stack and one key listener. It draws, rolls and plays nothing.
//   - A drawer calls opened(id, close) whenever it is open (however it came to be) and closed(id) whenever it is shut. `close` is the drawer's own viewer-action close (sound included), so Escape
//     behaves exactly like pressing its tab.
//   - Escape closes the top of the stack, and only that: a second Escape closes the next. A key a control has already taken (a rename in progress stops it at the field; the monitor powering off stops it in the capture phase) never reaches this listener.
// window.MoabDrawers.order() lists the open drawers, oldest first (for tests).
(function () {
  const stack = [];  // [{ id, close }], oldest first
  const drop = (id) => { const at = stack.findIndex((entry) => entry.id === id); if (at !== -1) stack.splice(at, 1); };
  function opened(id, close) {
    drop(id);  // opened again: it is the newest
    stack.push({ id, close });
  }
  function closed(id) { drop(id); }
  // #404: a side panel's top hangs --side-drop lower and its bottom stays, so it is --side-drop shorter and its last stretch can scroll where it never did. A classic scrollbar that came with that would take its
  // width and re-wrap the shelf (move the bottom, move the pulls), so the panel keeps the scrollbar it always had: it shows one only where the panel, as it was before the drop (--side-drop 0), already scrolled.
  // Where it did not, `mb-fits` hides the bar (the panel's .drawer-body, the one thing that scrolls since #438, still scrolls by wheel, touch and keys) and the content keeps its full width. Measured synchronously, before anything is painted.
  function settle(panel) {
    if (!panel || !panel.classList || !panel.style || typeof panel.style.setProperty !== "function" || typeof panel.scrollHeight !== "number") return;
    panel.classList.remove("mb-fits");
    panel.style.setProperty("--side-drop", "0px");
    const body = (typeof panel.querySelector === "function" && panel.querySelector(".drawer-body")) || panel;  // #438: the interior scrolls, not the frame
    const scrolled = body.scrollHeight > body.clientHeight + 1;
    panel.style.removeProperty("--side-drop");
    if (!scrolled) panel.classList.add("mb-fits");
  }
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !stack.length) return;
    stack[stack.length - 1].close();
  });
  window.MoabPanelBar = { settle };  // not part of the Escape bookkeeping: its own name, so arcade.js (never in the Escape order) can use it without touching MoabDrawers
  window.MoabDrawers = { opened, closed, order: () => stack.map((entry) => entry.id) };
})();
