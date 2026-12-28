(() => {
  const outlet = document.getElementById("main");
  const section = () => outlet?.querySelector(":scope > [data-shell-section]");
  const initial = section();
  if (!initial || !window.htmx) return;

  const htmx = window.htmx;
  const links = [...document.querySelectorAll(".shell-navigation a[data-section-link]")];
  const route = url => url.pathname + url.search;
  const enabled = url => url.origin === location.origin && links.some(link => link.pathname === url.pathname);
  const snapshots = new Map();
  // Measure serialized payloads in UTF-8. A large section remains usable as a cold route.
  const byteLimit = 512 * 1024;
  const encoder = new TextEncoder();
  const scope = initial.dataset.sectionScope;
  const pollers = '[hx-trigger^="every "]';
  const selection = "select[data-section-selection][id]";
  let bytes = 0;
  let epoch = 0;
  let stopped = false;
  let expiryTimer;
  let deadline;
  let active = {key: history.state?.abosSection ?? crypto.randomUUID(), route: route(location)};

  htmx.config.historyEnabled = false;
  history.scrollRestoration = "manual";

  function setDeadline(seconds) {
    clearTimeout(expiryTimer);
    deadline = Date.now() + 1000 * Number(seconds);
    function checkDeadline() {
      const remaining = deadline - Date.now();
      if (remaining <= 0) fullPage(location.href, true);
      else expiryTimer = setTimeout(checkDeadline, Math.min(remaining, 2147483647));
    }
    expiryTimer = setTimeout(checkDeadline, Math.min(Math.max(0, deadline - Date.now()), 2147483647));
  }
  setDeadline(initial.dataset.sectionTtl);

  function drop(key) {
    bytes -= snapshots.get(key)?.bytes ?? 0;
    snapshots.delete(key);
  }

  function hold() {
    const current = section();
    if (!current?.hasAttribute("data-section-cache")) return;
    const clone = current.cloneNode(true);
    // Only opted-in, read-only markup and marked selections are snapshot data.
    // Private islands must be repopulated by an authorized refresh endpoint.
    clone.removeAttribute("data-section-ttl");
    clone.querySelectorAll(
      "[data-section-private], script, template, form, input, textarea, button, iframe, [contenteditable], " +
      "[hx-post], [hx-put], [hx-patch], [hx-delete], [data-hx-post], [data-hx-put], [data-hx-patch], [data-hx-delete]",
    ).forEach(node => node.remove());
    clone.querySelectorAll("select:not([data-section-selection][id])").forEach(node => node.remove());
    clone.querySelectorAll(".htmx-request, .htmx-added, .htmx-settling").forEach(node => {
      node.classList.remove("htmx-request", "htmx-added", "htmx-settling");
    });
    clone.querySelectorAll("[data-section-wait]").forEach(node => node.removeAttribute("data-section-wait"));
    const selected = [...current.querySelectorAll(selection)]
      .filter(control => !control.closest("[data-section-private], form"))
      .map(control => [control.id, control.value]);
    const html = clone.outerHTML;
    const size = encoder.encode(html).length + encoder.encode(JSON.stringify([active, selected])).length;
    drop(active.key);
    if (size > byteLimit) return;
    snapshots.set(active.key, {route: active.route, html, selected, bytes: size});
    bytes += size;
    while (snapshots.size > 8 || bytes > byteLimit) drop(snapshots.keys().next().value);
  }

  function stopPollers() {
    section()?.querySelectorAll(pollers).forEach(source => {
      source.setAttribute("data-section-wait", "");
      htmx.trigger(source, "htmx:abort");
    });
  }

  function stop() {
    stopped = true;
    clearTimeout(expiryTimer);
    epoch++;
    snapshots.clear();
    bytes = 0;
    htmx.trigger(outlet, "htmx:abort");
    stopPollers();
  }

  function fullPage(url, replace = false) {
    stop();
    outlet.replaceChildren();
    if (replace) location.replace(url);
    else location.assign(url);
  }

  function mount(next, destination, key, restore) {
    if (!restore) setDeadline(next.dataset.sectionTtl);
    hold();
    stopPollers();
    const target = route(destination);
    // Register the initial entry as part of the first shell navigation.
    if (!key && !history.state?.abosSection && route(location) === active.route) {
      history.replaceState({abosSection: active.key}, "");
    }
    active = {key: key ?? crypto.randomUUID(), route: target};
    if (!key) history.pushState({abosSection: active.key}, "", target);
    else if (history.state?.abosSection !== key) history.replaceState({abosSection: key}, "", target);

    for (const [id, value] of restore?.selected ?? []) {
      const control = next.querySelector(`#${CSS.escape(id)}`);
      if (control?.matches(selection)) {
        for (const option of control.options) option.toggleAttribute("selected", option.value === value);
      }
    }
    if (restore) {
      next.querySelectorAll(pollers).forEach(source => source.setAttribute("data-section-wait", ""));
    }
    htmx.swap(outlet, next.outerHTML, {swapStyle: "innerHTML", settleDelay: 0});
    document.title = next.dataset.sectionTitle;
    for (const link of links) {
      if (link.pathname === destination.pathname) {
        link.setAttribute("aria-current", "page");
        for (let group = link.closest("details"); group; group = group.parentElement.closest("details")) {
          group.open = true;
        }
      } else {
        link.removeAttribute("aria-current");
      }
    }
    const heading = section().querySelector("h1");
    if (heading) {
      heading.tabIndex = -1;
      heading.focus({preventScroll: true});
    }
    outlet.scrollTop = 0;
    window.scrollTo(0, 0);

    if (restore) {
      const mounted = section();
      // Give the restored shape a paint before starting the catch-up.
      requestAnimationFrame(() => setTimeout(() => {
        if (!stopped && mounted.isConnected) {
          mounted.dispatchEvent(new Event("abos:section-painted", {bubbles: true}));
        }
      }, 0));
    }
  }

  function navigate(url, fromHistory = false, entryKey = null) {
    if (Date.now() >= deadline) {
      fullPage(url.href, fromHistory);
      return;
    }
    const generation = ++epoch;
    htmx.trigger(outlet, "htmx:abort");
    const target = route(url);
    const currentKey = fromHistory ? entryKey : history.state?.abosSection;
    const displayedEntry = !currentKey || currentKey === active.key;
    if (target === active.route && route(location) === active.route && displayedEntry) return;

    const parse = html => {
      const template = document.createElement("template");
      template.innerHTML = html;
      return template.content.firstElementChild;
    };
    const cached = fromHistory
      ? snapshots.get(entryKey)
      : [...snapshots.values()].reverse().find(value => value.route === target);
    const key = fromHistory ? entryKey ?? crypto.randomUUID() : null;
    if (cached?.route === target) {
      mount(parse(cached.html), url, key, cached);
      return;
    }

    htmx.ajax("GET", target, {
      source: outlet,
      headers: {"X-ABOS-Section": "true", "HX-Current-URL": url.href},
      handler: (_, {xhr}) => {
        if (generation !== epoch) return;
        const redirect = xhr.getResponseHeader("HX-Redirect");
        const next = xhr.status === 200 && !redirect ? parse(xhr.responseText) : null;
        if (!next?.hasAttribute("data-shell-section") || next.dataset.sectionScope !== scope) {
          fullPage(redirect || url.href, fromHistory);
          return;
        }
        mount(next, url, key);
      },
    }).catch(() => {
      if (generation === epoch) fullPage(url.href, fromHistory);
    });
  }

  document.addEventListener("click", event => {
    const link = event.target.closest(".shell-navigation a[href]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.altKey ||
        event.ctrlKey || event.metaKey || event.shiftKey || (link.target && link.target !== "_self") ||
        link.hasAttribute("download")) return;
    const url = new URL(link.href);
    if (stopped || !link.hasAttribute("data-section-link") || !enabled(url) || url.hash) {
      if (!url.hash || route(url) !== route(location) || url.origin !== location.origin) stop();
      return;
    }
    event.preventDefault();
    navigate(url);
  });
  window.addEventListener("popstate", event => {
    if (stopped || !enabled(location) || location.hash) {
      // Hash navigation within the current section remains native.
      if (!stopped && event.state?.abosSection === active.key && route(location) === active.route) return;
      fullPage(location.href, true);
      return;
    }
    navigate(new URL(location.href), true, event.state?.abosSection);
  });

  document.addEventListener("htmx:beforeOnLoad", event => {
    const {xhr, elt} = event.detail;
    if (!section()?.contains(elt)) return;
    const redirect = xhr.getResponseHeader("HX-Redirect");
    if (redirect || [401, 403, 404].includes(xhr.status) ||
        (xhr.status === 200 && elt.matches(pollers) && xhr.getResponseHeader("X-ABOS-Section-Scope") !== scope)) {
      event.preventDefault();
      fullPage(redirect || location.href, true);
    }
  });
  document.querySelector(".shell-account form")?.addEventListener("submit", stop);
  window.addEventListener("pagehide", () => {
    stop();
    outlet.replaceChildren();
  });
  window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });
})();
