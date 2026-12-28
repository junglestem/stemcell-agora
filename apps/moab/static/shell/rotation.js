// Board rotation (#424, #430). Membership is a checkbox on each shelf item (E13). The dwell is the
// Rotation interval field (E11). Play and Pause share one bare glyph button right of Clear board,
// fixed at the same dock coordinates across chat, displayed views, fullscreen, and rotation.
(function () {
  const PLAY_PATH = "M8 5v14l11-7z";
  const PAUSE_PATH = "M6 5h4v14H6zm8 0h4v14h-4z";
  const dock = document.getElementById("dock");
  const pinnedResult = document.getElementById("pinned-result");
  const player = document.getElementById("rotation-player");
  const button = document.getElementById("rotation-toggle");
  const secondsInput = document.getElementById("rotation-seconds");
  const meta = document.querySelector('meta[name="csrf-token"]');
  if (!player || !button || !meta || !window.MoabBind) return;
  const signal = window.MoabBind("rotation");
  const glyphPath = button.querySelector("path");

  const csrf = meta.content;
  const url = player.dataset.url;
  let stored = { seconds: 20, pins: [], templates: [] };
  try { stored = JSON.parse(document.getElementById("rotation-state")?.textContent || "{}"); } catch (e) { /* the field keeps its own default */ }
  // A restored section already shows the playlist as it was. Checkboxes in the markup win
  // over the JSON island, which still holds the membership from the first paint.
  const renderedBoxes = [...document.querySelectorAll("[data-rotation-kind]")];
  const pinSet = new Set();
  const templateSet = new Set();
  if (renderedBoxes.length) {
    for (const box of renderedBoxes) {
      if (!box.checked) continue;
      (box.dataset.rotationKind === "template" ? templateSet : pinSet).add(String(box.dataset.rotationId));
    }
  } else {
    for (const id of stored.pins || []) pinSet.add(String(id));
    for (const id of stored.templates || []) templateSet.add(String(id));
  }

  let phase = "stopped";  // stopped | playing | paused
  let index = 0;
  let timer = 0;
  let token = 0;
  let flight = null;
  let dirty = false;

  const say = (text, tone) => { if (window.MoabShell && window.MoabShell.say) window.MoabShell.say(text, tone); };
  const titleOf = (view) => view.querySelector(".view-label")?.textContent || "";
  const kindOf = (view) => (view.closest("#template-views") || view.dataset.system === "true" ? "template" : "pin");
  const chosen = (kind) => (kind === "template" ? templateSet : pinSet);

  function seconds() {
    const value = Number(secondsInput && secondsInput.value);
    if (!Number.isInteger(value) || value < 1 || value > 3600) return Number(stored.seconds) || 20;
    return value;
  }

  function label(action) {
    const isPlaying = action === "Pause";
    if (glyphPath) glyphPath.setAttribute("d", isPlaying ? PAUSE_PATH : PLAY_PATH);
    button.dataset.glyph = isPlaying ? "pause" : "play";
    button.setAttribute("aria-label", action);
    button.title = action;
  }

  function playlist() {
    const items = [];
    const seen = new Set();
    const add = (kind, id, title) => {
      const key = kind + ":" + id;
      if (!id || seen.has(key)) return;
      seen.add(key);
      items.push({ kind, id, title });
    };
    const pinned = [...document.querySelectorAll("#pinned-views .view")];
    for (const view of pinned) {
      if (view.dataset.system === "true") continue;
      const box = view.querySelector("[data-rotation-kind='pin']");
      if (box && box.checked) add("pin", box.dataset.rotationId, titleOf(view));
    }
    for (const view of document.querySelectorAll("#template-views .view")) {
      const box = view.querySelector("[data-rotation-kind='template']");
      if (box && box.checked) add("template", box.dataset.rotationId, titleOf(view));
    }
    for (const view of pinned) {
      if (view.dataset.system !== "true") continue;
      const box = view.querySelector("[data-rotation-kind='template']");
      if (box && box.checked) add("template", box.dataset.rotationId, titleOf(view));
    }
    return items;
  }

  function memberCount() {
    return pinSet.size + templateSet.size;
  }

  function presentedStage() {
    const full = document.fullscreenElement;
    if (full && full.classList && full.classList.contains("board-stage")) return full;
    return document.querySelector(".board-stage.board-stage-present");
  }

  function displayedView() {
    if (pinnedResult && !pinnedResult.hidden) {
      if (pinnedResult.dataset.pin) return { kind: "pin", id: String(pinnedResult.dataset.pin) };
      if (pinnedResult.dataset.template) return { kind: "template", id: String(pinnedResult.dataset.template) };
    }
    if (presentedStage()) return { kind: "stage", id: "" };
    return null;
  }

  function inPlaylist(view) {
    if (!view || !view.id) return false;
    if (view.kind === "template") return templateSet.has(view.id);
    if (view.kind === "pin") return pinSet.has(view.id);
    return false;
  }

  function currentViewInPlaylist() {
    return inPlaylist(displayedView());
  }

  function syncChrome() {
    if (!dock || (!document.body.classList.contains("board-rotation") && !document.body.classList.contains("board-player"))) {
      document.body.style.removeProperty("--rotation-chrome");
      return;
    }
    const top = dock.getBoundingClientRect().top;
    if (top > 0 && top < window.innerHeight) {
      document.body.style.setProperty("--rotation-chrome", `${Math.ceil(window.innerHeight - top)}px`);
    }
  }

  function releaseStage() {
    document.body.classList.remove("board-rotation", "board-player", "board-kiosk");
    document.body.style.removeProperty("--rotation-chrome");
    for (const stage of document.querySelectorAll(".board-stage.board-stage-present")) stage.classList.remove("board-stage-present");
  }

  function interrupt() {
    if (phase === "stopped") return;
    phase = "stopped";
    token += 1;
    if (timer) clearTimeout(timer);
    timer = 0;
    label("Play");
    releaseStage();
    syncPlayer();
  }

  function syncPlayer() {
    const any = memberCount() > 0;
    if (!any) interrupt();
    const view = displayedView();
    const visible = view ? inPlaylist(view) : any;
    if (!visible && phase !== "stopped") interrupt();
    player.hidden = !visible;
    const stage = presentedStage();
    const holdSlot = visible && Boolean(stage && stage.classList.contains("board-stage-present"));
    document.body.classList.toggle("board-player", holdSlot);
    syncChrome();
  }

  function ensure(view) {
    const id = view.dataset.key;
    if (!id) return;
    const kind = kindOf(view);
    let box = view.querySelector("[data-rotation-kind]");
    if (!box) {
      const choice = document.createElement("label");
      choice.className = "shell-checkbox";
      box = document.createElement("input");
      box.type = "checkbox";
      choice.append(box);
      view.prepend(choice);
    }
    box.dataset.rotationKind = kind;
    box.dataset.rotationId = id;
    box.setAttribute("aria-label", "Include " + (titleOf(view) || "this board") + " in the rotation");
    box.checked = chosen(kind).has(String(id));
  }

  function decorate(root) {
    if (!root) return;
    for (const view of root.querySelectorAll(".view")) ensure(view);
  }

  const observers = [];
  function watch(root) {
    if (!root) return;
    const observer = new MutationObserver(() => {
      decorate(root);
      prune();
    });
    observer.observe(root, { childList: true });
    observers.push(observer);
  }

  function prune() {
    const pins = new Set(
      [...document.querySelectorAll("#pinned-views .view")]
        .filter((view) => view.dataset.system !== "true")
        .map((view) => view.dataset.key),
    );
    const templates = new Set([
      ...[...document.querySelectorAll("#template-views .view")].map((view) => view.dataset.key),
      ...[...document.querySelectorAll("#pinned-views .view[data-system='true']")].map((view) => view.dataset.key),
    ]);
    let changed = false;
    for (const id of [...pinSet]) if (!pins.has(id)) { pinSet.delete(id); changed = true; }
    for (const id of [...templateSet]) if (!templates.has(id)) { templateSet.delete(id); changed = true; }
    if (!changed) return;
    decorate(document);
    saveMembers();
    syncPlayer();
  }

  async function post(body) {
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
      body: JSON.stringify(body),
    });
    return { ok: response.ok, data: await response.json().catch(() => ({})) };
  }

  async function saveMembers() {
    dirty = true;
    if (flight) return;
    while (dirty) {
      dirty = false;
      const body = {
        values: {
          rotation_pins: [...pinSet].map((id) => Number(id)),
          rotation_templates: [...templateSet],
        },
      };
      flight = post(body);
      let result = null;
      try { result = await flight; } catch (e) { result = { ok: false, data: {} }; }
      flight = null;
      if (!result.ok && !dirty) say(result.data.message || "Could not save the rotation.", "bad");
    }
  }

  function onToggle(event) {
    const box = event.target.closest && event.target.closest("[data-rotation-kind]");
    if (!box) return;
    const id = box.dataset.rotationId;
    const set = chosen(box.dataset.rotationKind);
    if (box.checked) set.add(id);
    else set.delete(id);
    for (const other of document.querySelectorAll("[data-rotation-kind]")) {
      if (other !== box && other.dataset.rotationKind === box.dataset.rotationKind && other.dataset.rotationId === id) other.checked = box.checked;
    }
    saveMembers();
    syncPlayer();
  }

  async function saveSeconds() {
    if (!secondsInput) return;
    const value = Number(secondsInput.value);
    if (!Number.isInteger(value) || value < 1 || value > 3600) {
      secondsInput.value = secondsInput.dataset.last || String(stored.seconds || 20);
      return;
    }
    secondsInput.dataset.last = String(value);
    stored.seconds = value;
    let result = null;
    try { result = await post({ values: { rotation_seconds: value } }); } catch (e) { result = { ok: false, data: {} }; }
    if (!result.ok) say(result.data.message || "Could not save the rotation interval.", "bad");
  }

  function schedule() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(() => { if (phase === "playing") advance(); }, seconds() * 1000);
  }

  async function advance() {
    const mine = ++token;
    const items = playlist();
    if (!items.length) { interrupt(); return; }
    if (index >= items.length) index = 0;
    let tried = 0;
    while (tried < items.length) {
      if (mine !== token || phase !== "playing") return;
      const item = items[index];
      tried += 1;
      const open = item.kind === "template" ? window.MoabShell.openTemplate : window.MoabShell.openPin;
      let result = false;
      try { result = await open(item.id, item.title, "rotation"); } catch (e) { result = false; }
      // Pause cancels the open. Keep this item's place so Play resumes in shelf order.
      // A shown board, or a load that failed, is what moves the cursor on.
      if (mine !== token || phase !== "playing" || result === null) return;
      const stage = result === true ? window.MoabShell.ensureKioskStage() : null;
      index = (index + 1) % items.length;
      if (!stage) continue;
      document.body.classList.add("board-rotation");
      stage.classList.add("board-stage-present");
      document.body.classList.toggle("board-kiosk", stage.hasAttribute("data-kiosk"));
      syncPlayer();
      schedule();
      return;
    }
    interrupt();
    say("Could not load a board in the rotation.", "bad");
  }

  function play() {
    const items = playlist();
    if (!items.length) return;
    if (phase === "paused") {
      phase = "playing";
      label("Pause");
      schedule();
      return;
    }
    const current = displayedView();
    const currentIndex = current
      ? items.findIndex((item) => item.kind === current.kind && String(item.id) === String(current.id))
      : -1;
    const existingStage = currentIndex >= 0 ? window.MoabShell?.ensureKioskStage?.() : null;
    if (existingStage && existingStage.querySelector(".moab-board, .board-embed")) {
      phase = "playing";
      index = (currentIndex + 1) % items.length;
      label("Pause");
      document.body.classList.add("board-rotation");
      existingStage.classList.add("board-stage-present");
      document.body.classList.toggle("board-kiosk", existingStage.hasAttribute("data-kiosk"));
      syncPlayer();
      schedule();
      return;
    }
    phase = "playing";
    index = currentIndex >= 0 ? currentIndex : 0;
    label("Pause");
    advance();
  }

  function pause() {
    if (phase !== "playing") return;
    phase = "paused";
    token += 1;
    if (timer) clearTimeout(timer);
    timer = 0;
    label("Play");
  }

  // The open in flight records this generation. It may mount the next board only while that
  // generation is still playing, so pause during the request keeps the board on screen.
  function generation() {
    return token;
  }

  function playing(seen) {
    return phase === "playing" && seen === token;
  }

  const pinned = document.getElementById("pinned-views");
  const templates = document.getElementById("template-views");
  decorate(pinned);
  decorate(templates);
  watch(pinned);
  watch(templates);
  pinned?.addEventListener("change", onToggle);
  templates?.addEventListener("change", onToggle);
  secondsInput?.addEventListener("change", saveSeconds);
  button.addEventListener("click", () => { if (phase === "playing") pause(); else play(); });
  signal.addEventListener("abort", () => {
    phase = "paused";
    token += 1;
    if (timer) clearTimeout(timer);
    timer = 0;
    for (const observer of observers) observer.disconnect();
  });
  window.addEventListener("resize", syncChrome, {signal});
  if (window.MoabPins && window.MoabPins.subscribe) window.MoabPins.subscribe(() => { decorate(pinned); prune(); });
  label("Play");
  syncPlayer();
  window.MoabRotation = { interrupt, generation, playing, sync: syncPlayer, currentViewInPlaylist };
})();
