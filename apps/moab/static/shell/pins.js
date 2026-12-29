// Pin controls on Analytics answers and saved-view management in Scope.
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
  const PIN_PATH = "M12 17v5M9 3h6l-1 7 3 3v2H7v-2l3-3z";

  const listeners = [];

  // Publish the current shelf returned by the server.
  function render(pins) {
    for (const listener of listeners) listener(pins);
  }

  let revision = 0;
  let writes = 0;

  async function send(url, body) {
    revision += 1;
    writes += 1;
    try {
      const response = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body || {}) });
      return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
    } finally {
      writes -= 1;
    }
  }

  async function remove(id) {
    let result = null;
    try { result = await send(`${pinsUrl}/${id}/remove`); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not remove that pin.", "bad"); return false; }
    render(result.data.pins || []);
    const affected = [...controls].filter((control) => String(control.id) === String(id));
    for (const control of affected) control.set(null);
    const scope = document.getElementById("pinned-views")?.closest("dialog[open]");
    window.abosUndo(`Removed ${result.data.title} from Pinned Views.`, async () => {
      const restored = await send(`${pinsUrl}/${id}/remove`, { undo: result.data.undo });
      if (!restored.ok) throw new Error("Could not restore the pin");
      render(restored.data.pins || []);
      for (const control of affected) control.set(id);
    }, scope || document.body);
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

  // Reflect the result of reopening a saved view.
  function mark(id, state) {
    const chip = document.querySelector(`#pinned-views .view[data-key="${id}"]`);
    if (chip) chip.dataset.state = state;
  }

  // The pin control on a view: pin or unpin the thing you are looking at. `payload.pin` is the server's offer ({pinnable, id}); with no offer there is no control.
  function offer(payload, article) {
    const pin = payload.pin;
    if (!pin || !pin.pinnable) return;
    const board = payload.board ? payload.board.board_id : null;
    const answer = payload.feedback_token || (pin && pin.target) || null;  // a reopened view carries a signed target, so unpinning it can pin it again
    const at = "interaction" in pin ? pin.interaction : (shell().interaction ? shell().interaction() : null);  // the board this answer was delivered on: an answer handle is signed for it
    const canPin = Boolean(board || answer);
    const control = el("button", "pin-control");
    control.type = "button";
    const state = { id: pin.id, busy: false };
    function draw() {
      const pinned = state.id != null;
      control.setAttribute("aria-pressed", String(pinned));
      control.replaceChildren();
      if (pinned) {
        const remove = document.getElementById("pin-remove-control").content.firstElementChild;
        control.className = remove.className;
        control.append(remove.firstElementChild.cloneNode(true));
        control.title = remove.title;
        control.setAttribute("aria-label", remove.getAttribute("aria-label"));
      } else {
        control.className = "pin-control";
        control.append(icon("", PIN_PATH), el("span", "", canPin ? "Pin" : "Pin unavailable"));
        control.title = canPin ? "Pin this view: reopen it in one move, live, under your own scope" : "Ask the question again to pin it";
        control.setAttribute("aria-label", "Pin this view");
      }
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
            say(result.data.created ? "Saved to Pinned Views. It reopens live, under your own scope." : "Already saved to Pinned Views.", "ok");  // one home for every pin (#425)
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

  function share(id, heading) {
    const details = el("details");
    details.append(el("summary", "", "Public sharing"));
    const form = el("div");
    form.setAttribute("hx-get", `${pinsUrl}/${id}/share`);
    form.setAttribute("hx-trigger", "toggle once from:closest details");
    form.setAttribute("hx-swap", "outerHTML");
    details.append(form);
    heading.after(details);
    details.addEventListener("htmx:beforeSwap", (event) => {
      if (event.detail.xhr.status === 400) {
        event.detail.shouldSwap = true;
        event.detail.isError = false;
      }
    });
    details.addEventListener("click", async (event) => {
      const copy = event.target.closest("[data-copy-share]");
      if (!copy) return;
      const status = copy.form.querySelector('[role="status"]');
      try {
        await navigator.clipboard.writeText(copy.form.querySelector("input[readonly]").value);
        status.textContent = "Link copied.";
      } catch {
        status.textContent = "Could not copy the link.";
      }
    });
    window.htmx.process(details);
  }

  window.MoabPins = { offer, share, mark, render, sync, remove, rename, revision: () => writes ? null : revision, icon: () => icon("pin-icon", PIN_PATH), subscribe: (listener) => listeners.push(listener) };
})();
