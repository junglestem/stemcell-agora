(() => {
  const catchUp = "abos:refocus";
  const sources = '[hx-trigger^="every "], [data-section-hydrator]';
  const focused = () => !document.hidden && document.hasFocus();
  let playing = focused();
  let sessionEnded = false;
  let pageActive = true;
  const requests = new Set();

  function automatic({elt, triggeringEvent}, options) {
    return elt.matches(sources) && (triggeringEvent?.type === catchUp ||
      (!triggeringEvent && !options.returnPromise));
  }

  function pause() {
    playing = false;
    for (const xhr of requests) xhr.abort();
    requests.clear();
  }

  function updateFocus() {
    if (!pageActive || sessionEnded || !focused()) {
      pause();
    } else if (!playing) {
      playing = true;
      for (const source of document.querySelectorAll(sources)) {
        if (!source.hasAttribute("data-section-wait")) window.htmx.trigger(source, catchUp);
      }
    }
  }

  document.addEventListener("abos:section-painted", ({target}) => {
    const hydrator = target.querySelector("[data-section-hydrator]");
    // The hydration response replaces the parked pollers along with the live controls.
    if (hydrator) {
      hydrator.removeAttribute("data-section-wait");
      if (playing && focused()) window.htmx.trigger(hydrator, catchUp);
      return;
    }
    for (const source of target.querySelectorAll("[data-section-wait]")) {
      source.removeAttribute("data-section-wait");
      if (playing && focused()) window.htmx.trigger(source, catchUp);
    }
  });

  // HTMX's every trigger has no DOM event. Explicit user events on the same
  // element still go through, and refocus bypasses the regular beat's filter.
  document.addEventListener("htmx:confirm", (event) => {
    if (automatic(event.detail, event.detail.etc) && (!playing || !focused() ||
        event.detail.elt.hasAttribute("data-section-wait"))) event.preventDefault();
  });
  document.addEventListener("htmx:beforeSend", ({detail}) => {
    if (!automatic(detail.requestConfig, detail.etc)) return;
    requests.add(detail.xhr);
    detail.xhr.addEventListener("loadend", () => requests.delete(detail.xhr), {once: true});
  });
  document.addEventListener("htmx:beforeOnLoad", (event) => {
    const {xhr, requestConfig, etc} = event.detail;
    if (!automatic(requestConfig, etc)) return;
    if (requestConfig.triggeringEvent?.type === catchUp && xhr.getResponseHeader("HX-Refresh") === "true") {
      event.preventDefault();
    }
    // Stop all fragment polling before HTMX follows the expired-session login redirect.
    if (xhr.status === 401 || xhr.getResponseHeader("HX-Redirect")) {
      sessionEnded = true;
      requests.delete(xhr);
      pause();
    }
  });

  window.addEventListener("blur", pause);
  window.addEventListener("focus", updateFocus);
  document.addEventListener("visibilitychange", updateFocus);
  window.addEventListener("pagehide", () => {
    pageActive = false;
    pause();
  });
  window.addEventListener("pageshow", (event) => {
    pageActive = true;
    if (event.persisted) updateFocus();
  });
})();
