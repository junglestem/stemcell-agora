// Analytics conversation and saved views.
(function () {
  const $ = (id) => document.getElementById(id);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const form = $("ask"), input = $("question"), thread = $("thread"), status = $("status");
  const pinnedResult = $("pinned-result");
  const welcome = $("welcome");
  // The data sources switched on in the selector panel (#229, selector.js): the viewer's set. None on is the question box as it always was (saved views, pins, boards, the composer);
  // one on is a question to that integration alone; more than one is a question answered across all of them (#285), and only them: the selection is never narrowed or widened by guess.
  // How many may be on at once is the server's selection cap (selector.js enforces it on the icons; integrations.services.SELECTION_CAP is the one place it is set).
  const picked = () => (window.MoabSelection ? window.MoabSelection.keys() : []);
  const nameOf = (key, fallback) => (window.MoabSelection ? window.MoabSelection.nameOf(key, fallback) : fallback !== undefined ? fallback : key);  // the source's name as this viewer sees it: their own name for it, if they renamed its tile (#289)
  // The chat's help intent (#249): a message whose first word is "help" is a help request, never a data question. The server (apps/shell/helpintent.py) decides; this is the same first-word
  // test, here only so a help request is told apart from a data question (a help request is scoped by the whole selection, a data question is answered across it). apps/shell/test_help_chat.py holds the two patterns equal.
  const HELP = /^\s*help(?![\w'\u2019-])/i;
  // Keep the typed clear command for the existing board interaction.
  const ERASE = /^\s*erase\s*$/i;
  const histories = new Map(Object.entries(JSON.parse($("query-history")?.textContent || "{}")));
  const baseline = form?.dataset.historyBaseline;
  const historyLimit = Number(form?.dataset.historyLimit);
  const activeSource = () => picked().at(-1) || baseline;
  let historySource = activeSource();
  let historyPosition = null, draft = "";
  let epoch = 0;  // bumped once a clear has been accepted, so a reply still in flight does not land in the emptied screen
  let boardSeq = 0;  // orders board writes. Clear takes the next number, so a steer or filter change already sent is older and loses
  let resetting = false;  // Clear has been asked and the server has not accepted it yet. New board writes wait; the screen stays until it does
  const clearLimit = Number(form && form.dataset.clearLimit) || 40;  // query_views.CLEAR_BOARD_LIMIT, printed on the ask form
  const clearBytes = Number(form && form.dataset.clearBytes) || 20000;  // query_views.CLEAR_BODY_BYTES, the shared parser's cut
  const CLEAR_FAILED = "The board could not be cleared. Its saved filters and layout are still there.";
  function nextBoardSeq() {
    const now = Date.now();
    boardSeq = now > boardSeq ? now : boardSeq + 1;
    return boardSeq;
  }

  async function post(url, body, keepalive) {
    const response = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body),
      keepalive: Boolean(keepalive),
    });
    return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
  }

  // The board's interaction id (#50), sent with every question so the server can hold a clarification for the board ("Yes" answers it). A signed-in board takes it
  // from training.js, which also votes on it; a board without that script (a kiosk visitor) keeps its own, minted the same way, and the wiper replaces it. Either
  // way it is only a name for the board: the binding itself lives in the server's session and the browser can never submit one.
  let boardId = null;
  function mintId() {
    if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
      const n = Math.floor(Math.random() * 16);
      return (ch === "x" ? n : (n & 3) | 8).toString(16);
    });
  }
  function interaction() {
    if (window.MoabTraining) return window.MoabTraining.interaction();
    boardId ??= mintId();
    return boardId;
  }

  function say(text, tone) { status.textContent = text || ""; status.className = "status " + (tone || ""); }

  async function checkNow(ref) {
    const mine = epoch;
    const { ok, data } = await post("/check-now", { ref });
    if (mine !== epoch) return ok ? data.facts || {} : {};
    if (!ok) { say(data.error || "check-now failed", "bad"); return {}; }
    if (data.declined) {
      say(data.reason === "rate-limited" ? `Checked moments ago; try again in ${data.retry_after_seconds}s.` : `Check-now is not available (${data.reason}).`, "warn");
    } else {
      say("Fresh probe complete.", "ok");
    }
    return data.facts || {};
  }

  // A view's controls (#238) re-run the saved view they sit in. The binding is the server's: the answer's signed handle (or the saved view's id), never a query the browser holds. The
  // browser sends only the controls' PARAMETERS; what comes back is a fresh composed answer to draw. An answer with neither a handle nor a saved view has nothing to re-run (null).
  // `board` is the board view's (#362, WS11): a pin is a board by default on the server, an answer only when it is asked for, so the expanded answer's controls ask for it on every re-run.
  function bindingFor(payload, { board = false } = {}) {
    return payload.feedback_token ? { answer: payload.feedback_token, interaction: interaction(), ...(board ? { board: true } : {}) } : payload.pin && payload.pin.id ? { pin: payload.pin.id } : null;
  }
  function rerunFor(payload, { board = false } = {}) {
    const binding = bindingFor(payload, { board });
    if (!binding) return null;
    return async (params, opts) => {
      const mine = epoch;
      const refresh = Boolean(opts && opts.refresh);  // the timer's re-run is not a choice: the server keeps no state from it
      const writing = params != null && !refresh;
      if (writing && (resetting || mine !== epoch)) return { error: "" };  // a clear already asked for this screen; this change would write the filters back
      const writeSeq = writing ? nextBoardSeq() : null;
      if (writing && (resetting || mine !== epoch)) return { error: "" };
      const { ok, status, data } = await post(form.dataset.rerun, {
        ...binding, ...(params == null ? {} : { params }), timezone: localZone(), ...(refresh ? { refresh: true } : {}),
        ...(writeSeq != null ? { write_seq: writeSeq } : {}),
      });  // no `params` is an open (Expand): the server draws the state it holds and writes nothing; `{}` is the viewer's clear
      if (mine !== epoch || resetting) return { error: "" };
      return ok ? data : { error: data.error || "Could not re-run this view.", status };
    };
  }

  function describe(p) {
    if (p.source === "template") return "Saved view · no model call";
    if (p.source === "pin") return p.board ? "Pinned board · embed link re-resolved now" : "Pinned · facts re-resolved now, no model call";
    if (p.source === "composer" || p.source === "integration") return null;  // a composed answer is its components only: no provenance line (usage and cost are staged as facts, not shown)
    if (p.source === "help") return null;  // a help answer is its components and the chips under it
    if (p.source === "resolver") return null;  // a clarification ("Did you mean ...?") is a question put to the viewer, not a failure: it carries no failure caption
    if (p.source === "guard") return "Declined before composing: outside your role's scope.";
    if (p.source === "unconfigured") return "Composer not configured; saved views only.";
    return "Could not compose a view for that question.";
  }

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  const results = $("analytics-results");
  const atLatest = () => !results || results.scrollHeight - results.clientHeight - results.scrollTop <= 1;
  let following = true;

  function followLatest() {
    if (results && following && pinnedResult.hidden) results.scrollTop = results.scrollHeight;
  }

  if (results) {
    results.addEventListener("scroll", () => {
      if (pinnedResult.hidden) following = atLatest();
    });
    // Mounted answers can grow after the pending slot has been replaced.
    const resize = new ResizeObserver(followLatest);
    resize.observe(thread);
    resize.observe(results);
  }

  function updateThread(update) {
    following = atLatest();
    update();
    followLatest();
  }

  function add(node) {
    updateThread(() => {
      if (welcome) welcome.remove();
      thread.appendChild(node);
    });
    return node;
  }

  const pinIcon = () => (window.MoabPins && window.MoabPins.icon ? window.MoabPins.icon() : null);  // the pin control's own glyph (pins.js), drawn on a question opened from a saved view

  function question(text, pinned, source) {
    const q = el("div", "msg q");
    const icon = pinned ? pinIcon() : null;
    if (icon) q.appendChild(icon);
    q.appendChild(document.createTextNode(text));
    if (source) q.appendChild(el("span", "q-source", " · " + source));  // the integration this question was scoped to
    return add(q);
  }

  // The interpretation of a generated dashboard (#204): which integration it read, which entities and fields it used, and how it narrowed them, in the schema's own names, so the
  // person can see what the dashboard is made of and correct it. The sentence is the model's reading; the list under it is built by the server from the validated queries.
  function interpretation(info, asked) {
    const card = el("section", "interp");
    card.setAttribute("aria-label", "How this was interpreted");
    const head = el("div", "interp-head");
    const used = info.integrations || [info.integration];  // a question over several selected integrations (#285) lists them all; one is the single-integration answer
    const names = used.map((i) => nameOf(i.key, i.display_name));  // the viewer's own name for a source, when they gave one (#289)
    const joined = names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : names[0];
    const files = used.filter((i) => i.kind === "document").map((i) => nameOf(i.key, i.display_name)), feeds = used.filter((i) => i.kind !== "document").map((i) => nameOf(i.key, i.display_name));
    const phrase = (xs) => (xs.length > 1 ? xs.slice(0, -1).join(", ") + " and " + xs[xs.length - 1] : xs[0]);
    // Where the data is from, said apart (#321): an integration's staged data, an uploaded file as uploaded, or both.
    const from = [feeds.length ? "the staged " + phrase(feeds) + " data" : "", files.length ? (files.length > 1 ? "the uploaded files " : "the uploaded file ") + phrase(files) : ""].filter(Boolean).join(" and ");
    head.append(el("strong", "", "Using " + joined), el("span", "meta", "read-only, from " + from));
    card.append(head);
    if (info.summary) card.append(el("p", "interp-summary", info.summary));
    const list = el("ul", "interp-queries");
    for (const q of info.queries) {
      const item = el("li");
      const owner = q.integration ? used.find((i) => i.key === q.integration) : null;
      if (owner) item.append(el("strong", "interp-source", nameOf(owner.key, owner.display_name)), ...(owner.kind === "document" ? [el("span", "interp-doc", "document")] : []), document.createTextNode(" "));  // which source this part read (and that it is an uploaded document, #321)
      item.append(el("code", "", q.entity), document.createTextNode(" fields "));
      q.select.forEach((name, i) => { if (i) item.append(document.createTextNode(", ")); item.append(el("code", "", name)); });
      const narrowed = q.where.map((c) => `${c.field} ${({ eq: "=", ne: "≠", gt: ">", gte: "≥", lt: "<", lte: "≤", in: "in", contains: "contains", is_null: "is empty", not_null: "is set" })[c.op] || c.op}${"value" in c ? " " + JSON.stringify(c.value) : ""}`);
      if (narrowed.length) item.append(document.createTextNode(" · where " + narrowed.join(" and ")));
      if (q.order_by.length) item.append(document.createTextNode(" · by " + q.order_by.map((o) => `${o.field} ${o.direction}`).join(", ")));
      list.append(item);
    }
    card.append(list);
    const fix = el("form", "interp-fix");
    const input = el("input");
    input.type = "text"; input.maxLength = 500; input.placeholder = "Not what you meant? Say what to change"; input.setAttribute("aria-label", "Correct this interpretation");
    const send = el("button", "", "Correct");
    send.type = "submit";
    fix.append(input, send);
    fix.addEventListener("submit", (e) => {
      e.preventDefault();
      const text = input.value.trim();
      if (text && asked) ask(asked, { ...(info.integrations ? { integrations: info.integrations.map((i) => i.key) } : { integration: info.integration.key }), amendment: text, previous: info.summary || "" });
    });
    card.append(fix);
    return card;
  }

  // A board view (a Grafana board published by Canopy): a Moab headline carrying the registry's title and description over the embedded board (kiosk mode, no Grafana chrome).
  // The URL is the server's, re-resolved from the latest staged record each time the pin opens; only an http(s) URL is ever embedded.
  function board(canvas, b) {
    const view = el("div", "board-view");
    view.append(el("h3", "board-title", b.title));
    if (b.description) view.append(el("p", "board-description", b.description));
    if (/^https?:\/\//i.test(b.embed_url || "")) {
      const frame = el("iframe", "board-embed");
      frame.setAttribute("src", b.embed_url);
      frame.setAttribute("title", b.title);
      frame.setAttribute("loading", "lazy");
      frame.setAttribute("referrerpolicy", "no-referrer");
      frame.setAttribute("sandbox", "allow-scripts allow-same-origin allow-popups");
      view.append(frame);
    }
    canvas.append(view);
  }

  // The questions a help answer offers (#249), as chips in the saved views' own look (selector.js, #229): click one (or Enter or Space on it) and it asks that question through the normal path,
  // scoped to the integration it was drawn from. Nothing is run or kept until it is asked, and asking it never changes which data sources are on.
  function helpChips(suggestions) {
    const chips = el("div", "help-chips");
    chips.setAttribute("role", "group");
    chips.setAttribute("aria-label", "Suggested questions");
    for (const suggestion of suggestions) {
      const chip = el("span", "view help-chip"), label = el("span", "view-label", suggestion.question);
      label.setAttribute("role", "button"); label.setAttribute("tabindex", "0"); label.setAttribute("title", "Ask: " + suggestion.question + " (" + suggestion.integration_name + ")");
      const run = () => ask(suggestion.question, { integration: suggestion.integration });
      chip.addEventListener("click", run);
      label.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); run(); } });
      chip.append(label);
      chips.append(chip);
    }
    return chips;
  }

  // The answer: the composed view as cards in the flow. Only a non-composed source (saved view, pin, decline) adds its one quiet line.
  function answer(payload, slot, asked) {
    const a = el("article", payload.shape === "board" ? "msg a board" : "msg a");  // a board answer (#362) is a grid of widgets and takes more of the screen than a sentence does
    const canvas = el("div", "canvas");
    if (payload.interpretation) a.append(interpretation(payload.interpretation, asked));
    a.append(canvas);
    const note = describe(payload);
    if (note) a.append(el("p", "meta", note));
    const refusal = payload.refusal;
    if (refusal?.spans.length) {
      a.append(el("p", "meta", "I could not recognise " + refusal.spans.map(span => "“" + span + "”").join(", ") + "."));
    } else if (refusal?.reason === "no_fit") {
      a.append(el("p", "meta", "I could not map “" + refusal.question + "” to a view."));
    }
    const correctionToken = payload.feedback_token || payload.correction_token;
    if (correctionToken && refusal?.suggestions.length) {
      const choices = el("div", "corrections");
      refusal.suggestions.forEach((suggestion, index) => {
        const button = el("button", "", suggestion.question);
        button.type = "button";
        button.addEventListener("click", () => ask(suggestion.question, { correction: correctionToken, index }));
        choices.append(button);
      });
      a.append(choices);
    }
    if (payload.help && payload.help.suggestions.length) a.append(helpChips(payload.help.suggestions));
    updateThread(() => {
      slot.replaceWith(a);
      draw(canvas, payload);
    });
    // The board on screen is the one the viewer's next words may steer (#362, WS10): the newest answer decides, so a question asked after it is about that answer, not about a board further up.
    const binding = payload.shape === "board" && !payload.board ? bindingFor(payload) : null;
    const steerable = binding && window.MoabCanvas.adopt ? { canvas, binding } : null;
    onBoard = steerable;
    if (payload.shape === "board" && !payload.board) rememberBoard(payload);
    if (window.MoabTraining) window.MoabTraining.answered(payload, a);  // the thumbs first: the pin control (#229) goes into their row, so each response carries its own, side by side
    if (window.MoabPins) window.MoabPins.offer(payload, a);
    if (window.MoabBoardView && payload.pin && payload.pin.pinnable && !payload.board) expandControl(payload, a, asked);
  }

  // The Expand control (#362, WS11): beside the pin control, in the row of the answer's thumbs. Offered where the pin is (an answer with a view the server can re-run), signed in only.
  function expandControl(payload, article, asked) {
    const button = el("button", "expand-control");
    button.type = "button";
    button.setAttribute("title", "Open this answer full screen, as a board");
    button.setAttribute("aria-label", "Open this answer as a board");
    button.append(el("span", "", "Expand"));
    button.addEventListener("click", () => expand(payload, asked || (payload.title && String(payload.title)) || ""));
    const actions = article.querySelector(".response-actions");
    (actions || article).appendChild(button);
  }

  function fail(slot, text) {
    const e = el("div", "msg err", text);
    updateThread(() => slot.replaceWith(e));
  }

  // The board whose state the conversation can drive (#362, WS10): the newest answer, when it is a board the viewer can re-run (a signed-in viewer's answer or pin). Words said while it is on screen
  // travel with its binding (the server's own handle for it, never a query); the server reads them as an instruction to the board, and a message that is not one is answered as any question is.
  let onBoard = null;
  // Every board drawn since the last Clear. Clear drops each one's saved filters and layout; the selection is not one of them.
  // What is posted is the board reference issued with the answer (`board_ref`), which stays valid for as long as the board is on screen.
  // The answer handle expires, and it is large, so it is not what Clear sends.
  const boardStates = [];
  let clearing = Promise.resolve(true);
  function rememberBoard(payload) {
    const binding = payload.board_ref ? { board: payload.board_ref } : payload.pin && payload.pin.id ? { pin: payload.pin.id } : null;
    if (!binding) return;
    const serial = JSON.stringify(binding);
    if (boardStates.every((kept) => JSON.stringify(kept) !== serial)) boardStates.push(binding);
  }
  function boardBatches(bindings, writeSeq) {
    // Each post has to be a body the server will read: at most `clearLimit` boards, and at most `clearBytes` of JSON.
    const groups = [];
    let current = [];
    const bytes = (items) => new TextEncoder().encode(JSON.stringify({ boards: items, write_seq: writeSeq })).length;
    for (const binding of bindings) {
      if (bytes([binding]) > clearBytes) return null;
      const next = current.concat([binding]);
      if (current.length && (next.length > clearLimit || bytes(next) > clearBytes)) {
        groups.push(current);
        current = [binding];
      } else {
        current = next;
      }
    }
    if (current.length) groups.push(current);
    return groups;
  }
  async function dropBoardState(bindings) {
    if (!bindings.length || !form || !form.dataset.clear) return true;
    const writeSeq = nextBoardSeq();
    const groups = boardBatches(bindings, writeSeq);
    if (!groups) return false;
    for (const boards of groups) {
      try {
        const result = await post(form.dataset.clear, { boards, write_seq: writeSeq }, true);
        if (!result || !result.ok) return false;
      } catch (e) {
        return false;
      }
    }
    return true;
  }

  // The reply to words that steered the board: its own sentence in the flow (composed by the server from the edits it accepted), and, when the state changed, the fresh board drawn in place.
  function steered(data, slot) {
    const { status, reply } = data.steer;
    const note = el("article", "msg a steer");
    note.setAttribute("role", "status");
    note.append(el("p", "", reply || ""));
    updateThread(() => slot.replaceWith(note));
    if (status === "steered" && onBoard) {
      window.MoabCanvas.adopt(onBoard.canvas, data);
    }
  }

  // The asking user's zone. Absolute windows ("today", "since this morning") are computed in it and stored in UTC.
  function localZone() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; }
  }

  function resetRecall() {
    if (historyPosition !== null) input.value = draft;
    historyPosition = null;
  }

  function remember(text, sources) {
    resetRecall();
    for (const source of new Set(sources.length ? sources : [baseline])) {
      const questions = histories.get(source) || [];
      histories.set(source, [...questions, text].slice(-historyLimit));
    }
  }

  // Network and parse failures take the same path as an HTTP error: the pending bubble is replaced, never left spinning.
  async function ask(text, correction = {}) {
    const cleared = await clearing;  // a Clear that is still dropping saved board state finishes first, so this question cannot redraw it
    if (cleared === false) {
      if (input && !input.value) input.value = text;
      say(CLEAR_FAILED, "bad");
      return;
    }
    closePin();
    const helping = HELP.test(text);
    const mine = epoch;
    // The sources a question is asked across: everything switched on (one is the single-integration path, several are answered together, #285), or the ones a correction re-asks against.
    // A help request is scoped by the whole selection, below. Nothing on is the question box as it always was.
    const sources = helping ? [] : correction.integrations || (correction.integration ? [correction.integration] : picked());
    remember(text, helping ? picked() : sources);
    const scope = sources.length > 1 ? { integrations: sources } : sources.length ? { integration: sources[0] } : {};
    question(text, false, sources.map(nameOf).join(" + "));
    const slot = add(el("div", "msg pending", helping ? "Finding help…" : sources.length ? "Generating…" : "Composing…"));
    const help = helping ? { selection: picked(), recent: window.MoabTraining ? window.MoabTraining.recent() : [] } : {};  // what the help answer is drawn from: the sources on, and the board's recent answers (signed handles)
    const steering = !helping && onBoard && !Object.keys(correction).length && !resetting;
    const writeSeq = steering ? nextBoardSeq() : null;  // minted as the request leaves, so a Clear that follows it is a newer write
    const steer = steering ? { steer: onBoard.binding } : {};  // a board is on screen: these words may be an instruction to it
    let result = null;
    try {
      result = await post(form.dataset.url, {
        question: text, timezone: localZone(), interaction: interaction(), ...scope, ...help, ...steer,
        ...(writeSeq != null ? { write_seq: writeSeq } : {}), ...(helping ? {} : correction),
      });
    } catch (e) { /* fetch rejected: offline, aborted */ }
    if (mine !== epoch || resetting) return;  // the board was erased, or a clear is in flight: its chalk is already silenced
    if (!result || !result.ok) {
      const cause = result && result.data && (result.data.error || result.data.refusal_text);
      fail(slot, cause || "The request failed.");
      return;
    }
    if (result.data.steer) { steered(result.data, slot); return; }
    answer(result.data, slot, text);
  }

  // The view a payload is, drawn into a canvas element: a published board's embed, or the composed view mounted as an island with the controls' re-run (the conversation's answers and the board view
  // share this).
  function draw(canvas, payload, options) {
    if (payload.board) board(canvas, payload.board);
    else window.MoabCanvas.mount(canvas, payload, { checkNow, rerun: rerunFor(payload, options) });
  }

  let pinEpoch = 0;
  function closePin() {
    if (pinnedResult.hidden) return;
    pinEpoch += 1;
    $("pinned-views").querySelector("[aria-current]")?.removeAttribute("aria-current");
    const previous = pinnedResult.querySelector(".board-view");
    if (previous) window.MoabCanvas.unmount(previous);
    pinnedResult.replaceChildren();
    pinnedResult.hidden = true;
    delete pinnedResult.dataset.pin;
  }

  async function openPin(id, title) {
    closePin();
    const mine = ++pinEpoch;
    const heading = el("h2", "", title.trim());
    const canvas = el("div", "board-view");
    pinnedResult.append(heading, canvas);
    pinnedResult.dataset.pin = id;
    $("pinned-views").querySelector(`.view[data-key="${id}"] .view-label`)?.setAttribute("aria-current", "true");
    pinnedResult.hidden = false;
    canvas.textContent = "Opening…";
    try {
      const zone = encodeURIComponent(localZone());
      const response = await fetch(`${form.dataset.pins}/${id}${zone ? `?timezone=${zone}` : ""}`);
      if (mine !== pinEpoch) return;
      if (response.status === 404) {
        canvas.textContent = "That pinned answer is not available to your role.";
        return;
      }
      const payload = await response.json();
      if (mine !== pinEpoch) return;
      if (!response.ok) {
        if (payload.state && payload.state !== "unavailable") window.MoabPins.mark(id, payload.state);
        canvas.textContent = payload.error || "That pinned view could not be opened.";
        return;
      }
      window.MoabPins.mark(id, "ok");
      canvas.textContent = "";
      draw(canvas, payload);
    } catch {
      if (mine === pinEpoch) canvas.textContent = "That pinned view could not be opened.";
    }
  }

  // Expand (#362, WS11): any answer opens in the full-screen board view. The answer is re-run through its signed handle with `board`, so a Stack the board library can draw comes back as a board, the
  // same derivation a pin has; the conversation keeps the answer where it was.
  async function expand(payload, title) {
    const rerun = rerunFor(payload, { board: true });
    if (!rerun || !window.MoabBoardView) return;
    const frame = window.MoabBoardView.open({ title: title || payload.title || "Answer" });
    const fresh = await rerun(null);  // an open, not a choice: no params, so the server draws the state it holds and keeps it as it was
    if (frame.closed) return;
    if (!fresh || fresh.error) { frame.fail((fresh && fresh.error) || "That answer could not be opened as a board."); return; }
    const shown = { ...fresh, pin: payload.pin, feedback_token: payload.feedback_token };  // the same answer: its handle and pin offer stay the ones it was delivered with
    frame.show(shown, (canvas) => draw(canvas, shown, { board: true }), "Expanded from the conversation · the answer above is unchanged");
  }

  // Erase clears the displayed board and closes its training interaction. Sources and saved views stay.
  // The boards just cleared also drop their saved state (#244): the next identical question reads that store, so a
  // filter or layout edit would otherwise come back. The selected sources are a different store and are left as they are.
  // The screen stays until the server accepts the drop. A failed drop is said, and the conversation is left where it was.
  function finishClear() {
    boardStates.length = 0;
    closePin();
    epoch += 1;
    for (const canvas of Array.from(thread.querySelectorAll(".canvas"))) window.MoabCanvas.unmount(canvas);
    for (const message of Array.from(thread.querySelectorAll(".msg"))) message.remove();
    if (welcome && !welcome.parentNode) thread.appendChild(welcome);
    onBoard = null;  // the board the words could steer is gone with the rest
    boardId = null;  // the next board is a new interaction: whatever the server held open for this one is no longer addressed
    say("");
    if (window.MoabTraining) window.MoabTraining.cleared();
    resetting = false;
  }
  function clear() {
    if (resetting) return;
    const dropping = boardStates.slice();
    if (!dropping.length || !form || !form.dataset.clear) {
      finishClear();
      return;
    }
    resetting = true;
    const attempt = dropBoardState(dropping).then((ok) => {
      if (!ok) {
        resetting = false;
        say(CLEAR_FAILED, "bad");
        return false;
      }
      finishClear();
      return true;
    }, () => {
      resetting = false;
      say(CLEAR_FAILED, "bad");
      return false;
    });
    clearing = attempt;
    attempt.then(() => {
      if (clearing === attempt) clearing = Promise.resolve(true);
    });
  }

  window.MoabShell = { openPin, closePin, say, interaction };
  if (!form) return;

  // One write for every context change (scope card, cycling, dismiss). The first paint does not post:
  // selector.js renders before this listener exists, and the script already holds what the server drew.
  // Saves run one at a time, in the order the viewer made them, so a slow earlier save cannot land last.
  // `acknowledged` is the last serial the server accepted. `desired` is the selection on screen, and a
  // failed save does not change it: an earlier failure must not pretend a newer selection was never made.
  // Each selection takes the next `seq`. The server keeps the highest one, so the save sent on the way
  // out still wins when the earlier request arrives after the page is gone.
  let acknowledged = JSON.stringify(JSON.parse($("selected-context")?.textContent || "[]"));
  let desired = acknowledged;
  let acknowledgedSeq = 0;
  let desiredSeq = 0;
  let sentSeq = 0;
  let seq = 0;
  let inflight = null;
  let lastSaveFailed = false;
  function nextSeq() {
    const now = Date.now();
    seq = now > seq ? now : seq + 1;
    return seq;
  }
  function persistContext() {
    const sources = picked().length ? picked() : [baseline];
    const serial = JSON.stringify(sources);
    if (!form.dataset.context || (serial === desired && !lastSaveFailed)) return;
    if (serial !== desired) {
      lastSaveFailed = false;
      desiredSeq = nextSeq();
    }
    desired = serial;
    writeContext();
  }
  function finish(serial, saveSeq, ok) {
    if (inflight && inflight.saveSeq === saveSeq) inflight = null;
    if (!ok) {
      if (serial === desired) lastSaveFailed = true;
      else writeContext();
      return;
    }
    if (saveSeq >= acknowledgedSeq) {
      acknowledged = serial;
      acknowledgedSeq = saveSeq;
    }
    writeContext();
  }
  function postContext(serial, saveSeq, keepalive) {
    return post(form.dataset.context, { sources: JSON.parse(serial), seq: saveSeq }, keepalive);
  }
  function writeContext() {
    if (inflight) return;
    if (desired === acknowledged && !lastSaveFailed) return;
    if (desiredSeq <= sentSeq && !lastSaveFailed) return;
    const serial = desired;
    const saveSeq = desiredSeq;
    inflight = { serial, saveSeq };
    sentSeq = saveSeq;
    lastSaveFailed = false;
    postContext(serial, saveSeq, false).then(
      (result) => finish(serial, saveSeq, Boolean(result && result.ok)),
      () => finish(serial, saveSeq, false),
    );
  }
  // The latest selection is still only in this page. Matching the serial drawn at page load is not enough:
  // an earlier save can be on the wire, and that save is what the server will keep if this one is never sent.
  function latestUnsent() {
    if (!form.dataset.context || desiredSeq === 0) return false;
    if (inflight && inflight.saveSeq === desiredSeq) return false;
    if (desiredSeq <= sentSeq && !lastSaveFailed) return false;
    if (acknowledgedSeq >= desiredSeq && !lastSaveFailed) return false;
    return true;
  }
  function deliverLatest(keepalive) {
    const serial = desired;
    const saveSeq = desiredSeq;
    const ownsInflight = !inflight;
    if (ownsInflight) {
      inflight = { serial, saveSeq };
      lastSaveFailed = false;
    }
    sentSeq = Math.max(sentSeq, saveSeq);
    return postContext(serial, saveSeq, keepalive).then(
      (result) => {
        const ok = Boolean(result && result.ok);
        if (ownsInflight) finish(serial, saveSeq, ok);
        else if (ok && saveSeq >= acknowledgedSeq) {
          acknowledged = serial;
          acknowledgedSeq = saveSeq;
        } else if (!ok && serial === desired) lastSaveFailed = true;
        return ok;
      },
      () => {
        if (ownsInflight) finish(serial, saveSeq, false);
        else if (serial === desired) lastSaveFailed = true;
        return false;
      },
    );
  }
  // Navigation and sign-out discard this page. Send the selection first, and wait for that save when the
  // leave is a link or the logout form, so the next board read and the signed-out row are the latest one.
  function holdContext(event, resume) {
    if (!latestUnsent()) return;
    event.preventDefault();
    deliverLatest(true).then(resume, resume);
  }
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const target = event.target;
    const link = target && target.closest ? target.closest("a[href]") : null;
    if (!link || (link.target && link.target !== "_self") || link.hasAttribute("download")) return;
    const href = link.getAttribute("href");
    if (!href || href.charAt(0) === "#") return;
    holdContext(event, () => { window.location.assign(link.href); });
  }, true);
  document.addEventListener("submit", (event) => {
    const formEl = event.target;
    if (!formEl || formEl === form || !formEl.getAttribute) return;
    const action = (formEl.getAttribute("action") || "").split("?")[0];
    if (!action.endsWith("/logout/")) return;
    holdContext(event, () => { formEl.submit(); });
  }, true);
  window.addEventListener("pagehide", () => {
    if (latestUnsent()) deliverLatest(true);
  });
  $("context-tiles")?.addEventListener("contextchange", () => {
    const source = activeSource();
    if (source !== historySource) resetRecall();
    historySource = source;
    persistContext();
  });
  input.addEventListener("input", () => { historyPosition = null; });
  input.addEventListener("keydown", (e) => {
    if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
      if (input.value !== "") return;
      e.preventDefault();
      window.MoabSelection.cycle(e.key === "ArrowRight" ? 1 : -1);
      return;
    }
    const history = histories.get(historySource) || [];
    if (e.key === "ArrowUp" && history.length) {
      if (historyPosition === null) draft = input.value;
      historyPosition = Math.max(0, (historyPosition ?? history.length) - 1);
      input.value = history[historyPosition];
    } else if (e.key === "ArrowDown" && historyPosition !== null) {
      historyPosition += 1;
      if (historyPosition === history.length) resetRecall();
      else input.value = history[historyPosition];
    } else {
      return;
    }
    e.preventDefault();
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    historyPosition = null;
    input.value = "";
    say("");
    if (ERASE.test(text)) {
      clear();
      return;
    }
    ask(text);
  });
  $("clear-board").addEventListener("click", clear);
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", (e) => { e.preventDefault(); ask(c.dataset.q); }));
})();
