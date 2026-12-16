// Documents (#321): the + beside the question box, the upload interface it opens, and what happens to a document after (delete). Served to a signed-in viewer in their own view, and to the public demo board (#406, uploads under the shared Demo identity); not served otherwise.
//   - the + opens a dialog (the help viewer's pattern: Esc, the X or a click outside closes it, focus goes back to the +): choose files or drop them. Files go up one at a time, each answered with a clear
//     message (accepted, or why not: wrong type, over 10 MB, over the 100 MB in all, unreadable). The checks that matter are the server's; the type, size and remaining storage are also checked here only so an obvious miss
//     is said at once, without sending megabytes.
//   - the drawer's tiles are the SERVER's markup (shell/_documents_grid.html): every reply carries the rendered grid (and the room left, which redraws the drawer's storage bar at its foot, #513) and selector.js swaps it in (keeping which tiles are on), so this script never builds a tile.
//   - window.MoabDocuments.remove(id, name) deletes a document (its stored file and its staged data, for good, and its saved views).
(function () {
  const dialog = document.getElementById("upload-dialog"), meta = document.querySelector('meta[name="csrf-token"]');
  if (!dialog || !meta) return;
  const csrf = meta.content;
  const panel = dialog.querySelector(".upload-panel"), add = document.getElementById("add-document"), closeButton = document.getElementById("upload-close");
  const drop = document.getElementById("upload-drop"), choose = document.getElementById("upload-choose"), input = document.getElementById("upload-input");
  const results = document.getElementById("upload-results"), gauge = document.getElementById("upload-gauge"), fill = document.getElementById("upload-bar-fill"), free = document.getElementById("upload-free");
  const FILE_LIMIT = Number(panel.dataset.fileLimit), QUOTA_FULL = panel.dataset.quotaFull;
  const ACCEPT = (panel.dataset.accept || "").split(",").filter(Boolean);
  let REFUSED = {};  // the types refused by name, with why (Access, the older PowerPoint): the server's own sentences
  try { REFUSED = JSON.parse(panel.dataset.refused || "{}") || {}; } catch (e) { REFUSED = {}; }
  const say = (text, tone) => { if (window.MoabShell && window.MoabShell.say) window.MoabShell.say(text, tone); };
  const megabytes = (n) => (n >= 1048576 ? (n / 1048576).toFixed(1) + " MB" : Math.max(1, Math.round(n / 1024)) + " KB");
  let busy = false, quotaPrompt;

  async function post(url, body) {
    const init = { method: "POST", headers: { "X-CSRFToken": csrf } };
    if (body instanceof FormData) init.body = body;
    else { init.headers["Content-Type"] = "application/json"; init.body = JSON.stringify(body || {}); }
    const response = await fetch(url, init);
    return { ok: response.ok, status: response.status, data: await response.json().catch(() => ({})) };
  }

  // What every reply carries: the file grid as the server drew it, and the room used. Drawn through the selector's own swap, so a tile that was on stays on.
  function adopt(data) {
    if (typeof data.grid_html === "string" && window.MoabSelection && window.MoabSelection.replaceGroup) window.MoabSelection.replaceGroup("documents", data.grid_html);
    if (data.usage) {  // the storage bar (#384): the server says how much is free (bytes and words), the used share that fills the bar, and whether free is under 10% (the fill turns red)
      const text = `${data.usage.free_text} free of ${data.usage.limit_text}`;
      fill.style.width = `${data.usage.used_percent}%`;
      gauge.toggleAttribute("data-low", !!data.usage.low);
      gauge.setAttribute("aria-valuenow", String(data.usage.free)); gauge.setAttribute("aria-valuetext", text);
      free.textContent = text;
    }
  }

  function line(text, tone) {
    const item = document.createElement("li");
    item.className = "upload-" + tone;
    item.textContent = text;
    results.prepend(item);
    return item;
  }

  function precheck(file) {
    const dot = file.name.lastIndexOf("."), ext = dot > 0 ? file.name.slice(dot).toLowerCase() : "";
    if (REFUSED[ext]) return REFUSED[ext];
    if (ACCEPT.length && !ACCEPT.includes(ext)) return `${ext || "That kind of file"} is not accepted. Accepted: ${ACCEPT.join(", ")}.`;
    if (file.size > FILE_LIMIT) return `That file is ${megabytes(file.size)}; the limit is ${megabytes(FILE_LIMIT)} a file.`;
    if (file.size === 0) return "That file is empty.";
    if (file.size > Number(gauge.getAttribute("aria-valuenow"))) return QUOTA_FULL;
    return "";
  }

  async function upload(files) {
    if (busy) return;
    busy = true;
    quotaPrompt?.remove();
    quotaPrompt = null;
    const showQuotaPrompt = () => { quotaPrompt ||= line(QUOTA_FULL, "error"); };
    for (const file of Array.from(files)) {
      const early = precheck(file);
      if (early === QUOTA_FULL) { showQuotaPrompt(); continue; }
      if (early) { line(`${file.name}: ${early}`, "error"); continue; }
      const item = line(`Uploading ${file.name}…`, "working");
      const form = new FormData();
      form.append("file", file);
      let result = null;
      try { result = await post(panel.dataset.url, form); } catch (e) { /* offline */ }
      if (!result) { item.className = "upload-error"; item.textContent = `${file.name}: the upload could not be sent.`; continue; }
      if (result.status === 413 && result.data.error === QUOTA_FULL) { item.remove(); showQuotaPrompt(); continue; }
      if (!result.ok) { item.className = "upload-error"; item.textContent = `${file.name}: ${result.data.error || "the upload failed."}`; continue; }
      adopt(result.data);
      // Success is silent (#395): the document appearing in the Documents drawer is the confirmation, so the working line goes and nothing is said on the board. Only what the person must know about what was
      // staged (a cut: rows, columns, pages) is kept, as the file's own note; a failed upload still says why (above).
      const notes = (result.data.uploaded.notes || []).join(" ");
      if (notes) { item.className = "upload-ok"; item.textContent = `${file.name}: ${notes}`; } else item.remove();
    }
    busy = false;
    input.value = "";
  }

  // ---- the dialog --------------------------------------------------------------------------------------------------------------------------------------------------------
  const focusable = () => Array.from(panel.querySelectorAll("a[href], button, [tabindex]:not([tabindex='-1'])")).filter((el) => !el.hidden && !el.disabled);
  function open() { dialog.hidden = false; document.body.classList.add("help-open"); add.setAttribute("aria-expanded", "true"); panel.focus(); }
  function close() { dialog.hidden = true; document.body.classList.remove("help-open"); add.setAttribute("aria-expanded", "false"); add.focus(); }
  add.addEventListener("click", open);
  closeButton.addEventListener("click", close);
  dialog.addEventListener("click", (event) => { if (event.target === dialog) close(); });
  choose.addEventListener("click", () => input.click());
  drop.addEventListener("keydown", (event) => { if (event.target === drop && (event.key === "Enter" || event.key === " ")) { event.preventDefault(); input.click(); } });
  input.addEventListener("change", () => { if (input.files && input.files.length) upload(input.files); });
  for (const type of ["dragenter", "dragover"]) dialog.addEventListener(type, (event) => { event.preventDefault(); drop.classList.add("over"); });
  for (const type of ["dragleave", "drop"]) dialog.addEventListener(type, (event) => { if (type === "drop" || event.target === drop || event.target === dialog) drop.classList.remove("over"); });
  dialog.addEventListener("drop", (event) => { event.preventDefault(); if (event.dataTransfer && event.dataTransfer.files.length) upload(event.dataTransfer.files); });
  document.addEventListener("keydown", (event) => {
    if (dialog.hidden) return;
    if (event.key === "Escape") { event.preventDefault(); event.stopPropagation(); close(); }
    else if (event.key === "Tab") {
      const list = focusable();
      if (!list.length) return;
      const first = list[0], last = list[list.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  }, true);

  // ---- after the upload: delete ---------------------------------------------------------------------------------------------------------------------
  async function remove(id, name) {
    let result = null;
    try { result = await post(`/documents/${id}/remove`); } catch (e) { /* offline */ }
    if (!result || !result.ok) { say((result && result.data.error) || "Could not delete that document.", "bad"); return false; }
    adopt(result.data);
    if (window.MoabPins && window.MoabPins.sync) window.MoabPins.sync(result.data.pins || []);
    const views = result.data.views_removed || 0;
    say(`Deleted ${name || "the document"}: the file and its data are gone.${views ? ` ${views} saved view${views === 1 ? "" : "s"} of it ${views === 1 ? "was" : "were"} removed with it.` : ""}`, "ok");
    return true;
  }

  window.MoabDocuments = { remove, open, close };
})();
