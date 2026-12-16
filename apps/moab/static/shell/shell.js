// Shell glue: the conversation (questions, answers, pins), the bottom question box, check-now.
// Each answer is its own canvas island (canvas.js) in the message flow; the canvas itself is the OpenUI island. The pin control is pins.js (signed in only); a saved view in the data-source panel
// (selector.js) opens a pin through window.MoabShell.openPin here.
(function () {
  const $ = (id) => document.getElementById(id);
  const csrf = document.querySelector('meta[name="csrf-token"]').content;
  const form = $("ask"), input = $("question"), thread = $("thread"), status = $("status");
  const welcome = $("welcome"), report = $("report");
  // The data sources switched on in the selector panel (#229, selector.js): the viewer's set. None on is the question box as it always was (saved views, pins, boards, the composer);
  // one on is a question to that integration alone; more than one is a question answered across all of them (#285), and only them: the selection is never narrowed or widened by guess.
  // How many may be on at once is the server's selection cap (selector.js enforces it on the icons; integrations.services.SELECTION_CAP is the one place it is set).
  const picked = () => (window.MoabSelection ? window.MoabSelection.keys() : []);
  const nameOf = (key, fallback) => (window.MoabSelection ? window.MoabSelection.nameOf(key, fallback) : fallback !== undefined ? fallback : key);  // the source's name as this viewer sees it: their own name for it, if they renamed its tile (#289)
  // The chat's help intent (#249): a message whose first word is "help" is a help request, never a data question. The server (apps/shell/helpintent.py) decides; this is the same first-word
  // test, here only so a help request is told apart from a data question (a help request is scoped by the whole selection, a data question is answered across it). apps/shell/test_help_chat.py holds the two patterns equal.
  const HELP = /^\s*help(?![\w'\u2019-])/i;
  // The chat's erase command (#322), the same shape of rule: a message that is exactly "erase" is a command, never a data question. It clears the board (the only way to, now that the menu has no Clear entry, #343) and plays the chalk-erase clip.
  // "erase the old readings" or "erase?" is a question like any other. The browser alone decides this: nothing is asked of the server, so there is nothing to mirror.
  const ERASE = /^\s*erase\s*$/i;
  const history = [];
  const historyLimit = 50;
  let historyPosition = 0, draft = "";
  let audio;
  let epoch = 0;  // bumped when the board is cleared (erase), so a reply still in flight does not land in the emptied screen

  async function post(url, body) {
    const response = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body),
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
      const { ok, status, data } = await post("/rerun", { ...binding, ...(params == null ? {} : { params }), timezone: localZone(), ...(refresh ? { refresh: true } : {}) });  // no `params` is an open (Expand): the server draws the state it holds and writes nothing; `{}` is the viewer's clear
      if (mine !== epoch) return { error: "" };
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

  // New messages append to the flow; a question scrolls to the top of the view, so a tall answer reads from its start.
  function add(node) {
    if (welcome) welcome.remove();
    thread.appendChild(node);
    if (report) report.disabled = false;
    if (node.classList.contains("q")) node.scrollIntoView({ block: "start", behavior: "smooth" });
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
    slot.replaceWith(a);
    draw(canvas, payload);
    // The board on screen is the one the viewer's next words may steer (#362, WS10): the newest answer decides, so a question asked after it is about that answer, not about a board further up.
    const steerable = payload.shape === "board" && !payload.board && window.MoabCanvas.adopt ? bindingFor(payload) : null;
    onBoard = steerable ? { canvas, article: a, binding: steerable } : null;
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
    slot.replaceWith(e);
  }

  // The board whose state the conversation can drive (#362, WS10): the newest answer, when it is a board the viewer can re-run (a signed-in viewer's answer or pin). Words said while it is on screen
  // travel with its binding (the server's own handle for it, never a query); the server reads them as an instruction to the board, and a message that is not one is answered as any question is.
  let onBoard = null;

  // The reply to words that steered the board: its own sentence in the flow (composed by the server from the edits it accepted), and, when the state changed, the fresh board drawn in place.
  function steered(data, slot) {
    const { status, reply } = data.steer;
    const note = el("article", "msg a steer");
    note.setAttribute("role", "status");
    note.append(el("p", "", reply || ""));
    slot.replaceWith(note);
    if (status === "steered" && onBoard) {
      window.MoabCanvas.adopt(onBoard.canvas, data);
      onBoard.article.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }
  }

  // The asking user's zone. Absolute windows ("today", "since this morning") are computed in it and stored in UTC.
  function localZone() {
    try { return Intl.DateTimeFormat().resolvedOptions().timeZone || ""; } catch (e) { return ""; }
  }

  function remember(text) {
    history.push(text);
    if (history.length > historyLimit) history.shift();
    historyPosition = history.length;
  }

  // Network and parse failures take the same path as an HTTP error: the pending bubble is replaced, never left spinning.
  async function ask(text, correction = {}) {
    if (historyPosition < history.length) input.value = draft;  // a chip or correction can submit while the input is browsing
    const helping = HELP.test(text);
    remember(text);
    const mine = epoch;
    // The sources a question is asked across: everything switched on (one is the single-integration path, several are answered together, #285), or the ones a correction re-asks against.
    // A help request is scoped by the whole selection, below. Nothing on is the question box as it always was.
    const sources = helping ? [] : correction.integrations || (correction.integration ? [correction.integration] : picked());
    const scope = sources.length > 1 ? { integrations: sources } : sources.length ? { integration: sources[0] } : {};
    question(text, false, sources.map(nameOf).join(" + "));
    const slot = add(el("div", "msg pending", helping ? "Finding help…" : sources.length ? "Generating…" : "Composing…"));
    const help = helping ? { selection: picked(), recent: window.MoabTraining ? window.MoabTraining.recent() : [] } : {};  // what the help answer is drawn from: the sources on, and the board's recent answers (signed handles)
    const steer = !helping && onBoard && !Object.keys(correction).length ? { steer: onBoard.binding } : {};  // a board is on screen: these words may be an instruction to it
    let result = null;
    startWriting();  // the chalk writes while the model thinks: until the reply starts to land (or the board is cleared)
    try { result = await post("/ask", { question: text, timezone: localZone(), interaction: interaction(), ...scope, ...help, ...steer, ...(helping ? {} : correction) }); } catch (e) { /* fetch rejected: offline, aborted */ }
    if (mine !== epoch) return;  // the board was erased: its chalk is already silenced
    stopWriting();
    if (!result || !result.ok) { fail(slot, "The request failed."); return; }
    if (result.data.steer) { steered(result.data, slot); return; }
    answer(result.data, slot, text);
  }

  // The view a payload is, drawn into a canvas element: a published board's embed, or the composed view mounted as an island with the controls' re-run (the conversation's answers and the board view
  // share this).
  function draw(canvas, payload, options) {
    if (payload.board) board(canvas, payload.board);
    else window.MoabCanvas.mount(canvas, payload, { checkNow, rerun: rerunFor(payload, options) });
  }

  // A pinned view is a saved question, and a pin is a board (#362, WS11): opening one (the app drawer's Pinned Views) re-renders it live under your own scope (GET /pins/<id>, no model call) in the
  // full-screen board view (board-view.js), not as one more message in the conversation, so closing it returns to the conversation exactly as it was. A pin that no longer resolves says so in the
  // frame (410, with why). Without the board view (a page that did not load it) the pin opens in the conversation as it always did.
  async function openPin(id, title) {
    const mine = epoch;
    const frame = window.MoabBoardView ? window.MoabBoardView.open({ title: title.trim() }) : null;
    let slot = null;
    if (!frame) { question(title.trim(), true); slot = add(el("div", "msg pending", "Opening…")); }
    const stop = (text) => { if (frame) frame.fail(text); else fail(slot, text); };
    let response = null, payload = null;
    try {
      const zone = encodeURIComponent(localZone());
      response = await fetch(`/pins/${id}${zone ? `?timezone=${zone}` : ""}`);
      payload = await response.json();
    } catch (e) { /* fetch rejected or the body was not JSON: payload stays null */ }
    if (frame ? frame.closed : mine !== epoch) return;
    if (response && !response.ok) {
      if (response.status === 404) { stop("That pinned answer is not available to your role."); return; }
      if (window.MoabPins && payload && payload.state && payload.state !== "unavailable") window.MoabPins.mark(id, payload.state);
      stop((payload && payload.error) || "That pinned view could not be opened.");
      return;
    }
    if (!payload) { stop("The request failed."); return; }
    if (window.MoabPins) window.MoabPins.mark(id, "ok");
    if (!frame) { answer(payload, slot); return; }
    frame.show(payload, (canvas) => draw(canvas, payload), describe(payload) || "");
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

  // Erase (the typed command) empties the conversation stream and nothing else (staged facts and the pinned rail are untouched); it also closes the board's training interaction.
  function clear() {
    epoch += 1;
    silenceWriting();  // a reply still in flight never lands, so nothing is left to end the chalk
    for (const canvas of Array.from(thread.querySelectorAll(".canvas"))) window.MoabCanvas.unmount(canvas);
    for (const message of Array.from(thread.querySelectorAll(".msg"))) message.remove();
    if (welcome && !welcome.parentNode) thread.appendChild(welcome);
    if (report) report.disabled = true;
    onBoard = null;  // the board the words could steer is gone with the rest
    boardId = null;  // the next board is a new interaction: whatever the server held open for this one is no longer addressed
    say("");
    if (window.MoabTraining) window.MoabTraining.cleared();
  }

  // One shared AudioContext for every sound. Created and resumed from inside a user gesture's handler (browsers block it
  // otherwise). Returns null when Party Mode is off (#338: every sound obeys it, read at play time through window.MoabSound.enabled()) or the browser has no WebAudio.
  async function soundContext() {
    if (window.MoabSound && !window.MoabSound.enabled()) return null;
    const Context = window.AudioContext || window.webkitAudioContext;
    if (!Context) return null;
    audio ??= new Context();
    if (audio.state !== "running") await audio.resume();
    return audio;
  }

  // The chalk writing and the chalk erase are recorded samples (audio/chalk-writing.mp3, audio/chalk-erase.mp3), each shipped as supplied. A
  // sample is fetched and decoded into the same shared AudioContext on first use, then reused. The source goes straight to
  // the destination: no gain stage, so it plays at the recording's natural level. A sample that cannot load or decode leaves
  // that sound silent, never an error.
  const samples = new Map();
  function loadSample(url, audio) {
    if (!samples.has(url)) {
      samples.set(url, fetch(url)
        .then((response) => { if (!response.ok) throw new Error("sample unavailable"); return response.arrayBuffer(); })
        .then((bytes) => audio.decodeAudioData(bytes))
        .catch((e) => { samples.delete(url); throw e; }));
    }
    return samples.get(url);
  }

  async function playSample(url) {
    const audio = await soundContext(); // inside the user gesture's handler: created and resumed before any await
    if (!audio) return;
    const buffer = await loadSample(url, audio);
    if (window.MoabSound && !window.MoabSound.enabled()) return; // the party ended while the sample was loading: read again at play time
    const source = audio.createBufferSource();
    source.buffer = buffer;
    source.connect(audio.destination);
    source.start();
  }

  // Chalk writing (#322): the sound of the answer being written, from the moment a question is asked until the reply starts to land. The 6 s clip loops; when the reply arrives it fades out
  // over FADE seconds and stops (no tail). `thinking` counts the questions in flight, so a second question asked while the first is still out keeps the chalk going until the last reply, and
  // Erase drops them all (their replies are discarded, see `epoch`). Like every sound it is optional: muted, blocked, not loaded or not decodable leaves it silent, never an error.
  // It is read again once the clip has loaded, so a reply that beat the download, or a mute in the meantime, starts nothing.
  const FADE = 0.15;
  let thinking = 0, writing = null;
  function startWriting() {
    thinking += 1;
    if (writing) return;
    const run = writing = { stopped: false, source: null, gain: null, audio: null };
    (async () => {
      try {
        const audio = await soundContext();  // inside the submit gesture: created and resumed before any await
        if (audio) await begin(run, audio);
      } finally {
        if (!run.source && writing === run) writing = null;  // it never sounded (muted, not loadable): a later question, with the sound back on, may try again
      }
    })().catch(() => {});
  }
  async function begin(run, audio) {
    const buffer = await loadSample(form.dataset.chalk, audio);
    if (run.stopped || (window.MoabSound && !window.MoabSound.enabled())) return;
    const source = audio.createBufferSource(), gain = audio.createGain();
    source.buffer = buffer;
    source.loop = true;
    source.connect(gain);
    gain.connect(audio.destination);
    source.start();
    Object.assign(run, { source, gain, audio });
  }
  function stopWriting() {
    thinking = Math.max(0, thinking - 1);
    if (!thinking) silenceWriting();
  }
  function silenceWriting() {
    thinking = 0;
    const run = writing;
    writing = null;
    if (!run) return;
    run.stopped = true;
    if (!run.source) return;  // still loading (or never started): it will see `stopped`
    try {
      const at = run.audio.currentTime;
      run.gain.gain.setValueAtTime(run.gain.gain.value, at);
      run.gain.gain.linearRampToValueAtTime(0, at + FADE);
      run.source.stop(at + FADE);
    } catch { try { run.source.stop(); } catch { /* already stopped */ } }
  }

  // The clips are fetched into the browser's cache the first time the question box is focused, so the first chalk starts without waiting on the download (the decode still waits for a gesture). Only if one of them may play.
  let warmed = false;
  function warm() {
    if (warmed) return;
    warmed = true;
    if (window.MoabSound && !window.MoabSound.enabled()) return;
    for (const url of [form.dataset.chalk, form.dataset.erase]) {
      try { if (url) Promise.resolve(fetch(url)).catch(() => {}); } catch { /* no fetch: the first play fetches */ }
    }
  }
  input.addEventListener("focus", warm);

  // Erase, the one act behind both the typed command and the board's eraser (#472, eraser.js): clear the view and play the chalk erase once. The eraser's click calls this and nothing else,
  // so the two can never differ. Called from inside a gesture (the submit, the click), which the sound's context needs.
  function erase() {
    clear();
    playSample(form.dataset.erase).catch(() => {}); // Sound is optional, including when the browser blocks playback.
  }

  function reportMessages() {
    // Read the rendered cards so the report reflects live rechecks and the chart's displayed precision.
    const copy = thread.cloneNode(true);
    copy.className = "report-copy";
    copy.removeAttribute("id");
    copy.removeAttribute("aria-live");
    copy.setAttribute("aria-hidden", "true");
    copy.querySelectorAll("button, svg, summary, .meta, .feedback, .feedback-form").forEach((node) => node.remove());
    copy.querySelectorAll(".moab-chart-table").forEach((node) => { node.open = true; });
    document.body.appendChild(copy);
    try {
      return Array.from(copy.querySelectorAll(".msg.q, .msg.a"), (node) => ({
        question: node.classList.contains("q"),
        text: node.innerText.trim(),
      })).filter((message) => message.text);
    } finally {
      copy.remove();
    }
  }

  async function downloadReport() {
    const mine = epoch;
    try {
      const response = await fetch(report.dataset.url, {
        method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ messages: reportMessages() }),
      });
      if (!response.ok) throw new Error("Report request failed");
      const pdf = await response.blob();
      if (mine !== epoch) return;
      const link = document.createElement("a");
      link.download = /filename="([^"]+)"/.exec(response.headers.get("Content-Disposition"))[1];
      link.href = URL.createObjectURL(pdf);
      document.body.appendChild(link);
      try {
        link.click();
      } finally {
        link.remove();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
      }
    } catch {
      if (mine === epoch) say("Could not download the PDF report.", "bad");
    }
  }

  input.addEventListener("input", () => { historyPosition = history.length; });
  input.addEventListener("keydown", (e) => {
    if (e.isComposing || e.altKey || e.ctrlKey || e.metaKey || e.shiftKey) return;
    if (e.key === "ArrowUp" && history.length) {
      if (historyPosition === history.length) draft = input.value;
      historyPosition = Math.max(0, historyPosition - 1);
    } else if (e.key === "ArrowDown" && historyPosition < history.length) {
      historyPosition += 1;
    } else {
      return;
    }
    e.preventDefault();
    input.value = historyPosition === history.length ? draft : history[historyPosition];
  });
  form.addEventListener("submit", (e) => {
    e.preventDefault();
    const text = input.value.trim();
    if (!text) return;
    historyPosition = history.length;
    input.value = "";
    say("");
    if (ERASE.test(text)) {  // a command, not a question (#322): clear the board, play the chalk erase once, and ask the server nothing
      remember(text);
      erase();
      return;
    }
    ask(text);
  });
  // The modem (#309, #338): the server puts data-modem on the form only on the landing of a fresh credential login (every login now, not just the day's first) and on the public board's landing
  // after the eye button was clicked, so this runs once there and never on a restored session. It obeys Party Mode like every sound, except that the eye button's click was judged on the sign-in
  // page (data-modem-entry: the public board itself starts straight-laced, so its own Party Mode says nothing about a click made before it existed). Modest volume, no control. One attempt, never
  // retried: a browser that blocks playback (or Party Mode off) leaves it silent, never an error.
  if (form.dataset.modem && (form.dataset.modemEntry === "true" || !(window.MoabSound && !window.MoabSound.enabled()))) {
    try {
      const modem = new Audio(form.dataset.modem);
      modem.volume = 0.4;
      const started = Promise.resolve(modem.play());
      started.catch(() => {});
      // The dial-up overlay (#368, dialup.js) rides the same branch: it is shown when, and only when, the modem plays, its bar is the clip's clock, and it ends with the clip.
      if (window.MoabDialup) window.MoabDialup.show(modem, started);
    } catch { /* no audio available: silent */ }
  }
  // Party Mode's own words (#338): the empty-state prompt is "Your data, but fun." while it is on. The server draws the right one for the first paint; this keeps it right when the mode changes.
  const prompt = document.querySelector(".welcome-prompt[data-party-text]");
  // Init does not notify listeners, so the prompt is set once from the current mode when the listener is attached (a local "on" with no server key must not leave the default words).
  if (prompt && window.MoabParty) {
    const words = (on) => { prompt.textContent = on ? prompt.dataset.partyText : prompt.dataset.plainText; };
    words(window.MoabParty.on());
    window.MoabParty.onChange(words);
  }
  // Party Mode off means every sound is muted, the looping chalk included: it fades out and stops when the mode goes off, not only when the reply lands.
  if (window.MoabParty) window.MoabParty.onChange((on) => { if (!on) silenceWriting(); });
  if (report) report.addEventListener("click", downloadReport);
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", (e) => { e.preventDefault(); ask(c.dataset.q); }));
  window.MoabShell = { openPin, say, interaction, erase };
})();
