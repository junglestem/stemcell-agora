// Shared viewer-local formatting for server markup and client-rendered values.
(function () {
  const calendar = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeZone: "UTC" });
  const clock = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
  const preciseClock = new Intl.DateTimeFormat("en", {
    year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/;
  const timestamp = /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})?$/;

  function format(value, style) {
    const isDate = dateOnly.test(value);
    if (!isDate && !timestamp.test(value)) return value;
    const instant = new Date(value.replace(" ", "T"));
    if (Number.isNaN(instant.getTime())) return value;
    if (style === "iso-seconds" && !isDate) {
      const parts = Object.fromEntries(preciseClock.formatToParts(instant).map(({ type, value }) => [type, value]));
      return `${parts.year}-${parts.month}-${parts.day} ${parts.hour}:${parts.minute}:${parts.second}`;
    }
    return (isDate ? calendar : clock).format(instant);
  }

  function localize(root) {
    const selector = "time[data-local], option[data-local], [data-local-title]";
    const elements = [...root.querySelectorAll(selector)];
    if (root.matches?.(selector)) elements.unshift(root);
    for (const el of elements) {
      const value = el.getAttribute("datetime") ?? el.dataset.local ?? el.dataset.localTitle;
      const text = format(value, el.dataset.local);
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
