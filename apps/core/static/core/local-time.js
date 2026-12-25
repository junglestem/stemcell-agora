// Shared viewer-local formatting for server markup and client-rendered values.
(function () {
  const calendar = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });
  const clock = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/;
  const timestamp = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/;

  function format(value) {
    const isDate = dateOnly.test(value);
    if (!isDate && !timestamp.test(value)) return value;
    const instant = new Date(value.replace(" ", "T"));
    return Number.isNaN(instant.getTime()) ? value : (isDate ? calendar : clock).format(instant);
  }

  function localize(root) {
    const selector = "time[data-local], option[data-local], [data-local-title]";
    const elements = [...root.querySelectorAll(selector)];
    if (root.matches?.(selector)) elements.unshift(root);
    for (const el of elements) {
      const value = el.getAttribute("datetime") ?? el.dataset.local ?? el.dataset.localTitle;
      const text = format(value);
      if (text === value) continue;
      if (el.hasAttribute("data-local-title")) {
        el.title += " · " + el.dataset.localTitleLabel + " " + text;
        el.removeAttribute("data-local-title");
      } else if (el.tagName === "OPTION") el.textContent = el.textContent.replace(el.dataset.localFallback, text);
      else el.textContent = text;
      el.removeAttribute("data-local");
      el.setAttribute("data-localized", "");
    }
  }

  window.ABOSLocalTime = { format, localize };
  document.addEventListener("DOMContentLoaded", () => localize(document));
  document.addEventListener("htmx:afterSwap", event => localize(event.target));
  document.addEventListener("htmx:oobAfterSwap", event => localize(event.detail.target));
})();
