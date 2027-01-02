// Analytics conversation and saved views.
(function () {
  const $ = (id) => document.getElementById(id);
  if (!$("ask") || !window.MoabBind) return;
  const signal = window.MoabBind("shell");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;

  // The rendered board is rebuilt from this payload on the next visit. A poll merges
  // into the payload already held so a refresh keeps the answer's identity.
  function writeHeld(canvas, payload, merge) {
    if (!canvas || !payload || !canvas.parentNode) return;
    let slot = canvas.nextElementSibling;
    if (!slot || !slot.matches("pre.board-held")) {
      slot = document.createElement("pre");
      slot.className = "board-held";
      slot.hidden = true;
      canvas.after(slot);
    }
    const previous = merge ? readHeld(canvas) : null;
    if (merge) showInterpretation(canvas, payload);
    try { slot.textContent = JSON.stringify(previous ? { ...previous, from_cache: false, ...payload } : payload); } catch { slot.remove(); }
  }
  function readHeld(canvas) {
    const slot = canvas?.nextElementSibling;
    if (!slot || !slot.matches("pre.board-held")) return null;
    try { return JSON.parse(slot.textContent); } catch { return null; }
  }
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
  let epoch = 0;  // bumped when the board is cleared (erase), so a reply still in flight does not land in the emptied screen

  async function post(url, body, keepalive = false) {
    const response = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify(body),
      keepalive,
    });
    return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
  }

  const submit = form.querySelector(".send");
  let runningSubmissions = 0;
  function showSubmitState() {
    const running = runningSubmissions > 0;
    submit.disabled = running;
    submit.toggleAttribute("data-running", running);
    submit.setAttribute("aria-label", running ? "Query running" : "Ask");
    submit.title = running ? "Query running" : "Ask";
  }
  showSubmitState(); // A restored section can contain a snapshot of the busy control.

  async function submitQuery(send, url, body, onDuplicate) {
    runningSubmissions += 1;
    showSubmitState();
    try {
      const result = await send(url, body);
      if (result.data.state === "running") {
        onDuplicate?.();
        // Check admission without executing the discarded duplicate.
        const deadline = Date.now() + 30000;
        while (!signal.aborted && Date.now() < deadline) {
          await new Promise((resolve) => setTimeout(resolve, 750));
          if (signal.aborted) break;
          const check = await post(url, { ...body, status_only: true });
          if (check.data.state !== "running") break;
        }
      }
      return result;
    } finally {
      runningSubmissions -= 1;
      showSubmitState();
    }
  }

  const boardWrites = new Set();

  async function writeBoard(url, body) {
    const pending = post(url, body);
    boardWrites.add(pending);
    try {
      return await pending;
    } finally {
      boardWrites.delete(pending);
    }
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
    if (!boardId) {
      boardId = form?.getAttribute("data-board-interaction") || mintId();
      form?.setAttribute("data-board-interaction", boardId);
    }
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
    if (payload.feedback_token) return { answer: payload.feedback_token, interaction: interaction(), ...(board ? { board: true } : {}) };
    if (payload.source === "template" && payload.pin?.target) return { answer: payload.pin.target, interaction: payload.pin.interaction };
    return payload.pin?.id ? { pin: payload.pin.id } : null;
  }
  function rerunFor(binding) {
    if (!binding) return null;
    return async (params) => {
      const mine = epoch;
      const run = params == null ? post : writeBoard;
      say("");
      const { ok, status, data } = await submitQuery(run, form.dataset.rerun, { ...binding, ...(params == null ? {} : { params }), timezone: localZone() });
      if (mine !== epoch) return { error: "" };
      if (data.state === "running") return { error: "" };
      if (data.state === "timed_out") {
        say(data.error, "warn");
        return { error: "" };
      }
      return ok ? data : { error: data.error || "Could not re-run this view.", status };
    };
  }

  // HTMX owns the schedule and request. The island supplies its current controls
  // and adopts the response only if its interaction is still current.
  function pollAnswer(binding, driver, refresh) {
    const poll = $("analytics-refresh");
    if (!binding || !poll) return undefined;
    let accept = null;
    let stopped = false;
    driver.setAttribute("hx-post", form.dataset.rerun);
    driver.setAttribute("hx-trigger", `every ${poll.dataset.beat}s, abos:refocus`);
    driver.setAttribute("hx-swap", "none");
    const configure = (event) => {
      // An open control lives in this island. Replacing the board would close it.
      const island = driver.parentElement;
      const editing = Boolean(island && island.contains(document.activeElement));
      const catchUp = event.detail.triggeringEvent?.type === "abos:refocus";
      const busy = boardWrites.size || editing;
      const tick = stopped || (busy && !catchUp) ? null : refresh(catchUp);
      accept = tick ? (busy ? () => {} : tick.accept) : null;
      if (tick) {
        event.detail.parameters.payload = JSON.stringify({ ...binding, params: tick.params, timezone: localZone() });
        event.detail.headers["X-CSRFToken"] = csrf;
      }
    };
    const before = (event) => { if (!accept) event.preventDefault(); };
    const after = (event) => {
      const apply = accept;
      accept = null;
      const { xhr, successful } = event.detail;
      if (xhr.status === 403) stopped = true;
      if (!apply || !xhr.status || boardWrites.size) return;
      let data;
      try { data = JSON.parse(xhr.responseText); } catch { data = null; }
      if (data?.state === "running") return;
      if (data?.state === "timed_out") {
        say(data.error, "warn");
        return;
      }
      const adopted = apply(successful ? data : null, xhr.status);
      // The canvas declines a poll that a newer filter already superseded.
      // Writing it anyway would put the older filter back in the cache.
      if (adopted) writeHeld(driver.closest(".canvas, .board-view, #board-view-canvas"), data, true);
    };
    driver.addEventListener("htmx:configRequest", configure);
    driver.addEventListener("htmx:beforeRequest", before);
    driver.addEventListener("htmx:afterRequest", after);
    window.htmx.process(driver);
    return () => {
      driver.removeEventListener("htmx:configRequest", configure);
      driver.removeEventListener("htmx:beforeRequest", before);
      driver.removeEventListener("htmx:afterRequest", after);
    };
  }

  const scopePoll = $("analytics-refresh");
  let shelfRevisions;
  const scopeBusy = () => document.querySelector(
    "#selector-integrations :is(:focus, :active, .dragging), #selector-integrations input, " +
    "#pinned-views :is(:focus, :active, .renaming), #template-views :is(:focus, :active), #template-editor[open]"
  );
  scopePoll?.addEventListener("htmx:beforeRequest", (event) => {
    if (event.detail.requestConfig.triggeringEvent?.type !== "abos:refocus" && scopeBusy()) {
      event.preventDefault();
      return;
    }
    shelfRevisions = [window.MoabPins.revision(), window.MoabTemplates.revision()];
  });
  scopePoll?.addEventListener("htmx:afterRequest", (event) => {
    if (!event.detail.successful || scopeBusy()) return;
    let data;
    try { data = JSON.parse(event.detail.xhr.responseText); } catch { return; }
    const [pins, templates] = shelfRevisions;
    if (pins !== null && pins === window.MoabPins.revision()) window.MoabPins.render(data.pins);
    if (templates !== null && templates === window.MoabTemplates.revision()) window.MoabTemplates.refresh(data.templates);
    for (const tile of document.querySelectorAll("#selector-integrations .src[data-key]")) {
      const update = data.sources[tile.dataset.key];
      const ready = update?.state === "ready";
      tile.dataset.state = ready ? "ready" : "unavailable";
      tile.classList.toggle("unavail", !ready);
      tile.draggable = ready;
      const upstreamStatus = tile.querySelector("[data-upstream-status]");
      if (upstreamStatus) upstreamStatus.hidden = !ready || !update.upstream_empty;
      tile.title = update?.title || "Query reader unavailable";
      if (ready) tile.removeAttribute("aria-disabled");
      else tile.setAttribute("aria-disabled", "true");
    }
  });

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

  // The dashboard stage (#202, #558). A pinned kiosk fills the Analytics pane. A chat answer
  // does not: the board is its natural height and the results pane scrolls. This frame is
  // what presents fullscreen.
  // Expand and Close are bare glyphs (the shell's plain-glyph rule). Fullscreen is the browser's,
  // so Escape leaves it. A pinned view's present mode is the kiosk: the same stage, the composer
  // subtracted, and — once the board has more than one page — the existing switch to rotate them.
  // A playlist member still enters that fullscreen. The shell is the fullscreen element, so the
  // reserved dock (and the glyph in it) stays inside the fullscreen subtree and the board ends above it.
  let shellFullscreen = false;
  const ROTATE_MS = 20000;

  function presentedStage() {
    const full = document.fullscreenElement;
    if (full && full.classList.contains("board-stage")) return full;
    return document.querySelector(".board-stage.board-stage-present");
  }

  function syncKiosk() {
    const stage = presentedStage();
    document.body.classList.toggle("board-kiosk", Boolean(stage && stage.hasAttribute("data-kiosk")));
    window.MoabRotation?.sync?.();
  }

  function presentStage(stage) {
    const member = stage.hasAttribute("data-kiosk") && window.MoabRotation?.currentViewInPlaylist?.();
    if (member) {
      // Present the shell, not the stage. The dock is outside the stage, and fullscreening the
      // stage would hide the glyph. board-stage-present keeps the board clear of that dock.
      const shell = document.querySelector(".app-frame");
      stage.classList.add("board-stage-present");
      syncKiosk();
      const request = shell && typeof shell.requestFullscreen === "function" ? shell.requestFullscreen() : null;
      if (request && typeof request.catch === "function") request.catch(() => { shellFullscreen = false; syncKiosk(); });
      return;
    }
    shellFullscreen = false;
    window.ABOSPresentation.present(stage, syncKiosk);
  }

  function dismissStage(stage) {
    shellFullscreen = false;
    window.ABOSPresentation.dismiss(stage);
    window.MoabRotation?.interrupt?.();
    syncKiosk();
  }

  function releaseStages(root) {
    if (!root) return;
    for (const stage of root.querySelectorAll(".board-stage")) stage.dispatchEvent(new Event("board-unmount"));
  }

  // The chat board on screen. A later ordinary answer clears it, so a retained stage does not
  // keep the conversation from scrolling. A pinned kiosk is its own stage.
  function activateStage(stage) {
    for (const node of thread.querySelectorAll(".board-stage-active")) node.classList.remove("board-stage-active");
    if (stage) stage.classList.add("board-stage-active");
  }

  function mountStage(canvas, { kiosk = false } = {}) {
    if (!canvas || canvas.closest(".board-stage")) return;
    const stage = el("div", "board-stage");
    stage.tabIndex = 0;
    stage.setAttribute("role", "region");
    stage.setAttribute("aria-label", "Board");
    if (kiosk) stage.setAttribute("data-kiosk", "");
    const frame = el("div", "board-stage-frame");
    const expand = window.ABOSPresentation.expandButton();
    const close = document.getElementById("board-stage-back").content.firstElementChild.cloneNode(true);
    canvas.replaceWith(stage);
    frame.append(expand, close, canvas);
    stage.append(frame);
    if (kiosk) stage.classList.add("board-stage-active");
    else activateStage(stage);
    if (!kiosk) { bindStage(stage); return; }
    const rotate = el("div", "board-rotate shell-switch-row");
    rotate.hidden = true;
    const rotateSwitch = el("button", "shell-switch");
    rotateSwitch.type = "button";
    rotateSwitch.setAttribute("role", "switch");
    rotateSwitch.setAttribute("aria-label", "Rotate pages");
    rotateSwitch.setAttribute("aria-checked", "false");
    rotateSwitch.append(el("span", "shell-switch-track"));
    rotate.append(el("span", "", "Rotate pages"), rotateSwitch);
    stage.append(rotate);
    bindStage(stage);
  }

  const boundStages = new WeakSet();
  function bindStage(stage) {
    if (!stage || boundStages.has(stage)) return;
    boundStages.add(stage);
    stage.querySelector(".board-expand")?.addEventListener("click", () => presentStage(stage), {signal});
    stage.querySelector(".board-close")?.addEventListener("click", () => dismissStage(stage), {signal});
    stage.addEventListener("pointerdown", (event) => {
      if (event.target.closest("input, textarea, select, button, a, abos-dropdown")) return;
      stage.focus({ preventScroll: true });
    }, {signal});
    const rotateSwitch = stage.querySelector(".board-rotate .shell-switch");
    if (!rotateSwitch) return;
    const rotate = rotateSwitch.closest(".board-rotate");
    let timer = 0;
    const stopRotate = () => { if (timer) clearInterval(timer); timer = 0; };
    const syncPager = () => {
      rotate.hidden = Number(stage.querySelector(".moab-board")?.dataset.pages || 1) < 2;
    };
    const watch = new MutationObserver(syncPager);
    watch.observe(stage, { subtree: true, childList: true, attributes: true, attributeFilter: ["data-pages"] });
    const stop = () => { stopRotate(); watch.disconnect(); };
    signal.addEventListener("abort", stop);
    stage.addEventListener("board-unmount", stop, { once: true });
    rotateSwitch.addEventListener("click", () => {
      const on = rotateSwitch.getAttribute("aria-checked") !== "true";
      rotateSwitch.setAttribute("aria-checked", String(on));
      stopRotate();
      if (!on) return;
      timer = setInterval(() => {
        if (presentedStage() !== stage) return;
        stage.querySelector(".moab-board")?.dispatchEvent(new CustomEvent("board-page", { detail: { delta: 1, wrap: true } }));
      }, ROTATE_MS);
    }, {signal});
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
    }, {signal});
    // Mounted answers can grow after the pending slot has been replaced.
    const resize = new ResizeObserver(followLatest);
    resize.observe(thread);
    resize.observe(results);
    signal.addEventListener("abort", () => resize.disconnect());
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

  function bindCorrection(form, info, asked) {
    const field = form.querySelector("input");
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const text = field?.value.trim();
      if (!text || !asked) return;
      const scope = info.integrations
        ? { integrations: info.integrations.map((item) => item.key) }
        : { integration: info.integration?.key };
      if (!scope.integration && !scope.integrations) return;
      ask(asked, { ...scope, amendment: text, previous: info.summary || "" });
    }, { signal });
  }

  function askedOf(article) {
    const previous = article.previousElementSibling;
    if (!previous?.classList.contains("q")) return "";
    const copy = previous.cloneNode(true);
    copy.querySelectorAll("svg, .q-source").forEach((node) => node.remove());
    return copy.textContent.trim();
  }

  function stripActions(root) {
    root.querySelectorAll(".response-actions, .feedback-form, .pin-control, .expand-control, .shell-ghost").forEach((node) => node.remove());
  }

  // A restored answer keeps the buttons and the correction form, without the listeners
  // that were bound when the answer was first drawn.
  function rebindAnswer(canvas, payload) {
    const article = canvas.closest("article");
    if (article && thread.contains(article)) {
      stripActions(article);
      const asked = askedOf(article);
      const form = payload.interpretation && article.querySelector("form.interp-fix");
      if (form) bindCorrection(form, payload.interpretation, asked);
      answerActions(payload, article, asked);
      return;
    }
    if (!pinnedResult.contains(canvas) || !window.MoabTemplates) return;
    stripActions(pinnedResult);
    window.MoabTemplates.offer(payload, pinnedResult, {
      pin: pinnedResult.dataset.pin,
      template: pinnedResult.dataset.template,
      title: pinnedResult.querySelector("h2")?.textContent || payload.title || "",
    });
  }

  // The interpretation of a generated dashboard (#204): which integration it read, which entities and fields it used, and how it narrowed them, in the schema's own names, so the
  // person can see what the dashboard is made of and correct it. The sentence is the model's reading; the list under it is built by the server from the validated queries.
  // Same age words as the widget provenance line.
  function formatObservedAge(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 5) return "just now";
    if (s < 90) return s + "s ago";
    if (s < 5400) return Math.round(s / 60) + "m ago";
    if (s < 172800) return Math.round(s / 3600) + "h ago";
    return Math.round(s / 86400) + "d ago";
  }

  function observedPhrase(source) {
    const age = source && source.age_seconds;
    if (typeof age !== "number" || !Number.isFinite(age)) return "";
    return "observed " + formatObservedAge(age);
  }

  function responseModelSizers() {
    const node = document.getElementById("query-response-model-sizers");
    if (!node) return [];
    try {
      const parsed = JSON.parse(node.textContent || "");
      return Array.isArray(parsed) ? parsed.filter((name) => typeof name === "string" && name) : [];
    } catch { return []; }
  }

  // Badge, then the composer model when one served the answer, then the observed time.
  // Hidden sizers keep those columns the same width for Cache, Local, and Remote.
  function responseInfo(source, servedModel) {
    const line = el("div", "query-response-info");
    const label = source.mode === "source" ? "Remote" : "Local";
    const badge = el("span", "badge query-provenance--" + label.toLowerCase());
    badge.append(el("span", "query-response-copy", label));
    const routeSizer = el("span", "query-response-sizer", "Remote");
    routeSizer.setAttribute("aria-hidden", "true");
    badge.append(routeSizer);
    const model = el("span", "query-response-model");
    if (servedModel) model.append(el("span", "query-response-copy", servedModel));
    for (const name of responseModelSizers()) {
      const sizer = el("span", "query-response-sizer", name);
      sizer.setAttribute("aria-hidden", "true");
      model.append(sizer);
    }
    line.append(badge, model, el("span", "query-response-observed", observedPhrase(source)));
    return line;
  }

  function interpretation(info, datasets, servedModel) {
    const card = el("section", "interp");
    card.setAttribute("aria-label", "How this was interpreted");
    const head = el("div", "interp-head");
    const used = info.integrations || [info.integration];  // a question over several selected integrations (#285) lists them all; one is the single-integration answer
    const names = used.map((i) => nameOf(i.key, i.display_name));  // the viewer's own name for a source, when they gave one (#289)
    const joined = names.length > 1 ? names.slice(0, -1).join(", ") + " and " + names[names.length - 1] : names[0];
    const staged = [], direct = [], statements = [], files = [];
    used.forEach((integration, index) => {
      const name = names[index];
      if (integration.kind === "document") {
        files.push(name);
        return;
      }
      const sources = info.queries.filter((q) => (q.integration || info.integration.key) === integration.key)
        .map((q) => datasets?.[q.id]?.source);
      if (!sources.length || sources.some((source) => source?.mode !== "source")) staged.push(name);
      if (sources.some((source) => source?.mode === "source" && source.outcome !== "stated")) direct.push(name);
      if (sources.some((source) => source?.mode === "source" && source.outcome === "stated")) statements.push(name);
    });
    const phrase = (xs) => (xs.length > 1 ? xs.slice(0, -1).join(", ") + " and " + xs[xs.length - 1] : xs[0]);
    const from = [
      staged.length && "the staged " + phrase(staged) + " data",
      direct.length && phrase(direct) + " directly",
      statements.length && (statements.length === 1 ? "a source statement by " : "source statements by ") + phrase(statements),
      files.length && (files.length > 1 ? "the uploaded files " : "the uploaded file ") + phrase(files),
    ].filter(Boolean).join(" and ");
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
      const source = datasets?.[q.id]?.source;
      if (source && source.outcome !== "unavailable") {
        // A compiled-plan replay still reads current rows, so the badge stays Local or Remote.
        item.append(responseInfo(source, typeof servedModel === "string" ? servedModel.trim() : ""));
      }
      list.append(item);
    }
    card.append(list);
    return card;
  }

  function showInterpretation(canvas, payload, asked) {
    const anchor = canvas.closest(".board-stage") || canvas;
    const previous = anchor.previousElementSibling;
    const current = previous?.matches(".interp") ? previous : null;
    if (!payload.interpretation) {
      current?.remove();
      return;
    }
    const card = interpretation(payload.interpretation, payload.datasets, payload.served_model);
    const existingForm = current?.querySelector(".interp-fix");
    if (existingForm) {
      for (const child of [...current.children]) {
        if (child !== existingForm) child.remove();
      }
      existingForm.before(...card.children);
    } else {
      if (asked) card.append(correctionForm(payload.interpretation, asked));
      if (current) current.replaceWith(card);
      else anchor.before(card);
    }
  }

  function correctionForm(info, asked) {
    const fix = el("form", "interp-fix");
    const input = el("input");
    input.type = "text"; input.maxLength = 500; input.placeholder = "Not what you meant? Say what to change"; input.setAttribute("aria-label", "Correct this interpretation");
    input.setAttribute("data-section-draft", "");
    const send = el("button", "", "Correct");
    send.type = "submit";
    fix.append(input, send);
    bindCorrection(fix, info, asked);
    return fix;
  }

  function board(canvas, b) {
    const view = el("div", "board-view");
    view.append(el("h3", "board-title", b.title));
    if (b.description) view.append(el("p", "board-description", b.description));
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
    if (window.MoabCanvas.isEmptyAnswer(payload)) {
      a.append(canvas);
      updateThread(() => {
        slot.replaceWith(a);
        // Empty, unavailable, and unsupported answers are ordinary follow-ups: clear the
        // pane-filling stage so a retained board does not keep overflow hidden (#202).
        activateStage(null);
        draw(canvas, payload);
      });
      if (payload.provenance) answerActions(payload, a, asked);
      return;
    }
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
      if (payload.shape === "board" && !payload.board) mountStage(canvas);
      else activateStage(null);
      draw(canvas, payload, { asked });
    });
    answerActions(payload, a, asked);
  }

  function answerActions(payload, a, asked) {
    if (window.MoabTraining) window.MoabTraining.answered(payload, a);  // the thumbs first: the pin control (#229) goes into their row, so each response carries its own, side by side
    if (window.MoabPins) window.MoabPins.offer(payload, a);
    if (window.MoabTemplates) window.MoabTemplates.offer(payload, a, { title: asked });
    if (window.MoabBoardView && payload.feedback_token && !payload.board && !window.MoabCanvas.isEmptyAnswer(payload)) {
      expandControl(payload, a, asked);
    }
    if (payload.provenance) {
      let actions = a.querySelector(".response-actions");
      if (!actions) {
        actions = el("div", "response-actions");
        a.append(actions);
      }
      actions.append(el("span", "response-provenance", payload.provenance));
    }
  }

  // The Expand control (#362, WS11): beside the pin control, in the row of the answer's thumbs. Offered for answers the server can re-run, signed in only.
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

  let contextEpoch = 0;
  let defaultOpen = null;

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
    if (runningSubmissions) return;
    defaultOpen = null;
    const mine = epoch;
    const askedContext = contextEpoch;
    // closePin drops the board on screen. An applied template stays applied until clear, another view, or a source change.
    const appliedId = pinnedResult?.dataset.template || "";
    const appliedDefault = "defaultTemplate" in pinnedResult.dataset;
    closePin();
    if (appliedId) {
      pinnedResult.dataset.template = appliedId;
      if (appliedDefault) pinnedResult.dataset.defaultTemplate = "";
      document.querySelector(`#template-views .view[data-key="${CSS.escape(appliedId)}"] .view-label`)?.setAttribute("aria-current", "true");
    }
    const helping = HELP.test(text);
    // The sources a question is asked across: everything switched on (one is the single-integration path, several are answered together, #285), or the ones a correction re-asks against.
    // A help request is scoped by the whole selection, below. Nothing on is the question box as it always was.
    const sources = helping ? [] : correction.integrations || (correction.integration ? [correction.integration] : picked());
    remember(text, helping ? picked() : sources);
    const scope = sources.length > 1 ? { integrations: sources } : sources.length ? { integration: sources[0] } : {};
    question(text, false, sources.map(nameOf).join(" + "));
    const slot = add(el("div", "msg pending", helping ? "Finding help…" : sources.length ? "Generating…" : "Composing…"));
    const help = helping ? { selection: picked(), recent: window.MoabTraining ? window.MoabTraining.recent() : [] } : {};  // what the help answer is drawn from: the sources on, and the board's recent answers (signed handles)
    // A template still applied constrains this generation to its layout. Help is not a data question, so it does not send the template.
    const applied = !helping && appliedId ? { template: appliedId } : {};
    let result = null;
    try { result = await submitQuery(post, form.dataset.url, { question: text, timezone: localZone(), interaction: interaction(), ...scope, ...help, ...applied, ...(helping ? {} : correction) }, () => updateThread(() => slot.remove())); } catch (e) { /* fetch rejected: offline, aborted */ }
    if (mine !== epoch) return;  // the board was erased: its chalk is already silenced
    if (askedContext !== contextEpoch) {
      updateThread(() => slot.remove());
      return;
    }
    const data = result?.data;
    // A 400 names the mistake in result.data.error (choose a source, the length limit). Show that sentence and leave the board in place. Any other failure is the empty state.
    if (data?.state === "running") return;
    if (data?.error && (result.status === 400 || data.state === "timed_out")) {
      const notice = el("article", "msg a");
      notice.setAttribute("role", "status");
      notice.append(el("p", "", result.data.error));
      updateThread(() => slot.replaceWith(notice));
      return;
    }
    if (result?.ok && data && !result.data.error
        && (data.lang || data.board || data.needs_selection?.length || window.MoabCanvas.isEmptyAnswer(data))) {
      answer(data, slot, text);
      return;
    }
    answer({ outcome: "unavailable" }, slot, text);
  }

  // The view a payload is, drawn into a canvas element: a published board's embed, or the composed view mounted as an island with the controls' re-run (the conversation's answers and the board view
  // share this).
  function draw(canvas, payload, options) {
    showInterpretation(canvas, payload, options?.asked);
    if (payload.board) board(canvas, payload.board);
    else {
      const binding = bindingFor(payload, options);
      window.MoabCanvas.mount(canvas, payload, {
        checkNow, rerun: rerunFor(binding),
        poll: binding ? (driver, refresh) => {
          pollAnswer(binding, driver, refresh);
          // The driver is created after the snapshot's pollers were marked.
          // Arm it for the painted catch-up, or start it if that event already ran.
          if (options?.catchUp) armRestoredPoll(driver);
        } : null,
        // The island adopts a filter here, before the next poll. The held copy has to match.
        accepted: (fresh) => writeHeld(canvas, fresh, true),
      });
    }
    writeHeld(canvas, payload);
  }

  let pinEpoch = 0;
  // keepEpoch is a rotation commit. That open already owns pinEpoch, so replacing the board
  // on screen must not retire the open that is about to mount the next one.
  function closePin(options) {
    const keepEpoch = Boolean(options && options.keepEpoch);
    // The applied template ends here even when the board is already hidden (clear, a pin, a source change).
    delete pinnedResult.dataset.defaultTemplate;
    delete pinnedResult.dataset.template;
    document.getElementById("template-views")?.querySelector("[aria-current]")?.removeAttribute("aria-current");
    if (pinnedResult.hidden) {
      window.MoabRotation?.sync?.();
      return;
    }
    if (!keepEpoch) pinEpoch += 1;
    $("pinned-views").querySelector("[aria-current]")?.removeAttribute("aria-current");
    releaseStages(pinnedResult);
    const previous = pinnedResult.querySelector(".board-view");
    if (previous) window.MoabCanvas.unmount(previous);
    pinnedResult.replaceChildren();
    pinnedResult.hidden = true;
    delete pinnedResult.dataset.pin;
    delete pinnedResult.dataset.template;
    window.MoabRotation?.sync?.();
  }

  // A rotation open leaves the presented board mounted until its own response is ready.
  // The swap is dropped when pause, or a newer open, wins during the request.
  function beginOpen(source) {
    if (source !== "rotation") window.MoabRotation?.interrupt?.();
    const held = source === "rotation";
    if (!held) closePin();
    const mine = ++pinEpoch;
    const generation = held ? window.MoabRotation?.generation?.() : 0;
    const current = () => mine === pinEpoch && (!held || Boolean(window.MoabRotation?.playing?.(generation)));
    return { held, current };
  }

  function ensureKioskStage() {
    const stage = pinnedResult.querySelector(".board-stage");
    if (stage) return stage;
    const canvas = pinnedResult.querySelector(".board-view");
    if (!canvas) return null;
    mountStage(canvas, { kiosk: true });
    return pinnedResult.querySelector(".board-stage");
  }

  async function openPin(id, title, source) {
    const open = beginOpen(source);
    const heading = el("h2", "", title.trim());
    const canvas = el("div", "board-view");
    const show = () => {
      pinnedResult.append(heading, canvas);
      pinnedResult.dataset.pin = id;
      $("pinned-views").querySelector(`.view[data-key="${id}"] .view-label`)?.setAttribute("aria-current", "true");
      pinnedResult.hidden = false;
      window.MoabPins.share(id, heading);
      window.MoabRotation?.sync?.();
    };
    if (!open.held) {
      show();
      canvas.textContent = "Opening…";
    }
    try {
      const zone = encodeURIComponent(localZone());
      const response = await fetch(`${form.dataset.pins}/${id}${zone ? `?timezone=${zone}` : ""}`);
      if (!open.current()) return null;
      if (response.status === 404) {
        if (open.held) return false;
        canvas.textContent = "That pinned answer is not available to your role.";
        return false;
      }
      const payload = await response.json();
      if (!open.current()) return null;
      if (!response.ok) {
        if (payload.state && payload.state !== "unavailable") window.MoabPins.mark(id, payload.state);
        if (open.held) return false;
        canvas.textContent = "";
        draw(canvas, { outcome: "unavailable" });
        return false;
      }
      if (!open.current()) return null;
      if (Array.isArray(payload.sources)) window.MoabSelection?.selectSources(payload.sources);
      if (open.held) {
        closePin({ keepEpoch: true });
        show();
      }
      window.MoabPins.mark(id, "ok");
      canvas.textContent = "";
      if (payload.shape === "board" && !payload.board) mountStage(canvas, { kiosk: true });
      draw(canvas, payload);
      if (window.MoabTemplates) window.MoabTemplates.offer(payload, pinnedResult, { pin: id });
      return true;
    } catch {
      if (!open.current()) return null;
      if (open.held) return false;
      canvas.textContent = "";
      draw(canvas, { outcome: "unavailable" });
      return false;
    }
  }

  // Expand (#362, WS11): any answer opens in the full-screen board view. The answer is re-run through its signed handle with `board`, so a Stack the board library can draw comes back as a board, the
  // same derivation a pin has; the conversation keeps the answer where it was.
  async function expand(payload, title) {
    const rerun = rerunFor(bindingFor(payload, { board: true }));
    if (!rerun || !window.MoabBoardView) return;
    const frame = window.MoabBoardView.open({ title: title || payload.title || "Answer" });
    const fresh = await rerun(null).catch(() => null);  // an open, not a choice: no params, so the server draws the state it holds and keeps it as it was
    if (frame.closed) return;
    if (!fresh || fresh.error) {
      frame.show({}, (canvas) => draw(canvas, { outcome: "unavailable" }));
      return;
    }
    const shown = { ...fresh, pin: payload.pin, feedback_token: payload.feedback_token };  // the same answer: its handle and pin offer stay the ones it was delivered with
    frame.show(shown, (canvas) => draw(canvas, shown, { board: true }), "Expanded from the conversation · the answer above is unchanged");
  }

  // Erase resets the response view while keeping the selected sources.
  function clear() {
    // Drop every held copy of this route before the next leave snapshots the zero board.
    document.dispatchEvent(new CustomEvent("abos:section-forget", {
      detail: { route: location.pathname + location.search },
    }));
    // A closed expanded board can leave its payload beside the replacement canvas.
    document.querySelectorAll("#board-view pre.board-held").forEach((node) => node.remove());
    window.MoabRotation?.interrupt?.();
    closePin();
    epoch += 1;
    releaseStages(thread);
    for (const canvas of Array.from(thread.querySelectorAll(".canvas"))) window.MoabCanvas.unmount(canvas);
    for (const message of Array.from(thread.querySelectorAll(".msg"))) message.remove();
    if (welcome && !welcome.parentNode) thread.appendChild(welcome);
    boardId = null;  // the next board is a new interaction: whatever the server held open for this one is no longer addressed
    form?.removeAttribute("data-board-interaction");
    say("");
    if (window.MoabTraining) window.MoabTraining.cleared();
  }

  async function openTemplate(id, title, source) {
    const open = beginOpen(source);
    const heading = el("h2", "", title.trim());
    const canvas = el("div", "board-view");
    const show = () => {
      pinnedResult.append(heading, canvas);
      pinnedResult.dataset.template = id;
      if (source === "default") pinnedResult.dataset.defaultTemplate = "";
      const current = document.querySelector(`#template-views .view[data-key="${id}"] .view-label`);
      if (current) current.setAttribute("aria-current", "true");
      pinnedResult.hidden = false;
      window.MoabRotation?.sync?.();
    };
    if (!open.held) {
      show();
      canvas.textContent = "Opening…";
    }
    try {
      const response = await fetch(`${form.dataset.templates}/${id}`);
      if (!open.current()) return null;
      if (response.status === 404) {
        if (open.held) return false;
        canvas.textContent = "That template is not available to you.";
        return false;
      }
      const payload = await response.json();
      if (!open.current()) return null;
      if (!response.ok) {
        if (open.held) return false;
        canvas.textContent = payload.error || "That template could not be opened.";
        return false;
      }
      if (!open.current()) return null;
      if (open.held) {
        closePin({ keepEpoch: true });
        show();
      }
      canvas.textContent = "";
      if (payload.shape === "board" && !payload.board) mountStage(canvas, { kiosk: true });
      draw(canvas, payload);
      if (window.MoabPins) window.MoabPins.offer(payload, pinnedResult);
      if (window.MoabTemplates) window.MoabTemplates.offer(payload, pinnedResult, { template: id });
      return true;
    } catch {
      if (!open.current()) return null;
      if (open.held) return false;
      canvas.textContent = "";
      draw(canvas, { outcome: "unavailable" });
      return false;
    }
  }

  window.MoabShell = { openPin, closePin, openTemplate, ensureKioskStage, say, interaction };
  if (!form) return;

  // One write for every context change (scope card, cycling, dismiss). The first paint does not post:
  // selector.js renders before this listener exists, and the script already holds what the server drew.
  // Saves run one at a time, in the order the viewer made them, so a slow earlier save cannot land last.
  // `acknowledged` is the last serial the server accepted. `desired` is the selection on screen, and a
  // failed save does not change it: an earlier failure must not pretend a newer selection was never made.
  // Each selection takes the next `seq`. The server keeps the highest one, so the save sent on the way
  // out still wins when the earlier request arrives after the page is gone.
  const contextKeys = () => JSON.stringify([...picked()].sort());
  let boardContext = contextKeys();
  let acknowledged = JSON.stringify(JSON.parse($("selected-context")?.textContent || "[]"));
  let desired = acknowledged;
  let acknowledgedSeq = 0;
  let desiredSeq = 0;
  let sentSeq = 0;
  let seq = 0;
  let inflight = null;
  let lastSaveFailed = false;
  function openDefault(item) {
    if (item) openTemplate(item.id, item.title, "default");
  }
  const initialDefault = $("default-template");
  if (initialDefault) {
    const item = JSON.parse(initialDefault.textContent);
    initialDefault.remove();
    requestAnimationFrame(() => {
      if (!signal.aborted && contextEpoch === 0 && pinEpoch === 0 && epoch === 0) openDefault(item);
    });
  }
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
      // A keepalive copy of this same save may already have landed. Do not treat that as a failure.
      if (serial === desired && acknowledgedSeq < saveSeq) lastSaveFailed = true;
      else if (serial !== desired) writeContext();
      return false;
    }
    if (saveSeq >= acknowledgedSeq) {
      acknowledged = serial;
      acknowledgedSeq = saveSeq;
      if (serial === desired) lastSaveFailed = false;
    }
    writeContext();
    return true;
  }
  function postContext(serial, saveSeq, keepalive) {
    return post(form.dataset.context, { sources: JSON.parse(serial), seq: saveSeq }, keepalive);
  }
  // `own` is false when this is a second copy of a save already on the wire. That copy must not take
  // over `inflight`: the page is still waiting on the first request, and both carry the same seq.
  function sendContext(serial, saveSeq, keepalive, own) {
    if (own) {
      inflight = { serial, saveSeq };
      lastSaveFailed = false;
    }
    sentSeq = Math.max(sentSeq, saveSeq);
    const done = postContext(serial, saveSeq, keepalive).then(
      (result) => {
        const ok = Boolean(result && result.ok);
        if (own) {
          if (ok && defaultOpen && saveSeq === desiredSeq &&
              defaultOpen.context === contextEpoch && defaultOpen.pin === pinEpoch &&
              defaultOpen.board === epoch && !signal.aborted &&
              JSON.stringify(result.data.sources) === serial) {
            defaultOpen = null;
            openDefault(result.data.default_template);
          }
          return finish(serial, saveSeq, ok);
        }
        if (ok && saveSeq >= acknowledgedSeq) {
          acknowledged = serial;
          acknowledgedSeq = saveSeq;
          if (serial === desired) lastSaveFailed = false;
        } else if (!ok && serial === desired && acknowledgedSeq < saveSeq) lastSaveFailed = true;
        return ok;
      },
      () => {
        if (own) return finish(serial, saveSeq, false);
        if (serial === desired && acknowledgedSeq < saveSeq) lastSaveFailed = true;
        return false;
      },
    );
    if (own && inflight && inflight.saveSeq === saveSeq) inflight.done = done;
    return done;
  }
  function writeContext() {
    if (inflight) return;
    if (desired === acknowledged && !lastSaveFailed) return;
    if (desiredSeq <= sentSeq && !lastSaveFailed) return;
    sendContext(desired, desiredSeq, false, true);
  }
  // A newer selection has not been put on the wire. One that is already in flight is not "unsent":
  // leaving still has to wait for it, because that request has no keepalive and unload cancels it.
  function latestUnsent() {
    if (!form.dataset.context || desiredSeq === 0) return false;
    if (inflight && inflight.saveSeq === desiredSeq) return false;
    if (desiredSeq <= sentSeq && !lastSaveFailed) return false;
    if (acknowledgedSeq >= desiredSeq && !lastSaveFailed) return false;
    return true;
  }
  function uncommitted() {
    if (!form.dataset.context || desiredSeq === 0) return false;
    return !(acknowledgedSeq >= desiredSeq && !lastSaveFailed);
  }
  function deliverLatest(keepalive) {
    return sendContext(desired, desiredSeq, keepalive, !inflight);
  }
  // Navigation and sign-out discard this page. Wait until the server has the selection on screen,
  // including when that save is already in flight, so the next board read is not the previous row.
  // An Apps order still on the wire joins this wait. This listener is the one that stops the click:
  // selector.js loads first and only reports the pending order.
  function orderHold() {
    const read = window.MoabSelection && window.MoabSelection.pendingOrderHold;
    return typeof read === "function" ? read() : null;
  }
  function holdContext(event, resume) {
    const order = orderHold();
    if (!uncommitted() && !order) return;
    event.preventDefault();
    const flight = inflight;
    let context;
    if (!uncommitted()) context = Promise.resolve();
    else {
      const pending = latestUnsent() || !flight || flight.saveSeq !== desiredSeq || !flight.done
        ? deliverLatest(true)
        : flight.done;
      context = pending.then(() => {
        if (!uncommitted()) return;
        return deliverLatest(true).then(() => undefined, () => undefined);
      }, () => undefined);
    }
    Promise.all([context, order || Promise.resolve()]).then(resume, resume);
  }
  document.addEventListener("click", (event) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const target = event.target;
    const link = target && target.closest ? target.closest("a[href]") : null;
    if (!link || (link.target && link.target !== "_self") || link.hasAttribute("download")) return;
    const href = link.getAttribute("href");
    if (!href || href.charAt(0) === "#") return;
    holdContext(event, () => { window.location.assign(link.href); });
  }, {capture: true, signal});
  document.addEventListener("submit", (event) => {
    const formEl = event.target;
    if (!formEl || formEl === form || !formEl.getAttribute) return;
    const action = (formEl.getAttribute("action") || "").split("?")[0];
    if (!action.endsWith("/logout/")) return;
    holdContext(event, () => { formEl.submit(); });
  }, {capture: true, signal});
  window.addEventListener("pagehide", () => {
    // Uncontrolled leave cannot wait. The in-flight save was sent without keepalive, so send the
    // same selection again; unload does not cancel a keepalive request, and an equal seq is idempotent.
    if (uncommitted()) deliverLatest(true);
  }, {signal});
  $("context-tiles")?.addEventListener("contextchange", () => {
    const context = contextKeys();
    if (context !== boardContext) {
      boardContext = context;
      contextEpoch += 1;
      if ("defaultTemplate" in pinnedResult.dataset) closePin();
      defaultOpen = { context: contextEpoch, pin: pinEpoch, board: epoch };
    }
    const source = activeSource();
    if (source !== historySource) resetRecall();
    historySource = source;
    persistContext();
  });
  input.addEventListener("input", () => { historyPosition = null; });
  document.addEventListener("fullscreenchange", () => {
    const full = document.fullscreenElement;
    if (full && full.classList.contains("app-frame")) shellFullscreen = true;
    else if (!full && shellFullscreen) {
      shellFullscreen = false;
      const stage = document.querySelector(".board-stage.board-stage-present");
      if (stage) { dismissStage(stage); return; }
    }
    syncKiosk();
  }, {signal});
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      const full = document.fullscreenElement;
      const stage = document.querySelector(".board-stage.board-stage-present");
      // A stage that is itself fullscreen is the browser's (Escape leaves it). Shell fullscreen
      // and the CSS present fallback both carry board-stage-present, and Escape leaves those here
      // so the reserved dock does not stay presented after the browser chrome returns.
      if (stage && (!full || full.classList.contains("app-frame"))) {
        event.preventDefault();
        dismissStage(stage);
        return;
      }
      if (!full) return;
    }
    // Plain arrows already move through the question box (history and context). They turn a
    // board's pages only while the board itself has focus, and never while an input does.
    if (event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
    if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
    const active = document.activeElement;
    if (!active || active.closest("input, textarea, select, #ask")) return;
    const stage = active.closest(".board-stage");
    if (!stage) return;
    event.preventDefault();
    stage.querySelector(".moab-board")?.dispatchEvent(new CustomEvent("board-page", { detail: event.key === "ArrowRight" ? 1 : -1 }));
  }, {signal});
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
    if (!text || (runningSubmissions && !ERASE.test(text))) return;
    historyPosition = null;
    input.value = "";
    say("");
    if (ERASE.test(text)) {
      clear();
      return;
    }
    ask(text);
  });
  $("analytics-print")?.addEventListener("click", () => window.print(), {signal});
  $("clear-board").addEventListener("click", clear);
  document.querySelectorAll(".chip").forEach((c) => c.addEventListener("click", (e) => { e.preventDefault(); ask(c.dataset.q); }));

  // A restored section is painted HTML. Mount the held payloads back into their canvases,
  // including an open full-screen board, and rebind stages and answer actions. The first
  // visit has no held payload, so this does nothing.
  // The canvas poller is mounted from the effect after this script returns. Until the
  // painted event, a restored driver waits with the other pollers; after it, the driver
  // catches up itself. An expanded answer asks for `board` on every re-run.
  let catchingUp = false;
  document.addEventListener("abos:section-painted", () => { catchingUp = false; }, {signal});
  function armRestoredPoll(driver) {
    if (!driver || !window.htmx) return;
    if (catchingUp) driver.setAttribute("data-section-wait", "");
    else window.htmx.trigger(driver, "abos:refocus");
  }
  const overlay = $("board-view");
  const overlayCanvas = $("board-view-canvas");
  const heldNodes = [
    ...thread.querySelectorAll(".canvas"),
    ...pinnedResult.querySelectorAll(".board-view"),
  ];
  if (overlayCanvas && overlay && !overlay.hidden) heldNodes.push(overlayCanvas);
  for (const canvas of heldNodes) {
    if (canvas.classList.contains("board-view") && canvas.parentElement?.closest(".board-view, .canvas")) continue;
    const payload = readHeld(canvas);
    if (!payload) continue;
    catchingUp = true;
    canvas.replaceChildren();
    const expanded = canvas.id === "board-view-canvas" && !payload.board;
    draw(canvas, payload, { board: expanded, catchUp: true });
    rebindAnswer(canvas, payload);
  }
  for (const stage of document.querySelectorAll("#analytics-results .board-stage")) bindStage(stage);
})();
