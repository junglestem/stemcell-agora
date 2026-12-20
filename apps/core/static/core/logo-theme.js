// Logo upload on the tenant company record. Same drop zone as the Analytics document upload.
// A successful read previews the accent family on the shell. Save writes the tenant's one theme; nothing is written before that.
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
  let pending = 0;
  let chosen = null;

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

  async function take(file) {
    if (!file || pending) return;
    pending = 1;
    line("Reading " + file.name + "…", "ok");
    const form = new FormData();
    form.append("file", file);
    let result = null;
    try { result = await post(panel.dataset.upload, form); } catch (error) { /* offline */ }
    pending = 0;
    if (!result) { line("The upload could not be sent.", "error"); return; }
    if (!result.ok) { line(result.data.error || "The upload failed.", "error"); return; }
    chosen = file;
    show(result.data);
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

  let deriveTimer = 0;
  primary.addEventListener("input", () => {
    clearTimeout(deriveTimer);
    deriveTimer = setTimeout(async () => {
      let result = null;
      try { result = await post(panel.dataset.derive, { primary: primary.value }); } catch (error) { /* offline */ }
      if (!result) { line("The preview could not be sent.", "error"); return; }
      if (!result.ok) { line(result.data.error || "That color cannot be a theme.", "error"); return; }
      show(result.data);
    }, 200);
  });

  save.addEventListener("click", async () => {
    let result = null;
    try {
      if (chosen) {
        const form = new FormData();
        form.append("primary", primary.value);
        form.append("file", chosen, chosen.name || "logo.png");
        result = await post(panel.dataset.save, form);
      } else {
        result = await post(panel.dataset.save, { primary: primary.value });
      }
    } catch (error) { /* offline */ }
    if (!result) { line("The save could not be sent.", "error"); return; }
    if (!result.ok) { line(result.data.error || "Nothing was saved.", "error"); return; }
    show(result.data);
    remove.hidden = false;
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
    chosen = null;
    line(result.data.message, "ok");
  });
})();
