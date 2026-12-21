// Logo upload on the tenant company record. Same drop zone as the Analytics document upload.
// A successful read previews the accent family on the shell. Save writes that preview only.
// Choosing another file hides the picker until that file previews, or the owner returns to the saved logo.
(function () {
  const panel = document.getElementById("logo-panel");
  if (!panel) return;
  const csrf = panel.querySelector("[name=csrfmiddlewaretoken]").value;
  const drop = document.getElementById("logo-drop");
  const choose = document.getElementById("logo-choose");
  const input = document.getElementById("logo-input");
  const results = document.getElementById("logo-results");
  const preview = document.getElementById("logo-preview");
  const plate = document.getElementById("company-logo-plate");
  const image = document.getElementById("company-logo-image");
  const plateChoice = document.getElementById("logo-plate-choice");
  const contrastNotice = document.getElementById("logo-contrast-notice");
  const primary = document.getElementById("logo-primary");
  const save = document.getElementById("logo-save");
  const remove = document.getElementById("logo-remove");
  const restoreRow = document.getElementById("logo-restore-row");
  const restore = document.getElementById("logo-restore");
  let ready = null;
  let ticket = 0;
  let deriveTimer = 0;
  let open = false;
  let savedPrimary = "";
  let savedCss = "";
  let savedLogo = image.getAttribute("src") || "";
  let savedPlate = plateChoice.value;
  let savedContrast = JSON.parse(document.getElementById("logo-saved-contrast").textContent);
  let objectUrl = "";

  function showMark(src) {
    if (objectUrl) URL.revokeObjectURL(objectUrl);
    objectUrl = src instanceof File ? URL.createObjectURL(src) : "";
    if (src) image.src = objectUrl || src;
    else image.removeAttribute("src");
    plate.hidden = !src;
  }

  function showPlate() {
    plate.dataset.plate = plateChoice.value;
    const analysis = ready?.contrast;
    contrastNotice.hidden = !analysis?.failures[analysis.recommended];
    if (!contrastNotice.hidden) {
      const alternate = analysis.failures[analysis.alternate]
        ? "The alternate also has low contrast. Preview either plate before saving."
        : "Try the " + analysis.alternate + " plate.";
      contrastNotice.textContent = "The generated " + analysis.recommended
        + " plate has low logo contrast in light and dark modes. " + alternate;
    }
  }

  plateChoice.addEventListener("change", () => showPlate());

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
    // The logo palette is jungleSTEM's accent family, shown over the stock surfaces while the owner previews.
    const root = document.documentElement;
    root.dataset.palette = "junglestem";
    root.dataset.logoPalette = "1";
  }

  function bindSave() {
    const same = open && ready && primary.value.toLowerCase() === ready.primary.toLowerCase();
    save.disabled = !same;
  }

  function setPicker(available) {
    open = available;
    primary.disabled = !available;
    preview.hidden = !available;
    restoreRow.hidden = available || !savedPrimary;
    bindSave();
  }

  function show(data) {
    apply(data.css);
    primary.value = data.primary_hex;
    setPicker(true);
    line(data.message, "ok");
  }

  function begin() {
    clearTimeout(deriveTimer);
    return ++ticket;
  }

  function current(id) {
    return id === ticket;
  }

  function accept(data, file) {
    ready = { primary: data.primary_hex, file, contrast: data.contrast ?? ready?.contrast };
    if (data.plate) plateChoice.value = data.plate;
    showPlate();
    show(data);
  }

  function rememberSaved(primaryHex, css) {
    savedPrimary = primaryHex;
    if (css) savedCss = css;
  }

  function sidebarLogoSrc(value) {
    // Same refusal as the shell: a script, data, or protocol-relative URL is no logo.
    if (typeof value !== "string") return "";
    const logo = value.trim();
    if (!logo || logo.startsWith("//")) return "";
    const scheme = logo.includes(":") ? logo.slice(0, logo.indexOf(":")).toLowerCase() : "";
    if (scheme && scheme !== "http" && scheme !== "https") return "";
    return logo;
  }

  function showSidebarLogo(src) {
    // The shell omits .shell-tenant-logo until a file is stored. The first save inserts that same mark.
    const collapse = document.getElementById("shell-collapse");
    if (!src || !collapse) return;
    let mark = document.querySelector(".shell-sidebar .shell-tenant-logo");
    let logoImage = mark && mark.querySelector("img");
    if (!logoImage) {
      mark = document.createElement("div");
      mark.className = "shell-tenant-logo logo-plate";
      logoImage = document.createElement("img");
      const name = document.querySelector(".shell-account strong");
      const label = name && name.textContent.trim();
      logoImage.alt = label ? label + " logo" : "logo";
      mark.appendChild(logoImage);
      collapse.after(mark);
    }
    logoImage.src = src;
  }

  function rememberSave(data) {
    remove.hidden = false;
    rememberSaved(data.primary_hex, data.css);
    offerLogo(data.label);
    savedLogo = sidebarLogoSrc(data.logo);
    savedPlate = data.plate;
    savedContrast = data.contrast;
    let style = document.getElementById("logo-plate-tokens");
    if (!style) {
      style = document.createElement("style");
      style.id = "logo-plate-tokens";
      document.head.appendChild(style);
    }
    style.textContent = data.plate_css;
    showSidebarLogo(savedLogo);
  }

  function clearSidebarLogo() {
    document.querySelector(".shell-sidebar .shell-tenant-logo")?.remove();
  }

  function offerLogo(label) {
    // The company record paints #tenant-theme on GET. The logo palette exists only after a save.
    const select = document.getElementById("tenant-theme");
    if (!select || !label) return;
    let option = select.querySelector('option[value="logo"]');
    if (!option) {
      option = document.createElement("option");
      option.value = "logo";
      const stock = select.querySelector('option[value="junglestem"]');
      if (stock) stock.insertAdjacentElement("afterend", option);
      else select.prepend(option);
    }
    option.textContent = label;
  }

  async function take(file) {
    if (!file) return;
    const id = begin();
    ready = null;
    setPicker(false);
    line("Reading " + file.name + "…", "ok");
    const form = new FormData();
    form.append("file", file);
    let result = null;
    try { result = await post(panel.dataset.upload, form); } catch (error) { /* offline */ }
    if (!current(id)) return;
    if (!result) { line("The upload could not be sent.", "error"); setPicker(false); return; }
    if (!result.ok) { line(result.data.error || "The upload failed.", "error"); setPicker(false); return; }
    showMark(file);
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
    if (!open || !ready) return;
    const id = begin();
    const requested = primary.value;
    const file = ready.file;
    bindSave();
    deriveTimer = setTimeout(async () => {
      if (!current(id)) return;
      let result = null;
      try { result = await post(panel.dataset.derive, { primary: requested }); } catch (error) { /* offline */ }
      if (!current(id)) return;
      if (!result) { line("The preview could not be sent.", "error"); bindSave(); return; }
      if (!result.ok) { line(result.data.error || "That color cannot be a theme.", "error"); bindSave(); return; }
      accept(result.data, file);
    }, 200);
  });

  save.addEventListener("click", async () => {
    if (!open || !ready) return;
    const shot = ready;
    const id = ticket;
    let result = null;
    try {
      if (shot.file) {
        const form = new FormData();
        form.append("primary", shot.primary);
        form.append("plate", plateChoice.value);
        form.append("file", shot.file, shot.file.name || "logo.png");
        result = await post(panel.dataset.save, form);
      } else {
        result = await post(panel.dataset.save, { primary: shot.primary, plate: plateChoice.value });
      }
    } catch (error) { /* offline */ }
    if (!current(id) || ready !== shot) {
      if (result && result.ok) {
        rememberSave(result.data);
        if (!open) restoreRow.hidden = false;
      }
      return;
    }
    if (!result) { line("The save could not be sent.", "error"); return; }
    if (!result.ok) { line(result.data.error || "Nothing was saved.", "error"); return; }
    rememberSave(result.data);
    showMark(savedLogo);
    ready = { primary: result.data.primary_hex, file: null, contrast: savedContrast };
    showPlate();
    if (primary.value.toLowerCase() === ready.primary.toLowerCase()) show(result.data);
    else line(result.data.message, "ok");
    bindSave();
  });

  restore.addEventListener("click", () => {
    if (!savedPrimary) return;
    begin();
    ready = { primary: savedPrimary, file: null, contrast: savedContrast };
    plateChoice.value = savedPlate;
    showMark(savedLogo);
    showPlate();
    primary.value = savedPrimary;
    if (savedCss) apply(savedCss);
    setPicker(true);
    line("The saved logo is showing.", "ok");
  });

  remove.addEventListener("click", async () => {
    let result = null;
    try { result = await post(panel.dataset.remove, {}); } catch (error) { /* offline */ }
    if (!result) { line("The removal could not be sent.", "error"); return; }
    if (!result.ok) { line(result.data.error || "Nothing was removed.", "error"); return; }
    if (result.data.removed) clearSidebarLogo();
    document.getElementById("logo-plate-tokens")?.remove();
    document.getElementById("logo-theme")?.remove();
    document.getElementById("logo-theme-preview")?.remove();
    const root = document.documentElement;
    delete root.dataset.logoTheme;
    delete root.dataset.logoPalette;
    const select = document.getElementById("tenant-theme");
    select?.querySelector('option[value="logo"]')?.remove();
    const choice = select && select.value && select.value !== "logo" ? select.value : "junglestem";
    if (select) select.value = choice;
    root.dataset.palette = choice;
    remove.hidden = true;
    savedPrimary = "";
    savedCss = "";
    savedLogo = "";
    savedContrast = null;
    showMark("");
    ready = null;
    setPicker(false);
    line(result.data.message, "ok");
  });

  if (!preview.hidden && primary.value) {
    ready = { primary: primary.value, file: null, contrast: savedContrast };
    showPlate();
    rememberSaved(primary.value, document.getElementById("logo-theme")?.textContent || "");
    setPicker(true);
  } else setPicker(false);

  const themeSelect = document.getElementById("tenant-theme");
  themeSelect?.form?.addEventListener("change", event => {
    if (event.target === themeSelect) themeSelect.form.requestSubmit();
  });
})();
