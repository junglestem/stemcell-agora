// Viewer-local display of UTC instants. The server stores and emits UTC only: `{% utc_time value %}` renders
// <time datetime="2026-12-07T14:30:00Z" data-local>2026-12-07 14:30 UTC</time>. This rewrites each such element's text
// into the viewer's own zone (the browser's), keeps the UTC instant in datetime=, and puts the UTC reading in the title.
// Runs on load and after every HTMX swap, so fragments swapped in later are converted too.
(function () {
  const format = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

  function localize(root) {
    root.querySelectorAll("time[data-local]").forEach(function (el) {
      const instant = new Date(el.getAttribute("datetime"));
      if (Number.isNaN(instant.getTime())) return; // leave the UTC fallback text in place
      if (!el.title) el.title = el.textContent; // the UTC reading, on hover
      el.textContent = format.format(instant);
      el.removeAttribute("data-local");
      el.setAttribute("data-localized", "");
    });
  }

  document.addEventListener("DOMContentLoaded", function () { localize(document); });
  document.addEventListener("htmx:afterSwap", function (event) { localize(event.target); });
})();
