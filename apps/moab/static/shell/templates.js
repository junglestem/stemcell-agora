// Dashboard templates (#259). The library is the pinned-view shelf's neighbor in Scope.
// Owners save, version, delete, export, and import. Everyone else only loads a template their grant allows.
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

  function binding() {
    const pressed = editor?.querySelector('.moab-btn[aria-pressed="true"]');
    return pressed ? pressed.dataset.binding : "exact";
  }

  function setBinding(value) {
    editor?.querySelectorAll(".moab-btn").forEach((button) => {
      button.setAttribute("aria-pressed", String(button.dataset.binding === value));
    });
  }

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
    node.append(document.createElement("span"), label);
    node.firstElementChild.className = "view-marks";
    if (author && item.removable !== false) {
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "view-x";
      remove.title = "Remove";
      remove.setAttribute("aria-label", "Delete template: " + item.title);
      remove.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 6l12 12M18 6 6 18"/></svg>';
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

  function fillVersions(item) {
    const field = document.getElementById("template-version-field");
    const select = document.getElementById("template-version");
    const remove = document.getElementById("template-delete-version");
    const link = document.getElementById("template-export");
    if (!field || !select) return;
    select.replaceChildren();
    const versions = item && item.versions || [];
    field.hidden = !item;
    if (!item) {
      if (remove) remove.hidden = true;
      if (link) link.hidden = true;
      return;
    }
    for (const version of versions) {
      const option = document.createElement("option");
      option.value = String(version.version);
      option.textContent = String(version.version) + (version.version === item.version ? " (current)" : "");
      if (version.version === item.version) option.selected = true;
      select.append(option);
    }
    const selected = Number(select.value);
    if (remove) remove.hidden = !(selected > 1);
    if (link) {
      link.hidden = false;
      link.href = `${form.dataset.templates}/${item.id}/export`;
    }
  }

  function openEditor(item) {
    const card = document.getElementById("scope-card");
    const section = document.getElementById("scope-templates");
    if (card && !card.open && card.showModal) card.showModal();
    if (section) section.open = true;
    const title = document.getElementById("template-title");
    const save = document.getElementById("template-save");
    if (item) {
      if (title) title.value = item.title;
      setBinding(item.binding || "exact");
      const audience = document.getElementById("template-audience");
      const published = item.audience && item.audience[0];
      const option = audience && published && Array.from(audience.options).find((choice) => choice.value === published);
      if (option) option.selected = true;
      fillVersions(item);
      if (save) save.textContent = "Save New Version";
      capture = { template: item.id };
    } else if (save) {
      save.textContent = "Save as template";
      fillVersions(null);
    }
  }

  async function save(event) {
    event.preventDefault();
    const title = document.getElementById("template-title")?.value || "";
    const audience = document.getElementById("template-audience")?.value || "";
    const version = document.getElementById("template-version")?.value;
    const body = { title, binding: binding(), audience, ...(capture || {}) };
    if (capture && capture.template && version) body.version = Number(version);
    let result = null;
    try { result = await send(form.dataset.templates, body); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not save that template.", "bad"); return; }
    draw(result.data.templates || []);
    say(result.data.template.version > 1 ? `Saved version ${result.data.template.version}.` : "Saved as a template.", "ok");
    const saved = (result.data.templates || []).find((item) => item.id === result.data.template.id);
    if (saved) openEditor(saved);
  }

  async function remove(id) {
    if (!window.confirm("Delete this template?")) return;
    let result = null;
    try { result = await send(`${form.dataset.templates}/${id}/delete`, {}); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not delete that template.", "bad"); return; }
    draw(result.data.templates || []);
    if (capture && capture.template === id) { capture = null; fillVersions(null); }
    say("Template deleted.", "ok");
  }

  async function removeVersion() {
    if (!capture || !capture.template) return;
    const version = document.getElementById("template-version")?.value;
    if (!version || Number(version) < 2) return;
    if (!window.confirm(`Delete template version ${version}?`)) return;
    let result = null;
    try { result = await send(`${form.dataset.templates}/${capture.template}/${version}/delete`, {}); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not delete that version.", "bad"); return; }
    draw(result.data.templates || []);
    const saved = (result.data.templates || []).find((item) => item.id === capture.template);
    if (saved) openEditor(saved);
    say(`Deleted version ${version}.`, "ok");
  }

  async function upload(file) {
    if (!file || !form.dataset.templateImport) return;
    const data = new FormData();
    data.append("file", file);
    const audience = document.getElementById("template-audience")?.value || "";
    if (audience) data.append("audience", audience);
    let result = null;
    try {
      const response = await fetch(form.dataset.templateImport, { method: "POST", headers: { "X-CSRFToken": csrf }, body: data });
      result = { ok: response.ok, data: await response.json().catch(() => ({})) };
    } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not import that template.", "bad"); return; }
    draw(result.data.templates || []);
    say("Imported the template.", "ok");
  }

  views.addEventListener("click", (event) => {
    const control = event.target.closest(".view-x");
    const view = event.target.closest(".view");
    if (!view) return;
    if (control) {
      event.stopPropagation();
      remove(view.dataset.key);
      return;
    }
    const item = shelf.find((row) => row.id === view.dataset.key);
    if (author && item) openEditor(item);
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
  editor?.querySelectorAll(".moab-btn").forEach((button) => {
    button.addEventListener("click", () => setBinding(button.dataset.binding));
  });
  document.getElementById("template-delete-version")?.addEventListener("click", removeVersion);
  document.getElementById("template-version")?.addEventListener("change", () => {
    const remove = document.getElementById("template-delete-version");
    const version = Number(document.getElementById("template-version").value);
    if (remove) remove.hidden = !(version > 1);
    const link = document.getElementById("template-export");
    if (link && capture && capture.template) link.href = `${form.dataset.templates}/${capture.template}/export?version=${version}`;
  });
  document.getElementById("template-import-button")?.addEventListener("click", () => document.getElementById("template-file")?.click());
  document.getElementById("template-file")?.addEventListener("change", (event) => {
    const file = event.target.files && event.target.files[0];
    event.target.value = "";
    if (file) upload(file);
  });

  function offer(payload, article, extra) {
    if (!author) return;
    const answer = payload && (payload.feedback_token || (payload.pin && payload.pin.target));
    const pin = extra && extra.pin;
    const applied = extra && extra.template;
    if (!answer && !pin && !applied) return;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "shell-ghost";
    button.textContent = applied ? "Save new version" : "Save as template";
    button.addEventListener("click", () => {
      capture = applied ? { template: applied } : pin ? { pin } : { answer, interaction: shell().interaction ? shell().interaction() : null };
      const item = applied ? shelf.find((row) => row.id === applied) : null;
      openEditor(item || null);
      if (!item) {
        const title = document.getElementById("template-title");
        const asked = article && article.querySelector("h2");
        if (title && !title.value && asked) title.value = asked.textContent.trim().slice(0, 120);
      }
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
