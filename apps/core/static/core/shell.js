(() => {
  const frame = document.querySelector(".app-signed-in");
  const trigger = document.getElementById("shell-search-trigger");
  if (!frame || !trigger) return;
  const palette = document.getElementById("shell-search");
  const input = document.getElementById("shell-search-input");
  const results = Array.from(palette.querySelectorAll("li"));
  const empty = document.getElementById("shell-search-empty");
  function filter() {
    const terms = input.value.trim().toLowerCase().split(/\s+/);
    const links = [];
    for (const result of results) {
      const text = result.textContent.toLowerCase();
      result.hidden = !terms.every(term => text.includes(term));
      if (!result.hidden) links.push(result.firstElementChild);
    }
    empty.hidden = links.length > 0;
    return links;
  }
  function search() {
    if (palette.open) return;
    input.value = "";
    filter();
    palette.showModal();
    input.focus();
  }
  trigger.addEventListener("click", search);
  input.addEventListener("input", filter);
  palette.addEventListener("click", event => {
    if (event.target === palette) palette.close();
  });
  palette.addEventListener("keydown", event => {
    if (!["Enter", "ArrowUp", "ArrowDown"].includes(event.key)) return;
    const links = filter();
    if (!links.length || (event.key === "Enter" && event.target !== input)) return;
    event.preventDefault();
    if (event.key === "Enter") {
      links[0].click();
    } else {
      const current = links.indexOf(document.activeElement);
      const next = event.key === "ArrowDown" ? current + 1 : current < 0 ? links.length - 1 : current - 1;
      (links[next] || input).focus();
    }
  });

  const account = document.querySelector(".shell-account");
  document.addEventListener("click", event => {
    if (!account.contains(event.target)) account.open = false;
  });
  // One dismissal for every side card: a click off the card's box, in addition to Escape and the plain ×.
  document.querySelectorAll("dialog.shell-detail").forEach(card => {
    card.addEventListener("click", event => {
      if (event.target !== card) return;
      const box = card.getBoundingClientRect();
      const onCard = event.clientX >= box.left && event.clientX <= box.right
        && event.clientY >= box.top && event.clientY <= box.bottom;
      if (!onCard) card.close();
    });
  });
  document.addEventListener("keydown", event => {
    if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
      event.preventDefault();
      search();
    } else if (event.key === "Escape" && account.open && !palette.open) {
      account.open = false;
      account.querySelector("summary").focus();
    }
  });
  const collapse = document.getElementById("shell-collapse");
  function setCollapsed(collapsed) {
    frame.toggleAttribute("data-collapsed", collapsed);
    collapse.setAttribute("aria-expanded", String(!collapsed));
    const label = collapsed ? "Expand" : "Collapse";
    collapse.setAttribute("aria-label", label);
    collapse.title = label;
  }
  let stored;
  try { stored = localStorage.getItem("agora-sidebar-collapsed"); } catch {}
  setCollapsed(stored === null || stored === undefined ? matchMedia("(max-width: 640px)").matches : stored === "true");
  collapse.addEventListener("click", () => {
    const collapsed = !frame.hasAttribute("data-collapsed");
    setCollapsed(collapsed);
    try { localStorage.setItem("agora-sidebar-collapsed", String(collapsed)); } catch {}
  });
  frame.querySelectorAll(".shell-navigation summary").forEach(summary => {
    summary.addEventListener("click", event => {
      if (!frame.hasAttribute("data-collapsed")) return;
      event.preventDefault();
      setCollapsed(false);
      summary.parentElement.open = true;
    });
  });
  const detail = document.getElementById("shell-detail");
  if (detail) {
    const content = detail.querySelector(".shell-detail-content");
    let pending;
    let returnFocus = null;

    function mount(section) {
      const heading = section.querySelector("h1");
      if (heading) {
        const title = document.createElement("h2");
        title.textContent = heading.textContent;
        heading.replaceWith(title);
      }
      content.replaceChildren(section);
      window.ABOSLocalTime?.localize(section);
      if (!detail.open) {
        detail.addEventListener("close", () => {
          content.replaceChildren();
          if (returnFocus && returnFocus.isConnected) returnFocus.focus();
        }, { once: true });
        detail.showModal();
      }
    }

    // innerHTML and replaceWith skip HTMX init. process() is htmx 2's hook for markup inserted outside a request.
    function activateInserted(root) {
      if (!root) return;
      window.htmx?.process(root);
      window.ABOSLocalTime?.localize(root);
    }

    // The HTMX controls update #registry-results and leave the address bare, so the
    // refresh has to read their search, sort, page size, and page.
    function listAddress() {
      const params = new URLSearchParams();
      const search = document.getElementById("registry-search");
      const state = document.getElementById("registry-table-state");
      const sort = document.getElementById("registry-table-sort");
      const pageField = document.getElementById("registry-table-page");
      const sortField = sort && sort.querySelector('[name="sort"]');
      const dirField = sort && sort.querySelector('[name="dir"]');
      const perPage = state && state.querySelector('[name="per_page"]');
      const queryField = state && state.querySelector('[name="q"]');
      const q = search ? search.value : queryField ? queryField.value : "";
      if (q) params.set("q", q);
      if (sortField && sortField.value) params.set("sort", sortField.value);
      if (dirField && dirField.value) params.set("dir", dirField.value);
      if (perPage && perPage.value) params.set("per_page", perPage.value);
      if (pageField && pageField.value) params.set("page", pageField.value);
      const query = params.toString();
      return query ? `${location.pathname}?${query}` : location.pathname;
    }

    // Phase B. One fragment GET from the live list controls, then htmx.process.
    // Throws when the read fails so the caller can retry the GET. Never posts.
    async function refreshList() {
      const results = document.getElementById("registry-results");
      if (!results) throw new Error("missing registry list");
      const listed = await fetch(listAddress(), { headers: { "HX-Request": "true" }, credentials: "same-origin" });
      if (!listed.ok) throw new Error("list refresh failed");
      const fresh = document.getElementById("registry-results");
      if (!fresh) throw new Error("missing registry list");
      fresh.innerHTML = await listed.text();
      activateInserted(fresh);
    }

    function noteOn(form, message) {
      let alert = form.querySelector("[data-mutation-error]");
      if (!alert) {
        alert = document.createElement("p");
        alert.setAttribute("role", "alert");
        alert.dataset.mutationError = "";
        form.prepend(alert);
      }
      alert.textContent = message;
    }

    function offerListRefresh(closeAfter) {
      if (content.querySelector("[data-list-refresh]")) return;
      const note = document.createElement("p");
      note.dataset.listRefresh = "";
      note.setAttribute("role", "status");
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "Refresh list";
      retry.addEventListener("click", () => {
        note.remove();
        refreshAfterCommit(closeAfter);
      });
      note.append("The list could not be refreshed. ", retry);
      content.append(note);
    }

    // Retry the GET once, then leave a button that only calls this again.
    async function refreshAfterCommit(closeAfter) {
      try {
        await refreshList();
      } catch {
        try {
          await refreshList();
        } catch {
          offerListRefresh(closeAfter);
          return;
        }
      }
      content.querySelector("[data-list-refresh]")?.remove();
      if (closeAfter && detail.open) detail.close();
    }

    // Phase A. Exactly one POST to the form's explicit action. A thrown fetch is a lost response.
    async function postMutation(form, submitter) {
      const body = submitter ? new FormData(form, submitter) : new FormData(form);
      const response = await fetch(form.action, { method: "POST", body, credentials: "same-origin" });
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!response.ok) return { state: "rejected", page };
      return { state: "committed", page };
    }

    // Save and delete share this. closeAfter is the only branch: a list document closes, a detail stays.
    async function commitSlideOver(form, submitter) {
      let posted;
      try {
        posted = await postMutation(form, submitter);
      } catch {
        noteOn(form, "The result was not confirmed.");
        await refreshAfterCommit(false);
        return;
      }
      if (posted.state === "rejected") {
        const section = posted.page.getElementById("registry-detail");
        if (section) mount(section);
        else noteOn(form, "The change was not saved.");
        return;
      }
      const section = posted.page.getElementById("registry-detail");
      const closeAfter = posted.page.getElementById("registry-results") !== null && section === null;
      if (section) mount(section);
      await refreshAfterCommit(closeAfter);
    }

    async function openDetail(url, signal) {
      const response = await fetch(url, { signal, credentials: "same-origin" });
      if (!response.ok) {
        location.assign(url);
        return;
      }
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      const section = page.getElementById("registry-detail");
      if (!section) {
        location.assign(url);
        return;
      }
      mount(section);
    }

    document.addEventListener("click", async event => {
      const link = event.target.closest("a[data-shell-detail]");
      if (!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey ||
          event.shiftKey || event.altKey || link.origin !== location.origin) return;
      event.preventDefault();
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      returnFocus = link;
      try {
        await openDetail(link.href, controller.signal);
      } catch (error) {
        if (error.name !== "AbortError") location.assign(link.href);
      }
    });

    detail.addEventListener("submit", event => {
      const form = event.target;
      // method=dialog is the native × control. Only mounted mutation POSTs are fetched.
      if (!(form instanceof HTMLFormElement) || form.method !== "post") return;
      event.preventDefault();
      // A failure after the POST must not reach form.submit(). That replayed a committed delete.
      commitSlideOver(form, event.submitter).catch(() => offerListRefresh(false));
    });
  }

  const appearanceSettings = document.getElementById("appearance-settings");
  if (!appearanceSettings) return;
  const theme = window.AgoraTheme;
  const fields = [
    { name: "theme", control: document.getElementById("appearance"), read: theme.choice, apply: theme.set },
    { name: "display_theme", control: document.getElementById("display-palette"), read: theme.palette, apply: theme.setPalette },
  ];
  const edited = new Set();
  const url = appearanceSettings.dataset.url;
  let writes = Promise.resolve();
  for (const field of fields) {
    field.control.value = field.read();
    field.control.addEventListener("change", () => {
      const value = field.control.value;
      field.apply(value);
      edited.add(field.name);
      if (!url) return;
      writes = writes.then(() => fetch(url, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRFToken": document.querySelector("[name=csrfmiddlewaretoken]").value,
        },
        body: JSON.stringify({ values: { [field.name]: value } }),
      })).catch(() => {});
    });
  }
  if (url) {
    fetch(url).then(response => response.ok ? response.json() : null).then(data => {
      if (!data) return;
      for (const field of fields) {
        if (!edited.has(field.name)) {
          field.apply(data.preferences[field.name]);
          field.control.value = field.read();
        }
      }
    }).catch(() => {});
  }
})();
