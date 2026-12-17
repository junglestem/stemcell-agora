// The help viewer (#239): a generated guide in a panel over the board, in place, and nowhere else (owner scope, 2026-12-10: in-app only).
// The profile menu's Help > User Guide and Help > System Overview rows open it, each with its own document (data-url) and its own panel title (data-title, #413). Close (the X), Esc or a click on the backdrop dismisses it and returns focus to where the person was; nothing underneath is
// touched, so their thread and question are exactly as they left them. The content is fetched from the row's data-url each time it opens, so it is current by construction.
(function () {
  const items = Array.from(document.querySelectorAll("#help-viewer-item, #help-overview-item"));  // User Guide and System Overview: two rows, two documents, one viewer
  const viewer = document.getElementById("help-viewer");
  if (!items.length || !viewer) return;
  const panel = viewer.querySelector(".help-panel");
  const body = document.getElementById("help-viewer-body");
  const closeButton = document.getElementById("help-viewer-close");
  const heading = document.getElementById("help-viewer-title");
  let opener = null;
  let title = heading.textContent;  // the title of the document now open; the loading and failure copy name it

  function focusable() {
    return Array.from(panel.querySelectorAll("a[href], button, [tabindex]:not([tabindex='-1'])")).filter((el) => !el.hidden);
  }

  let current = 0;  // the token of the load that owns the panel; opening another guide or closing bumps it, so a slow earlier response can never write under a later title
  let controller = null;

  function invalidate() {
    current += 1;
    if (controller) controller.abort();
    controller = null;
  }

  async function load(url) {
    const token = ++current;
    controller = typeof AbortController === "function" ? new AbortController() : null;
    body.textContent = "Loading the " + title + "…";
    try {
      const response = await fetch(url, { headers: { Accept: "text/html" }, credentials: "same-origin", signal: controller ? controller.signal : undefined });
      if (!response.ok) throw new Error(String(response.status));
      const html = await response.text();
      if (token !== current) return;  // superseded while in flight (and abort is only a courtesy: a response already in hand still lands here)
      body.innerHTML = html;  // server-rendered from the generated Markdown, every declared text escaped there
    } catch (error) {
      if (token !== current) return;
      body.textContent = "The " + title + " could not be loaded. Try again in a moment.";
    }
  }

  function open(event) {
    invalidate();
    opener = document.getElementById("profile-button");
    const menu = document.getElementById("profile-menu");
    if (menu && !menu.hidden && opener) opener.click();  // the profile menu closes itself the way it does on any outside click
    const item = event.currentTarget;
    title = item.dataset.title || item.textContent.trim();
    heading.textContent = title;
    closeButton.setAttribute("aria-label", "Close the " + title);
    viewer.hidden = false;
    document.body.classList.add("help-open");
    panel.focus();
    load(item.dataset.url);
  }

  function close() {
    invalidate();
    viewer.hidden = true;
    document.body.classList.remove("help-open");
    body.textContent = "";
    if (opener) opener.focus();
  }

  items.forEach((item) => item.addEventListener("click", open));
  closeButton.addEventListener("click", close);
  body.addEventListener("click", (event) => {  // the guide's table-of-contents links scroll the panel, not the page underneath
    const link = event.target.closest('a[href^="#"]');
    if (!link) return;
    event.preventDefault();
    const target = body.querySelector("#" + CSS.escape(link.getAttribute("href").slice(1)));
    if (target) target.scrollIntoView({ block: "start" });
  });
  viewer.addEventListener("click", (event) => { if (event.target === viewer) close(); });
  document.addEventListener("keydown", (event) => {
    if (viewer.hidden) return;
    if (event.key === "Escape") { event.preventDefault(); close(); }
    else if (event.key === "Tab") {
      const list = focusable();
      if (!list.length) return;
      const first = list[0], last = list[list.length - 1];
      if (event.shiftKey && (document.activeElement === first || document.activeElement === panel)) { event.preventDefault(); last.focus(); }
      else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
    }
  });
})();
