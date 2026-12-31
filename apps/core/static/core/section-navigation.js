(() => {
  const outlet = document.getElementById("main");
  const fragment = () => outlet?.querySelector(":scope > [data-shell-section]");
  const initial = fragment();
  if ((!initial && !outlet?.dataset.shellScope) || !window.htmx) return;
  let legacy = !initial;
  const section = () => legacy ? outlet : fragment();

  const htmx = window.htmx;
  const links = [...document.querySelectorAll(".shell-navigation a[href]")];
  const route = url => url.pathname + url.search;
  const matchesRoute = (link, url) => link.origin === url.origin && link.pathname === url.pathname;
  const enabled = url => url.origin === location.origin && links.some(link => matchesRoute(link, url));
  const snapshots = new Map();
  function pageAssets(page) {
    const assets = [];
    for (let node = page.head.querySelector('meta[name="abos-page-head"]')?.nextElementSibling;
        node && !node.hasAttribute("data-shell-base-style"); node = node.nextElementSibling) assets.push(node);
    return assets;
  }
  let legacyStyles = legacy ? pageAssets(document).filter(node => node.matches('link[rel="stylesheet"]')) : [];
  const loadedScripts = new Map([...document.scripts].filter(script => script.src)
    .map(script => [script.src, Promise.resolve()]));
  // Measure serialized payloads in UTF-8. A large section remains usable as a cold route.
  const byteLimit = 512 * 1024;
  const encoder = new TextEncoder();
  const scope = initial?.dataset.sectionScope ?? outlet.dataset.shellScope;
  const pollers = '[hx-trigger^="every "]';
  const selection = "select[data-section-selection][id]";
  // Held values are section shape and filters. A control opts in. Everything else keeps
  // its markup default, so a composer, a correction, or an editor draft does not survive.
  const heldValue = "[data-section-selection], [data-rotation-kind]";
  let bytes = 0;
  let epoch = 0;
  let pendingPage;
  const sectionRequests = new Set();
  let behaviorToken = 0;
  let stopped = false;
  let expiryTimer;
  let deadline;
  let active = {key: history.state?.abosSection ?? crypto.randomUUID(), route: route(location)};

  function staticUrls(value) {
    return (value || "").split(/\s+/).filter(url =>
      url.startsWith("/static/") && !url.includes("..") && !url.includes("\\") && !url.includes("//"));
  }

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
  setDeadline(initial?.dataset.sectionTtl ?? outlet.dataset.shellTtl);

  function drop(key) {
    bytes -= snapshots.get(key)?.bytes ?? 0;
    snapshots.delete(key);
  }

  // outerHTML keeps attributes, not the properties a visitor just set. Opted-in controls
  // keep the value on screen. A committed number keeps data-last when the field is still mid-edit.
  // Every other control returns to its markup default.
  function copyValue(live, copy) {
    if (live.matches("textarea")) {
      copy.textContent = live.value;
    } else if (live.matches("input") && live.type !== "file") {
      if (live.type === "checkbox" || live.type === "radio") copy.toggleAttribute("checked", live.checked);
      else copy.setAttribute("value", live.dataset.last !== undefined && live.value !== live.dataset.last ? live.dataset.last : live.value);
    } else if (live.matches("select")) {
      const value = live.value;
      for (const option of copy.options) option.toggleAttribute("selected", option.value === value);
    }
  }

  function restoreDefault(live, copy) {
    // A draft contributes nothing. React writes a controlled input's current
    // text into defaultValue, so copying that default would keep keystrokes
    // the visitor never submitted. The markup default is empty.
    const draft = live.matches("[data-section-draft]");
    if (live.matches("textarea")) {
      copy.textContent = draft ? "" : live.defaultValue;
    } else if (live.matches("input") && live.type !== "file") {
      if (live.type === "checkbox" || live.type === "radio") copy.toggleAttribute("checked", !draft && live.defaultChecked);
      else if (!draft && live.defaultValue) copy.setAttribute("value", live.defaultValue);
      else copy.removeAttribute("value");
    } else if (live.matches("select")) {
      for (const option of copy.options) {
        const source = [...live.options].find((item) => item.value === option.value);
        option.toggleAttribute("selected", Boolean(source?.defaultSelected));
      }
    }
  }

  function syncControl(live, copy) {
    if (!live || !copy || live.nodeType !== 1 || live.tagName !== copy.tagName) return;
    if (live.matches("input, textarea, select")) {
      if (live.matches(heldValue) && !live.matches("[data-section-draft]")) copyValue(live, copy);
      else restoreDefault(live, copy);
    }
    const liveKids = [...live.children];
    const copyKids = [...copy.children];
    for (let i = 0; i < liveKids.length && i < copyKids.length; i++) syncControl(liveKids[i], copyKids[i]);
  }

  function hold() {
    const current = section();
    if (!current?.hasAttribute("data-section-cache")) return;
    const clone = current.cloneNode(true);
    syncControl(current, clone);
    const detail = current.querySelector("#shell-detail:is([open], [data-section-detail-pending])");
    const detailUrl = detail?.dataset.sectionDetailUrl ||
      current.querySelector("[data-section-hydrator]")?.dataset.detailUrl;
    // Only opted-in markup and marked selections are snapshot data.
    // Private islands and mutating endpoints must be repopulated by an authorized refresh.
    // JSON islands are data, not code: keep their text and drop the script so a restore cannot run it.
    clone.removeAttribute("data-section-ttl");
    clone.querySelectorAll('script[type="application/json"]').forEach(node => {
      const data = document.createElement("pre");
      data.hidden = true;
      if (node.id) data.id = node.id;
      data.textContent = node.textContent;
      node.replaceWith(data);
    });
    clone.querySelectorAll(
      "[data-section-private], [data-section-hydrator], script, iframe, [contenteditable], " +
      (current.hasAttribute("data-section-hydrate") ?
        'form:not([method="get"]), [form], [data-shell-detail][method="get"], #shell-detail, ' : "") +
      "[hx-post], [hx-put], [hx-patch], [hx-delete], [data-hx-post], [data-hx-put], [data-hx-patch], [data-hx-delete]",
    ).forEach(node => node.remove());
    clone.querySelectorAll(".htmx-request, .htmx-added, .htmx-settling").forEach(node => {
      node.classList.remove("htmx-request", "htmx-added", "htmx-settling");
    });
    clone.querySelectorAll("[data-section-wait]").forEach(node => node.removeAttribute("data-section-wait"));
    const selected = [...current.querySelectorAll(selection)]
      .filter(control => !control.closest("[data-section-private], form"))
      .map(control => [control.id, control.value]);
    clone.querySelectorAll("[data-section-live-attributes]").forEach(node => {
      for (const name of node.dataset.sectionLiveAttributes.split(" ")) node.removeAttribute(name);
      node.removeAttribute("data-section-live-attributes");
    });
    clone.querySelectorAll(".is-dragging, .drop-before, .drop-after").forEach(node => {
      node.classList.remove("is-dragging", "drop-before", "drop-after");
    });
    const html = clone.outerHTML;
    const size = encoder.encode(html).length + encoder.encode(JSON.stringify([active, selected, detailUrl])).length;
    drop(active.key);
    if (size > byteLimit) return;
    snapshots.set(active.key, {route: active.route, html, selected, detailUrl, bytes: size});
    bytes += size;
    while (snapshots.size > 8 || bytes > byteLimit) drop(snapshots.keys().next().value);
  }

  function stopPollers() {
    section()?.querySelectorAll(pollers).forEach(source => {
      source.setAttribute("data-section-wait", "");
      htmx.trigger(source, "htmx:abort");
    });
  }

  function abortSectionRequests() {
    for (const xhr of sectionRequests) xhr.abort();
    sectionRequests.clear();
  }

  function stop() {
    stopped = true;
    clearTimeout(expiryTimer);
    epoch++;
    pendingPage?.abort();
    abortSectionRequests();
    snapshots.clear();
    bytes = 0;
    htmx.trigger(outlet, "htmx:abort");
    stopPollers();
    section()?.dispatchEvent(new Event("abos:section-unmount", {bubbles: true}));
  }

  function fullPage(url, replace = false) {
    stop();
    outlet.replaceChildren();
    if (replace) location.replace(url);
    else location.assign(url);
  }

  function applySectionClass(next) {
    const token = next?.dataset.sectionClass || "";
    const previous = outlet.dataset.appliedSectionClass || "";
    if (previous) outlet.classList.remove(previous);
    if (token) {
      outlet.classList.add(token);
      outlet.dataset.appliedSectionClass = token;
    } else {
      delete outlet.dataset.appliedSectionClass;
    }
  }

  function ensureStyles(next) {
    for (const href of staticUrls(next?.dataset.sectionStyles)) {
      const absolute = new URL(href, location.origin).href;
      if ([...document.querySelectorAll('link[rel="stylesheet"]')].some(link => link.href === absolute)) continue;
      const link = document.createElement("link");
      link.rel = "stylesheet";
      link.href = href;
      document.head.append(link);
    }
  }

  const injectScript = url => new Promise((resolve, reject) => {
    const script = document.createElement("script");
    script.src = url;
    script.onload = () => { script.remove(); resolve(); };
    script.onerror = () => { script.remove(); reject(new Error(url)); };
    document.head.append(script);
  });

  async function loadScriptsOnce(assets, entry) {
    for (const url of assets) {
      if (stopped || entry !== active) return;
      const absolute = new URL(url, location.origin).href;
      if (!loadedScripts.has(absolute)) {
        loadedScripts.set(absolute, injectScript(url).catch(error => {
          loadedScripts.delete(absolute);
          throw error;
        }));
      }
      await loadedScripts.get(absolute);
    }
  }

  function loadBehavior(node) {
    const urls = staticUrls(node?.dataset.sectionScripts);
    if (!urls.length || !node?.isConnected) return Promise.resolve();
    const token = ++behaviorToken;
    return urls.reduce((chain, url) => chain.then(() => {
      if (token !== behaviorToken || !node.isConnected) return;
      if (url.endsWith("/canvas.js") && window.MoabCanvas) return;
      if (url.endsWith("/section-bind.js") && window.MoabBind) return;
      return injectScript(url);
    }), Promise.resolve());
  }

  function release(node) {
    if (!node?.hasAttribute("data-section-cache")) return;
    behaviorToken += 1;
    node.dispatchEvent(new Event("abos:section-release", {bubbles: true}));
  }

  function installHydrator(next, detailUrl) {
    const driver = document.createElement("div");
    driver.hidden = true;
    driver.setAttribute("data-section-wait", "");
    driver.setAttribute("data-section-hydrator", "");
    driver.setAttribute("hx-get", next.dataset.sectionHydrate);
    driver.setAttribute("hx-trigger", "abos:refocus");
    driver.setAttribute("hx-headers", '{"X-ABOS-Section": "true"}');
    if (detailUrl) driver.dataset.detailUrl = detailUrl;
    if (next.dataset.sectionHydrateInclude) {
      driver.setAttribute("hx-include", next.dataset.sectionHydrateInclude);
    }
    next.append(driver);
  }

  function mount(next, destination, key, restore, page = null) {
    if (!restore) setDeadline(page ? next.dataset.shellTtl : next.dataset.sectionTtl);
    const previous = section();
    hold();
    release(previous);
    previous?.dispatchEvent(new Event("abos:section-unmount", {bubbles: true}));
    stopPollers();
    abortSectionRequests();
    legacyStyles.forEach(style => style.remove());
    legacyStyles = [];
    legacy = Boolean(page);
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
      if (next.dataset.sectionHydrate) installHydrator(next, restore.detailUrl);
    }
    outlet.className = page ? next.className : "page";
    delete outlet.dataset.appliedSectionClass;
    if (page) {
      for (const style of pageAssets(page).filter(node => node.matches('link[rel="stylesheet"][href]'))) {
        const [href] = staticUrls(style.getAttribute("href"));
        if (!href) continue;
        const link = document.createElement("link");
        link.rel = "stylesheet";
        link.href = href;
        link.media = style.media;
        document.head.querySelector("[data-shell-base-style]").before(link);
        legacyStyles.push(link);
      }
    } else {
      ensureStyles(next);
      applySectionClass(next);
    }
    htmx.swap(outlet, page ? next.innerHTML : next.outerHTML, {swapStyle: "innerHTML", settleDelay: 0});
    document.title = page ? page.title : next.dataset.sectionTitle;
    section().dispatchEvent(new Event("abos:section-mount", {bubbles: true}));
    for (const link of links) {
      if (matchesRoute(link, destination)) {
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

    const mounted = section();
    const behavior = loadBehavior(mounted);
    const scripts = loadScriptsOnce(staticUrls(mounted.dataset.sectionOnce), active);
    scripts.catch(() => {
      if (mounted.isConnected) fullPage(location.href, true);
    });
    if (restore) {
      // Give the restored shape a paint before starting the catch-up. A section
      // with behavior scripts rebinds first, so the catch-up lands on the new nodes.
      // Behavior scripts mount pollers that were not in the snapshot (the
      // canvas driver is an hx-post, and the snapshot drops those). Mark every
      // poller that exists at catch-up, then let the painted event start it.
      const paint = () => requestAnimationFrame(() => setTimeout(() => {
        if (!stopped && mounted.isConnected) {
          mounted.querySelectorAll(pollers).forEach(source => source.setAttribute("data-section-wait", ""));
          mounted.dispatchEvent(new Event("abos:section-painted", {bubbles: true}));
        }
      }, 0));
      if (mounted.dataset.sectionOnce) Promise.all([scripts, behavior]).then(paint, () => {});
      else if (staticUrls(mounted?.dataset.sectionScripts).length) behavior.then(paint, paint);
      else paint();
    }
  }

  function parseSection(html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    return template.content.firstElementChild;
  }

  function hydrateSection(xhr, driver, redirect) {
    const previous = section();
    const next = xhr.status === 200 && !redirect ? parseSection(xhr.responseText) : null;
    if (!next?.hasAttribute("data-shell-section") || next.dataset.sectionScope !== scope) {
      fullPage(redirect || location.href, true);
      return;
    }
    // The fresh list restores live controls. The existing sidecar binder reads
    // the selected record separately, with its normal authorization checks.
    for (const detail of previous.querySelectorAll("details[data-section-shape][id]")) {
      next.querySelector(`#${CSS.escape(detail.id)}`)?.toggleAttribute("open", detail.open);
    }
    const focused = document.activeElement;
    const focusId = previous.contains(focused) ? focused.id : "";
    const headingFocused = previous.contains(focused) && focused.matches("h1");
    setDeadline(next.dataset.sectionTtl);
    previous.dispatchEvent(new Event("abos:section-unmount", {bubbles: true}));
    stopPollers();
    htmx.swap(outlet, next.outerHTML, {swapStyle: "innerHTML", settleDelay: 0});
    if (headingFocused) {
      const heading = section().querySelector("h1");
      heading.tabIndex = -1;
      heading.focus({preventScroll: true});
    } else if (focusId) {
      section().querySelector(`#${CSS.escape(focusId)}`)?.focus({preventScroll: true});
    }
    section().dispatchEvent(new CustomEvent("abos:section-mount", {
      bubbles: true, detail: {restoreDetailUrl: driver.dataset.detailUrl},
    }));
  }

  function navigate(url, fromHistory = false, entryKey = null) {
    if (Date.now() >= deadline) {
      fullPage(url.href, fromHistory);
      return;
    }
    const generation = ++epoch;
    htmx.trigger(outlet, "htmx:abort");
    pendingPage?.abort();
    const target = route(url);
    const currentKey = fromHistory ? entryKey : history.state?.abosSection;
    const displayedEntry = !currentKey || currentKey === active.key;
    if (target === active.route && route(location) === active.route && displayedEntry) return;

    const cached = fromHistory
      ? snapshots.get(entryKey)
      : [...snapshots.values()].reverse().find(value => value.route === target);
    const key = fromHistory ? entryKey ?? crypto.randomUUID() : null;
    if (cached?.route === target) {
      mount(parseSection(cached.html), url, key, cached);
      return;
    }

    const usesFragment = links.some(link => link.hasAttribute("data-section-link") && matchesRoute(link, url));
    if (!usesFragment) {
      // Read the normal signed-in page and mount its outlet in this document.
      const controller = new AbortController();
      pendingPage = controller;
      fetch(target, {signal: controller.signal, cache: "no-store", redirect: "error"}).then(async response => {
        if (!response.ok) throw new Error(target);
        const page = new DOMParser().parseFromString(await response.text(), "text/html");
        if (generation !== epoch) return;
        const main = page.querySelector(".app-signed-in > main#main");
        if (!main || main.dataset.shellScope !== scope) throw new Error(target);
        mount(main, url, key, null, page);
        const scripts = pageAssets(page).filter(node => node.matches("script[src]"))
          .flatMap(script => staticUrls(script.getAttribute("src")));
        await loadScriptsOnce(scripts, active);
      }).catch(() => {
        if (generation === epoch) fullPage(url.href, fromHistory);
      });
      return;
    }

    htmx.ajax("GET", target, {
      source: outlet,
      headers: {"X-ABOS-Section": "true", "HX-Current-URL": url.href},
      handler: (_, {xhr}) => {
        if (generation !== epoch) return;
        const redirect = xhr.getResponseHeader("HX-Redirect");
        const next = xhr.status === 200 && !redirect ? parseSection(xhr.responseText) : null;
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
    const link = event.target.closest("a[href]");
    if (!link || event.defaultPrevented || event.button !== 0 || event.altKey ||
        event.ctrlKey || event.metaKey || event.shiftKey || (link.target && link.target !== "_self") ||
        link.hasAttribute("download")) return;
    const sidebar = link.closest(".shell-navigation");
    const current = section();
    let url = new URL(link.href);
    if (!sidebar && !(current?.hasAttribute("data-section-query") && current.contains(link) &&
        url.pathname === location.pathname)) return;
    if (stopped || !enabled(url) || url.hash) {
      if (!url.hash || route(url) !== route(location) || url.origin !== location.origin) stop();
      return;
    }
    event.preventDefault();
    // A bare sidebar link resumes the latest held query. Explicit links and
    // history entries still navigate to their own exact route.
    if (sidebar && link.hasAttribute("data-section-query") && !url.search) {
      if (url.pathname === location.pathname) {
        url = new URL(location.href);
      } else {
        const last = [...snapshots.values()].reverse().find(value =>
          new URL(value.route, location.origin).pathname === url.pathname);
        if (last) url = new URL(last.route, location.origin);
      }
    }
    navigate(url);
  });
  document.addEventListener("submit", event => {
    const form = event.target;
    const current = section();
    if (stopped || event.defaultPrevented || !current?.hasAttribute("data-section-query") ||
        !current.contains(form) || form.method !== "get" || form.target) return;
    const url = new URL(form.action);
    if (!enabled(url) || url.pathname !== location.pathname || url.hash) return;
    url.search = new URLSearchParams(new FormData(form, event.submitter));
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

  document.addEventListener("htmx:beforeSend", ({detail: {elt, xhr}}) => {
    if (elt === outlet || !outlet.contains(elt)) return;
    sectionRequests.add(xhr);
    xhr.addEventListener("loadend", () => sectionRequests.delete(xhr), {once: true});
  });
  document.addEventListener("htmx:beforeOnLoad", event => {
    const {xhr, elt} = event.detail;
    if (elt === outlet || !section()?.contains(elt)) return;
    const redirect = xhr.getResponseHeader("HX-Redirect");
    if (elt.hasAttribute("data-section-hydrator")) {
      event.preventDefault();
      hydrateSection(xhr, elt, redirect);
      return;
    }
    if (redirect || xhr.status === 401 || (!legacy && [403, 404].includes(xhr.status)) ||
        (!legacy && xhr.status === 200 && elt.matches(pollers) && xhr.getResponseHeader("X-ABOS-Section-Scope") !== scope)) {
      event.preventDefault();
      fullPage(redirect || location.href, true);
    }
  });
  document.addEventListener("abos:section-forget", event => {
    const target = event.detail?.route || active.route;
    for (const [key, value] of [...snapshots]) if (value.route === target) drop(key);
  });
  document.addEventListener("DOMContentLoaded", () => {
    const current = section();
    if (!current || legacy) return;
    applySectionClass(current);
    ensureStyles(current);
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
