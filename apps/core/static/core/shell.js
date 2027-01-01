(() => {
  document.addEventListener("configure:succeeded", ({ target }) => {
    const selector = "[data-configure-surface], #main";
    const surface = target.closest(selector);
    surface?.querySelectorAll("[data-configure-error]").forEach(alert => {
      if (alert.closest(selector) === surface) alert.hidden = true;
    });
  });

  document.addEventListener("htmx:beforeSwap", ({ detail }) => {
    if (detail.xhr.getResponseHeader("X-Configure-Succeeded") !== "true") return;
    detail.requestConfig.elt.dispatchEvent(new Event("configure:succeeded", { bubbles: true }));
  });
})();

(() => {
  // The every-filter runs when a poll starts. Recheck in htmx:beforeSwap, the
  // same refusal smart-board.js uses, so a control focused while that response
  // is in flight stays put. HTMX can restore a replaced node that has an id.
  // An id-less sort or page link is simply removed.
  document.addEventListener("htmx:beforeSwap", (event) => {
    const source = event.detail?.requestConfig?.elt;
    const trigger = source?.getAttribute?.("hx-trigger") || "";
    if (!trigger.includes("every")) return;
    const target = event.detail.target;
    const active = document.activeElement;
    if (!target || !active || active === document.body) return;
    if (target === active || target.contains(active)) {
      event.detail.shouldSwap = false;
    }
  });
  // Out-of-band swaps skip the check above. A focused field keeps what the
  // operator is typing; the next refresh restores the stored value once they leave it.
  document.addEventListener("htmx:oobBeforeSwap", (event) => {
    const target = event.detail?.target;
    if (!target || document.activeElement !== target) return;
    if (!target.matches?.("input, textarea, select")) return;
    event.detail.shouldSwap = false;
  });
  // Inserting options leaves the select's previous choice selected. The
  // selected attribute is then only an attribute, so the dropdown keeps painting
  // the old label. Apply it through the value property, which repaints and does
  // not dispatch change.
  document.addEventListener("htmx:oobAfterSwap", (event) => {
    const target = event.detail?.target;
    if (!(target instanceof HTMLSelectElement)) return;
    const chosen = [...target.options].find((option) => option.hasAttribute("selected"));
    if (!chosen || target.value === chosen.value) return;
    target.value = chosen.value;
  });
})();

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
  // One dismissal for every side card: a click off the card's box, in addition to Escape and the Back button.
  document.addEventListener("click", event => {
    const card = event.target;
    if (!card.matches?.("dialog.shell-detail")) return;
    const box = card.getBoundingClientRect();
    const onCard = event.clientX >= box.left && event.clientX <= box.right
      && event.clientY >= box.top && event.clientY <= box.bottom;
    if (!onCard) card.close();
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
  function bindDetail(root, restoreUrl) {
    const detail = root.querySelector("#shell-detail");
    if (!detail) return;
    const listeners = new AbortController();
    const listenerOptions = {signal: listeners.signal};
    const content = detail.querySelector(".shell-detail-content");
    const sectionId = detail.dataset.detailSection || "registry-detail";
    const resultsId = detail.dataset.detailList || "registry-results";
    const saveFragment = detail.hasAttribute("data-detail-save-fragment");
    let pending;
    let returnFocus = null;
    // Back and a newer detail advance this on close. method=dialog removes open
    // before that event is dispatched, so a mutation can still see this session
    // after the dialog has closed. A late response may refresh the list. It may
    // not mount unless the dialog is still open.
    let editSession = 0;
    detail.addEventListener("close", () => {
      editSession += 1;
      delete detail.dataset.sectionDetailUrl;
      detail.removeAttribute("data-section-detail-pending");
      pending?.abort();
    });

    function sameEdit(session) {
      return detail.isConnected && session === editSession;
    }

    function sameOpenEdit(session) {
      return detail.open && sameEdit(session);
    }

    function mount(section) {
      const heading = section.querySelector("h1");
      if (heading) {
        const title = document.createElement("h2");
        title.className = heading.className;
        title.replaceChildren(...heading.childNodes);
        heading.replaceWith(title);
      }
      content.replaceChildren(section);
      window.ABOSLocalTime?.localize(section);
      // Sidecar forms post through this file. Polls, and an hx-post that swaps
      // its own target, are HTMX: fetching that post here would remount the sidecar.
      section.querySelectorAll("[hx-trigger*='every']").forEach((node) => window.htmx?.process(node));
      section.querySelectorAll("form[hx-post]").forEach((node) => {
        if (!node.closest("[hx-trigger*='every']")) window.htmx?.process(node);
      });
      section.dispatchEvent(new Event("shell-detail:mounted", { bubbles: true }));
      if (!detail.open) {
        detail.addEventListener("close", () => {
          content.replaceChildren();
          const trigger = returnFocus?.isConnected ? returnFocus : document.getElementById(returnFocus?.id);
          trigger?.focus({preventScroll: saveFragment});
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
    // refresh reads their search, sort, page size, and page. A detail names its
    // fragment; those controls are appended so a save does not reload the page.
    // With no controls, the fragment stays bare.
    function listAddress() {
      const filter = document.getElementById(resultsId)?.querySelector("[data-detail-list-tabs] [aria-current=page]");
      if (filter) return filter.href;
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
      const base = detail.dataset.detailRefresh || location.pathname;
      return query ? `${base}?${query}` : base;
    }

    // Phase B. One fragment GET from the live list controls, then htmx.process.
    // Throws when the read fails so the caller can retry the GET. Never posts.
    async function refreshList() {
      if (!detail.isConnected) return;
      const results = document.getElementById(resultsId);
      if (!results) throw new Error("missing detail list");
      const listed = await fetch(listAddress(), { headers: { "HX-Request": "true" }, credentials: "same-origin" });
      if (!listed.ok) throw new Error("list refresh failed");
      const html = await listed.text();
      if (!detail.isConnected) return;
      const fresh = document.getElementById(resultsId);
      if (!fresh) throw new Error("missing detail list");
      fresh.innerHTML = html;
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

    function offerListRefresh(closeAfter, session) {
      if (!sameEdit(session) || content.querySelector("[data-list-refresh]")) return;
      const note = document.createElement("p");
      note.dataset.listRefresh = "";
      note.setAttribute("role", "status");
      const retry = document.createElement("button");
      retry.type = "button";
      retry.textContent = "Refresh list";
      retry.addEventListener("click", () => {
        note.remove();
        refreshAfterCommit(closeAfter, session);
      });
      note.append("The list could not be refreshed. ", retry);
      content.append(note);
    }

    // Retry the GET once, then leave a button that only calls this again.
    // The list refresh is the committed mutation's. Closing belongs to its edit.
    async function refreshAfterCommit(closeAfter, session) {
      try {
        await refreshList();
      } catch {
        try {
          await refreshList();
        } catch {
          offerListRefresh(closeAfter, session);
          return;
        }
      }
      if (!sameEdit(session)) return;
      content.querySelector("[data-list-refresh]")?.remove();
      if (closeAfter && detail.open) detail.close();
    }

    // Phase A. Exactly one POST to the form's explicit action. A thrown fetch is a lost response.
    async function postMutation(form, submitter) {
      const body = submitter ? new FormData(form, submitter) : new FormData(form);
      // A field named action can shadow the form.action property.
      const headers = saveFragment ? {"X-Shell-Detail": "true"} : {};
      const response = await fetch(form.getAttribute("action"), {
        method: "POST", headers, body, credentials: "same-origin",
      });
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!response.ok) return { state: "rejected", page };
      return { state: "committed", page, configured: response.headers.get("X-Configure-Succeeded") === "true" };
    }

    // Save and delete share this. closeAfter is the only branch: a list document closes, a detail stays.
    async function commitSlideOver(form, submitter, session) {
      let posted;
      try {
        posted = await postMutation(form, submitter);
      } catch {
        if (sameEdit(session)) noteOn(form, "The result was not confirmed.");
        if (!saveFragment) await refreshAfterCommit(false, session);
        return;
      }
      if (posted.state === "rejected") {
        if (!sameOpenEdit(session)) return;
        const section = posted.page.getElementById(sectionId);
        if (section) mount(section);
        else noteOn(form, "The change was not saved.");
        return;
      }
      if (posted.configured && sameOpenEdit(session)) {
        form.dispatchEvent(new Event("configure:succeeded", { bubbles: true }));
      }
      const undo = posted.page.querySelector("form.abos-undo-toast");
      if (undo) {
        document.querySelector("body > form.abos-undo-toast")?.remove();
        document.body.append(undo);
      }
      const section = posted.page.getElementById(sectionId);
      const closeAfter = !section && (posted.page.querySelector("[data-close-shell-detail]") ||
        posted.page.getElementById(resultsId));
      if (section && sameOpenEdit(session)) mount(section);
      if (!saveFragment) {
        await refreshAfterCommit(closeAfter, session);
        return;
      }
      if (!detail.isConnected) return;
      const rowSwap = posted.page.querySelector("template[data-detail-row-swap]");
      const savedRow = rowSwap?.content.querySelector("[data-detail-saved-row]") ??
        posted.page.querySelector("[data-detail-saved-row]");
      const target = document.getElementById(savedRow?.id);
      if (!target || !document.getElementById(resultsId)?.contains(target)) return;
      window.htmx.swap(target, (rowSwap ?? savedRow).outerHTML, {swapStyle: "none"});
      if (closeAfter && sameOpenEdit(session)) detail.close();
    }

    async function openDetail(url, signal, session, restoring) {
      const response = await fetch(url, { signal, credentials: "same-origin" });
      if (!sameEdit(session)) return;
      if (!response.ok) {
        if (!restoring) location.assign(url);
        return;
      }
      if (restoring && response.headers.get("X-ABOS-Section-Scope") !== root.dataset.sectionScope) {
        location.replace(location.href);
        return;
      }
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!sameEdit(session)) return;
      const section = page.getElementById(sectionId);
      if (!section) {
        if (!restoring) location.assign(url);
        return;
      }
      mount(section);
    }

    async function loadDetail(url, trigger, restoring = false) {
      const session = ++editSession;
      pending?.abort();
      const controller = new AbortController();
      pending = controller;
      returnFocus = trigger;
      if (root.hasAttribute?.("data-section-hydrate") && (!trigger || !detail.contains(trigger))) {
        detail.dataset.sectionDetailUrl = new URL(url, location.origin).pathname;
        detail.setAttribute("data-section-detail-pending", "");
      }
      try {
        await openDetail(url, controller.signal, session, restoring);
      } catch (error) {
        if (!restoring && error.name !== "AbortError" && sameEdit(session)) location.assign(url);
      } finally {
        if (sameEdit(session)) detail.removeAttribute("data-section-detail-pending");
      }
    }

    document.addEventListener("click", event => {
      const link = event.target.closest("a[data-shell-detail]");
      if (!link || event.defaultPrevented || event.button || event.metaKey || event.ctrlKey ||
          event.shiftKey || event.altKey || link.origin !== location.origin) return;
      event.preventDefault();
      loadDetail(link.href, link);
    }, listenerOptions);

    document.addEventListener("submit", event => {
      const form = event.target;
      if (event.defaultPrevented || !form.matches('form[data-shell-detail][method="get"]')) return;
      event.preventDefault();
      loadDetail(form.action, event.submitter);
    }, listenerOptions);

    detail.addEventListener("submit", event => {
      const form = event.target;
      // method=dialog closes natively. An hx-post swaps its own target, so fetching it here would remount the sidecar.
      if (event.defaultPrevented || !(form instanceof HTMLFormElement) || form.method !== "post" || form.hasAttribute("hx-post")) return;
      event.preventDefault();
      // A failure after the POST must not reach form.submit(). That replayed a committed delete.
      const session = editSession;
      commitSlideOver(form, event.submitter, session).catch(() => {
        if (!saveFragment) offerListRefresh(false, session);
      });
    });
    document.addEventListener("abos:section-unmount", () => {
      listeners.abort();
      pending?.abort();
    }, {once: true, signal: listeners.signal});
    if (restoreUrl) {
      const link = [...root.querySelectorAll("a[data-shell-detail]")].find(item => item.pathname === restoreUrl);
      loadDetail(restoreUrl, link, true);
    }
  }

  bindDetail(document);
  document.addEventListener("abos:section-mount", event => bindDetail(event.target, event.detail?.restoreDetailUrl));

  const appearanceSettings = document.getElementById("appearance-settings");
  if (!appearanceSettings) return;
  const theme = window.AgoraTheme;
  const appearance = document.getElementById("appearance");
  if (!appearance) return;
  const fields = [
    { name: "theme", control: appearance, read: theme.choice, apply: theme.set },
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
