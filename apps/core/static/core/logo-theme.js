// Logo upload on the tenant company record. Same drop zone as the Analytics document upload.
// A successful read previews the accent family on the shell. Save writes that preview only.
// Choosing another file drops the pending upload until that file's preview succeeds.
(function () {
  const panel = document.getElementById("logo-panel");
  if (!panel) return;
  const csrf = panel.querySelector("[name=csrfmiddlewaretoken]").value;
  const drop = document.getElementById("logo-drop");
  const choose = document.getElementById("logo-choose");
  const input = document.getElementById("logo-input");
  const results = document.getElementById("logo-results");
  const preview = document.getElementById("logo-preview");
  const primary = document.getElementById("logo-primary");
  const save = document.getElementById("logo-save");
  const remove = document.getElementById("logo-remove");
  let ready = null;
  let ticket = 0;
  let deriveTimer = 0;

  function line(text, tone) {
    results.replaceChildren();
    const item = document.createElement("li");
    item.className = "upload-" + tone;
    item.textContent = text;
    results.appendChild(item);
  }

  async function post(url, body) {
    const init = { method: "POST", headers: { "X-CSRFToken": csrf } };
    if (body instanceof FormData) init.body = body;
    else {
      init.headers["Content-Type"] = "application/json";
      init.body = JSON.stringify(body || {});
    }
    const response = await fetch(url, init);
    return { ok: response.ok, data: await response.json().catch(() => ({})) };
  }

  function apply(css) {
    let style = document.getElementById("logo-theme-preview");
    if (!style) {
      style = document.createElement("style");
      style.id = "logo-theme-preview";
      document.head.appendChild(style);
    }
    style.textContent = css;
    document.documentElement.dataset.palette = "logo";
  }

  function show(data) {
    apply(data.css);
    primary.value = data.primary_hex;
    preview.hidden = false;
    line(data.message, "ok");
  }

  function bindSave() {
    const same = ready && primary.value.toLowerCase() === ready.primary.toLowerCase();
    save.disabled = !same;
  }

  function begin() {
    clearTimeout(deriveTimer);
    return ++ticket;
  }

  function current(id) {
    return id === ticket;
  }

  function accept(data, file) {
    ready = { primary: data.primary_hex, file: file || null };
    show(data);
    bindSave();
  }

  async function take(file) {
    if (!file) return;
    const id = begin();
    ready = null;
    bindSave();
    line("Reading " + file.name + "…", "ok");
    const form = new FormData();
    form.append("file", file);
    let result = null;
    try { result = await post(panel.dataset.upload, form); } catch (error) { /* offline */ }
    if (!current(id)) return;
    if (!result) { line("The upload could not be sent.", "error"); bindSave(); return; }
    if (!result.ok) { line(result.data.error || "The upload failed.", "error"); bindSave(); return; }
    accept(result.data, file);
  }

  choose.addEventListener("click", event => { event.stopPropagation(); input.click(); });
  drop.addEventListener("keydown", event => {
    if (event.target === drop && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      input.click();
    }
  });
  input.addEventListener("change", () => { if (input.files && input.files[0]) take(input.files[0]); input.value = ""; });
  for (const type of ["dragenter", "dragover"]) {
    drop.addEventListener(type, event => { event.preventDefault(); drop.classList.add("over"); });
  }
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", event => {
    event.preventDefault();
    drop.classList.remove("over");
    if (event.dataTransfer && event.dataTransfer.files[0]) take(event.dataTransfer.files[0]);
  });

  primary.addEventListener("input", () => {
    const id = begin();
    const requested = primary.value;
    bindSave();
    deriveTimer = setTimeout(async () => {
      if (!current(id)) return;
      const file = ready && ready.file;
      let result = null;
      try { result = await post(panel.dataset.derive, { primary: requested }); } catch (error) { /* offline */ }
      if (!current(id)) return;
      if (!result) { line("The preview could not be sent.", "error"); bindSave(); return; }
      if (!result.ok) { line(result.data.error || "That color cannot be a theme.", "error"); bindSave(); return; }
      accept(result.data, file);
    }, 200);
  });

  save.addEventListener("click", async () => {
    if (!ready) return;
    const shot = ready;
    const id = ticket;
    let result = null;
    try {
      if (shot.file) {
        const form = new FormData();
        form.append("primary", shot.primary);
        form.append("file", shot.file, shot.file.name || "logo.png");
        result = await post(panel.dataset.save, form);
      } else {
        result = await post(panel.dataset.save, { primary: shot.primary });
      }
    } catch (error) { /* offline */ }
    if (!current(id) || ready !== shot) {
      if (result && result.ok) remove.hidden = false;
      return;
    }
    if (!result) { line("The save could not be sent.", "error"); return; }
    if (!result.ok) { line(result.data.error || "Nothing was saved.", "error"); return; }
    remove.hidden = false;
    ready = { primary: result.data.primary_hex, file: shot.file };
    if (primary.value.toLowerCase() === ready.primary.toLowerCase()) show(result.data);
    else line(result.data.message, "ok");
    bindSave();
  });

  remove.addEventListener("click", async () => {
    let result = null;
    try { result = await post(panel.dataset.remove, {}); } catch (error) { /* offline */ }
    if (!result) { line("The removal could not be sent.", "error"); return; }
    if (!result.ok) { line(result.data.error || "Nothing was removed.", "error"); return; }
    document.getElementById("logo-theme")?.remove();
    document.getElementById("logo-theme-preview")?.remove();
    delete document.documentElement.dataset.logoTheme;
    const theme = window.AgoraTheme;
    if (theme) document.documentElement.dataset.palette = theme.palette() === "logo" ? "standard" : theme.palette();
    preview.hidden = true;
    remove.hidden = true;
    ready = null;
    bindSave();
    line(result.data.message, "ok");
  });

  if (!preview.hidden && primary.value) ready = { primary: primary.value, file: null };
  bindSave();
})();
