// Events panel (right bar): collapsed or expanded, remembered in localStorage and applied before first paint.
// Canopy's rule: the viewer's stored choice wins; with none, the panel starts collapsed on a tablet (narrow or touch) and open elsewhere,
// and tablets keep their own stored choice so a phone-sized visit never overwrites the desktop's. The state is html[data-rightbar]
// ("collapsed" or absent); base.css draws it. Expanding fires `rightbar:expand` on <body>, which the panel's hx-trigger listens for so
// the list is fresh when it opens. (Runs in <head>; the click handler is delegated, so it needs no DOMContentLoaded.)
(function () {
  const KEY = "layout.rightbar.collapsed";
  const root = document.documentElement;
  const tablet = matchMedia("(max-width: 1180px), (hover: none) and (max-width: 1366px)");
  const key = () => KEY + (tablet.matches ? ".tablet" : "");

  function sync(toggle) {
    const collapsed = root.dataset.rightbar === "collapsed";
    const button = toggle || document.getElementById("rb-toggle");
    if (button) {
      button.setAttribute("aria-expanded", String(!collapsed));
      button.title = collapsed ? "Show events" : "Hide events";
    }
  }

  function apply() {
    let collapsed = tablet.matches;
    try {
      const stored = localStorage.getItem(key());
      if (stored !== null) collapsed = stored === "true";
    } catch { /* storage unavailable: the responsive default */ }
    if (collapsed) root.dataset.rightbar = "collapsed"; else delete root.dataset.rightbar;
    sync();
  }

  apply();
  tablet.addEventListener("change", apply);
  document.addEventListener("DOMContentLoaded", () => sync());

  document.addEventListener("click", (event) => {
    const toggle = event.target.closest && event.target.closest("#rb-toggle");
    if (!toggle) return;
    const collapsed = root.dataset.rightbar !== "collapsed";
    if (collapsed) root.dataset.rightbar = "collapsed"; else delete root.dataset.rightbar;
    try { localStorage.setItem(key(), String(collapsed)); } catch { /* applies for this page */ }
    sync(toggle);
    if (!collapsed) document.body.dispatchEvent(new CustomEvent("rightbar:expand"));
  });
})();
