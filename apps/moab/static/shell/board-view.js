// The board view (#362, WS11: answer to board graduation). A pinned view opened from the app drawer's Pinned Views, or an answer expanded with its Expand control, is drawn here: full screen
// under the header, as a board (a filter bar, then a grid of widgets), rather than as one more message in the conversation. Present only for a signed-in user (the script is not served otherwise).
//   - it is the same canvas: shell.js draws the payload into it exactly as it draws an answer, so the filter bar, a value picked in a widget and the live refresh re-run the saved view over the
//     staged snapshot with no model call, here as in the conversation. This file only owns the frame: the title, the Close button, the focus and the inert conversation.
//   - it touches nothing underneath. The thread and the question box are made inert, not emptied, so closing (the X or Esc) returns to the conversation exactly as the person left it.
//   - there is no Unpin here (#470): a click inside a board must never lose the pin. The x on the pin's card in the app drawer's Pinned Views is the one way to unpin.
//   - window.MoabBoardView.open({title}) shows the frame at once ("Opening..."), so a slow open is a visible wait, and returns the handle the opener finishes it with:
//     show(payload, draw, note) draws the board (draw(canvasElement) mounts it), fail(text) says why it cannot be opened in the frame, and `closed` says the person has closed it meanwhile.
(function () {
  const screen = document.getElementById("board-view");
  if (!screen || !window.MoabBind) return;
  const signal = window.MoabBind("board-view");
  const heading = document.getElementById("board-view-title"), meta = document.getElementById("board-view-meta");
  const closeButton = document.getElementById("board-view-close");
  const covered = () => ["thread", "dock"].map((id) => document.getElementById(id)).filter(Boolean);  // what the board is drawn over: the conversation and its question box

  let canvas = document.getElementById("board-view-canvas");
  let current = null;  // the open view: {token, opener}
  let counter = 0;

  function fit() {  // full screen UNDER the header: the header (suite bar, profile menu) stays where it is
    const header = document.querySelector(".topbar");
    screen.style.top = (header ? header.offsetHeight : 0) + "px";
  }

  function wipe() {
    // The held payload sits beside the canvas. Replacing the canvas alone
    // leaves that payload for the next section snapshot.
    const interpretation = canvas.previousElementSibling;
    if (interpretation?.matches(".interp")) interpretation.remove();
    const held = canvas.nextElementSibling;
    if (held?.matches("pre.board-held")) held.remove();
    if (window.MoabCanvas) window.MoabCanvas.unmount(canvas);
    const fresh = document.createElement("div");
    fresh.className = "board-screen-canvas";  // not `canvas`: that class is the conversation answers' own, and the page has queries for it
    fresh.id = "board-view-canvas";
    canvas.replaceWith(fresh);
    canvas = fresh;
  }

  function note(text, tone) {
    wipe();
    const line = document.createElement("p");
    line.className = "board-screen-note" + (tone ? " " + tone : "");
    line.textContent = text;
    canvas.append(line);
  }

  function close() {
    if (!current) return;
    const { opener } = current;
    current = null;
    wipe();
    screen.hidden = true;
    heading.textContent = "";
    meta.textContent = "";
    document.body.classList.remove("board-open");
    for (const node of covered()) node.removeAttribute("inert");
    const back = opener && document.contains(opener) && !opener.closest("[inert]") ? opener : document.getElementById("question");
    if (back && back.focus) back.focus();  // where the person was; the question box when that is gone (a pinned view's card in a drawer that has rolled up)
  }

  function open({ title } = {}) {
    if (current) close();  // one board at a time: opening another replaces it
    const view = current = { token: ++counter, opener: document.activeElement };
    heading.textContent = title || "Board";
    meta.textContent = "";
    note("Opening…");
    fit();
    screen.hidden = false;
    document.body.classList.add("board-open");
    for (const node of covered()) node.setAttribute("inert", "");
    screen.focus();
    const live = () => current === view;
    return {
      get closed() { return !live(); },
      show(payload, draw, caption) {
        if (!live()) return;
        wipe();
        meta.textContent = caption || "";
        draw(canvas);
      },
      fail(text) { if (live()) note(text, "bad"); },
    };
  }

  // A restored section can still be showing this frame. The markup is open, but this script
  // starts with no view, so Close and Escape would otherwise do nothing and the dock stays inert.
  if (!screen.hidden) {
    current = { token: ++counter, opener: document.getElementById("question") };
    fit();
    document.body.classList.add("board-open");
    for (const node of covered()) node.setAttribute("inert", "");
  }

  closeButton?.addEventListener("click", close, {signal});
  document.addEventListener("keydown", (event) => {
    if (!current || event.key !== "Escape" || document.body.classList.contains("help-open")) return;
    event.preventDefault();
    close();
  }, {signal});
  window.addEventListener("resize", () => { if (current) fit(); }, {signal});
  window.MoabBoardView = { open, close, isOpen: () => current !== null };
})();
