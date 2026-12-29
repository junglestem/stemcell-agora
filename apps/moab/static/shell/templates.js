// Dashboard templates (#259). The library is the pinned-view shelf's neighbor in Scope.
// Owners save, version, and delete. Other viewers load templates their grants allow.
(function () {
  const meta = document.querySelector('meta[name="csrf-token"]');
  const form = document.getElementById("ask");
  const views = document.getElementById("template-views");
  if (!meta || !form || !views || !form.dataset.templates) return;
  const csrf = meta.content;
  const author = form.dataset.author === "true";
  const editor = document.getElementById("template-editor");
  const shell = () => window.MoabShell || {};
  const say = (text, tone) => { if (shell().say) shell().say(text, tone); else {
    const status = document.getElementById("template-status");
    if (status) status.textContent = text;
  } };

  let shelf = [];
  try { shelf = JSON.parse(document.getElementById("dashboard-templates")?.textContent || "[]"); } catch (e) { shelf = []; }
  let capture = null;  // the board the next save writes: {answer, interaction} or {pin} or {template}

  function card(item) {
    const node = document.createElement("span");
    node.className = "view";
    node.dataset.key = item.id;
    node.dataset.state = item.state || "ready";
    const label = document.createElement("span");
    label.className = "view-label";
    label.setAttribute("role", "button");
    label.tabIndex = 0;
    label.title = "Load this template";
    label.textContent = item.title;
    const choice = document.createElement("label");
    choice.className = "shell-checkbox";
    const box = document.createElement("input");
    box.type = "checkbox";
    box.dataset.rotationKind = "template";
    box.dataset.rotationId = item.id;
    box.setAttribute("aria-label", "Include " + item.title + " in the rotation");
    choice.append(box);
    const marks = document.createElement("span");
    marks.className = "view-marks";
    node.append(choice, marks, label);
    if (author && item.removable !== false) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "view-x";
      remove.title = "Delete template";
      remove.setAttribute("aria-label", "Delete template: " + item.title);
      remove.append(document.getElementById("dashboard-template-delete-icon").content.cloneNode(true));
      node.append(remove);
    }
    return node;
  }

  let revision = 0;
  let writes = 0;

  function draw(items) {
    // An import draws without send(). Bump first so an in-flight scope poll cannot put the old shelf back.
    revision += 1;
    shelf = items || [];
    const empty = document.getElementById("templates-empty");
    views.querySelectorAll(".view").forEach((view) => view.remove());
    for (const item of shelf) views.insertBefore(card(item), empty);
    if (empty) empty.hidden = shelf.length > 0;
  }

  async function send(url, body, method) {
    revision += 1;
    writes += 1;
    try {
      const response = await fetch(url, {
        method: method || "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
      return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
    } finally {
      writes -= 1;
    }
  }

  const status = document.getElementById("template-status");
  const saveButton = document.getElementById("template-save");

  function openEditor(board, title, item) {
    if (saveButton.disabled) return;
    capture = board;
    editor.hidden = false;
    editor.elements.title.value = title.trim().slice(0, 120);
    editor.elements.binding.value = item?.binding || "exact";
    editor.querySelectorAll("[data-audience]").forEach((choice) => {
      choice.setAttribute("aria-pressed", String(item?.audience?.includes(choice.dataset.audience) || false));
    });
    saveButton.textContent = board.template ? "Save New Version" : "Save";
    status.textContent = "";
    const card = document.getElementById("scope-card");
    document.getElementById("scope-templates").open = true;
    if (!card.open) card.showModal();
    editor.elements.title.focus();
  }

  async function save(event) {
    event.preventDefault();
    if (!capture || saveButton.disabled) return;
    const fields = new FormData(editor);
    const body = {
      ...capture,
      title: fields.get("title"),
      binding: fields.get("binding"),
      audience: Array.from(editor.querySelectorAll('[data-audience][aria-pressed="true"]'), (row) => row.dataset.audience),
    };
    saveButton.disabled = true;
    status.textContent = "";
    let result = null;
    try { result = await send(form.dataset.templates, body); } catch (e) { /* offline */ }
    saveButton.disabled = false;
    if (!result?.ok) {
      status.textContent = result?.data.error || "Could not save that template.";
      return;
    }
    draw(result.data.templates);
    capture = null;
    editor.hidden = true;
    const saved = result.data.template;
    status.textContent = saved.version > 1 ? `Saved version ${saved.version}.` : "Saved as a template.";
    if (editor.closest("dialog").open) {
      views.querySelector(`[data-key="${CSS.escape(saved.id)}"] .view-label`)?.focus();
    }
  }

  async function remove(id) {
    if (!window.confirm("Delete this template?")) return;
    let result = null;
    try { result = await send(`${form.dataset.templates}/${id}/delete`, {}); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not delete that template.", "bad"); return; }
    draw(result.data.templates || []);
    if (capture?.template === id) { capture = null; editor.hidden = true; }
    say("Template deleted.", "ok");
  }

  views.addEventListener("click", (event) => {
    if (event.target.closest(".shell-checkbox")) return;
    const control = event.target.closest(".view-x");
    const view = event.target.closest(".view");
    if (!view) return;
    if (control) {
      event.stopPropagation();
      remove(view.dataset.key);
      return;
    }
    if (shell().openTemplate) {
      const dialog = views.closest("dialog");
      if (dialog && dialog.open) dialog.close();
      shell().openTemplate(view.dataset.key, view.querySelector(".view-label")?.textContent || "");
    }
  });
  views.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" && event.key !== " ") return;
    const label = event.target.closest && event.target.closest(".view-label");
    if (!label || !views.contains(label)) return;
    event.preventDefault();
    label.click();
  });

  editor?.addEventListener("submit", save);
  editor?.addEventListener("click", (event) => {
    const choice = event.target.closest("[data-audience]");
    if (choice) choice.setAttribute("aria-pressed", String(choice.getAttribute("aria-pressed") !== "true"));
  });
  editor?.closest("dialog")?.addEventListener("close", () => {
    capture = null;
    editor.hidden = true;
  });
  function offer(payload, article, extra) {
    if (!editor) return;
    const answer = payload && (payload.feedback_token || (payload.pin && payload.pin.target));
    const pin = extra && extra.pin;
    const applied = extra && extra.template;
    if (!answer && !pin && !applied) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "shell-ghost";
    button.textContent = applied ? "Save new version" : "Save as template";
    const board = applied ? { template: applied } : pin ? { pin } : { answer, interaction: shell().interaction?.() ?? null };
    button.addEventListener("click", () => {
      const item = applied ? shelf.find((row) => row.id === applied) : null;
      const title = item?.title || article.querySelector("h2")?.textContent || extra?.title || payload?.title || "Untitled board";
      openEditor(board, title, item);
    });
    const actions = article.querySelector ? article.querySelector(".response-actions") : null;
    (actions || article).appendChild(button);
  }

  window.MoabTemplates = {
    offer, draw,
    revision: () => writes ? null : revision,
    refresh(items) {
      if (JSON.stringify(items) !== JSON.stringify(shelf)) draw(items);
    },
  };
})();
