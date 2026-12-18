// Pinned views (#126, #280): the pin control on a response, and the shelf behind the data-source panel's saved views. Present only for a signed-in user (the script is not served otherwise).
// A pin is a saved QUESTION, never a saved answer: choosing one asks the server to re-render it live under your own scope (selector.js opens it through shell.js, GET /pins/<id>), so
// nothing here ever holds a value or a result: the shelf is titles, ids and whether each still resolves. There is no pin dropdown or count in the header: pinning happens here, at the answer.
//   - the pin control (offer) pins or unpins the view an answer shows: a delivered answer is pinned by its signed handle (the server decides what the view is), a board by its id.
//     It is on EACH response, in the row of its thumbs (#229): a view can hold several, so which one is pinned is the one whose control you pressed
//   - the same pins are the saved views in the data-source panel (selector.js): it subscribes to every change of the shelf, and renames and removes through here
(function () {
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (!meta) return;  // a page that cannot post (no CSRF token) has no pins to make
  const pinsUrl = document.getElementById("ask").dataset.pins;
  const csrf = meta.content;
  const controls = new Set();  // the pin controls on the board, so a pin removed from the panel reads as unpinned on the view that showed it

  const shell = () => window.MoabShell || {};
  const say = (text, tone) => { if (shell().say) shell().say(text, tone); };

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  function icon(cls, d) {
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS ? document.createElementNS(NS, "svg") : el("svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    if (cls) svg.setAttribute("class", cls);
    const path = document.createElementNS ? document.createElementNS(NS, "path") : el("path");
    path.setAttribute("d", d);
    svg.appendChild(path);
    return svg;
  }
  const PIN_PATH = "M12 17v5M9 3h6l-1 7 3 3v2H7v-2l3-3z", X_PATH = "M6 6l12 12M18 6 6 18";

  const listeners = [];  // told of the shelf after every change (the data-source panel's saved views)

  // Tell every subscriber the shelf as the server now has it: [{id, title, kind, state, note, sources}]; the data source panel's Pinned Views draws them all (#425).
  function render(pins) {
    for (const listener of listeners) listener(pins);
  }

  async function send(url, body) {
    const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body || {}) });
    return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
  }

  async function remove(id) {
    let result = null;
    try { result = await send(`${pinsUrl}/${id}/remove`); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not remove that pin.", "bad"); return false; }
    render(result.data.pins || []);
    for (const control of controls) if (String(control.id) === String(id)) control.set(null);
    say("Pin removed.", "ok");
    return true;
  }

  // Rename a saved view: the user's own title for it, kept on the server; the shelf as it now stands redraws everywhere it shows.
  async function rename(id, title) {
    let result = null;
    try { result = await send(`${pinsUrl}/${id}/rename`, { title }); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not rename that view.", "bad"); return false; }
    render(result.data.pins || []);
    return true;
  }

  // Mark one saved view in the panel as resolving or not, from what opening it just said.
  function mark(id, state) {
    const chip = document.querySelector(`.selector-views .view[data-key="${id}"]`);  // in the data source panel
    if (chip) chip.dataset.state = state;
  }

  // The pin control on a view: pin or unpin the thing you are looking at. `payload.pin` is the server's offer ({pinnable, id}); with no offer there is no control.
  function offer(payload, article) {
    const pin = payload.pin;
    if (!pin || !pin.pinnable) return;
    const board = payload.board ? payload.board.board_id : null;
    const answer = payload.feedback_token || (pin && pin.target) || null;  // a reopened view carries a signed target, so unpinning it can pin it again
    const at = shell().interaction ? shell().interaction() : null;  // the board this answer was delivered on: an answer handle is signed for it
    const canPin = Boolean(board || answer);
    const control = el("button", "pin-control");
    control.type = "button";
    const state = { id: pin.id, busy: false };
    function draw() {
      const pinned = state.id != null;
      control.setAttribute("aria-pressed", String(pinned));
      control.textContent = "";
      control.append(icon("", PIN_PATH), el("span", "", pinned ? "Pinned" : canPin ? "Pin" : "Unpinned"));
      control.setAttribute("title", pinned ? "Unpin this view" : canPin ? "Pin this view: reopen it in one move, live, under your own scope" : "Ask the question again to pin it");
      control.setAttribute("aria-label", pinned ? "Unpin this view" : "Pin this view");
      control.disabled = state.busy || (!pinned && !canPin);
    }
    const handle = { get id() { return state.id; }, set(id) { state.id = id; draw(); } };
    async function toggle() {
      if (state.busy) return;
      state.busy = true;
      draw();
      try {
        if (state.id != null) {
          await remove(state.id);  // on success `remove` unpins every control showing this pin, this one included
        } else {
          const result = await send(pinsUrl, board ? { board } : { answer, interaction: at });
          if (result.ok) {
            render(result.data.pins || []);
            state.id = result.data.pin.id;
            say(result.data.created ? "Pinned to the data source panel. It reopens live, under your own scope." : "Already pinned in the data source panel.", "ok");  // one home for every pin (#425)
          } else {
            say(result.data.error || "Could not pin that view.", "bad");
          }
        }
      } catch (e) {
        say("Could not reach the server.", "bad");
      }
      state.busy = false;
      draw();
    }
    control.addEventListener("click", toggle);
    draw();
    controls.add(handle);
    const actions = article.querySelector ? article.querySelector(".response-actions") : null;  // the row the thumbs are in, when this response has them
    (actions || article).appendChild(control);
  }

  // The shelf changed outside a pin control (a document was deleted and took its views with it, #321): redraw the pinned views, and let the pin control of an answer whose view is gone read as unpinned.
  function sync(pins) {
    render(pins);
    const alive = new Set(pins.map((pin) => String(pin.id)));
    for (const control of controls) if (control.id != null && !alive.has(String(control.id))) control.set(null);
  }

  window.MoabPins = { offer, mark, render, sync, remove, rename, icon: () => icon("pin-icon", PIN_PATH), subscribe: (listener) => listeners.push(listener) };
})();
