// jungleGYM (#381): the leaderboard panel on the LEFT, slaved to the games drawer (mentalbreak.js). It has no tab and no handle and never opens on its own: the only thing that moves it is the
// games drawer's `mb:drawer` event ({detail:{open}}, fired on #mb whenever the drawer really opens or closes, which includes Escape and the tab, and never a pull that was locked or refused).
// The linkage is mechanical: the drawer starts its motion first, and LAG ms later (data-lag, 250) the panel follows, on open and on close, with the SAME drawer clip at the same 1.5x rate
// (data-rate) delayed by the same lag, so picture and sound land together. The sound follows Party Mode exactly as the drawer's does (window.MoabSound.enabled(), #338).
// The window's WIDTH is the whole motion, as for the Documents drawer (the .mb-left rules in shell.css): closed it is 0 (there is no tab), open it is the panel.
// Content: the current board of THIS deployment (apps/leaderboard, GET /arcade/top): per game, its cartridge art and name with the top three (tag or initials, score). Only games with a
// recorded score are shown (owner ruling on #381): the server sends only those and every other game's section stays hidden, so there is no empty state. The data is fetched when the drawer
// opens (during the lag) so it is there when the panel lands. Names are set with textContent only.
// The gamer tag field (#402) is at the bottom of this panel; its behaviour is in mentalbreak.js, which calls JungleGym.layout() when the status line under it changes the panel's height.
// window.JungleGym (read-only; for tests): open() tells whether the panel is out.
(function () {
  const games = document.getElementById("mb");
  const root = document.getElementById("arcade");
  if (!games || !root) return;
  const clip = document.getElementById("arcade-clip"), panel = document.getElementById("arcade-panel");
  const LAG = Number(root.dataset.lag) || 250;
  const RATE = Number(root.dataset.rate) || 1;
  const VOLUME = 0.5;  // the drawer clips' volume (mentalbreak.js, selector.js)
  let open = false, timer = null, fetchId = 0;

  function loadClip(url) {
    if (!url || typeof window.Audio !== "function") return null;
    try {
      const audio = new window.Audio(url);
      audio.preload = "auto"; audio.volume = VOLUME; audio.playbackRate = RATE;
      if (typeof audio.load === "function") audio.load();
      return audio;
    } catch { return null; }
  }
  const clips = { open: loadClip(root.dataset.soundOpen), close: loadClip(root.dataset.soundClose) };
  function play(which) {
    const audio = clips[which];
    if (!audio || (window.MoabSound && !window.MoabSound.enabled())) return;
    try {
      audio.currentTime = 0; audio.playbackRate = RATE;
      const started = audio.play();
      if (started && typeof started.catch === "function") started.catch(() => {});
    } catch { /* silent */ }
  }

  function layout() {
    const twin = document.getElementById("mb-panel");  // the games panel's height sets this one's (as the Documents drawer's does), so the two stay level
    panel.style.minHeight = twin ? twin.offsetHeight + "px" : "";
    if (window.MoabPanelBar) window.MoabPanelBar.settle(panel);  // #404: no scrollbar where there was none, so the panel's width (and its height) are the ones it always had
    clip.style.width = (open ? panel.offsetWidth : 0) + "px";
    clip.style.height = panel.offsetHeight + ((typeof getComputedStyle === "function" ? parseFloat(getComputedStyle(panel).marginTop) : 0) || 0) + "px";  // #404: the panel hangs below the layer's top (its margin) and is that much shorter: the bottom is unchanged
  }
  function move(next) {  // the linkage engages: the panel follows the drawer
    timer = null;
    if (next === open) return;  // a quick open-then-close inside the lag: nothing moved, so nothing sounds
    open = next;
    root.dataset.open = String(open);
    if (open) panel.removeAttribute("inert"); else panel.setAttribute("inert", "");
    play(open ? "open" : "close");
    layout();
  }

  function render(data) {
    const byGame = new Map(((data && data.games) || []).map((g) => [g.game, g.rows || []]));
    for (const section of root.querySelectorAll(".jg-game")) {
      const rows = byGame.get(section.dataset.game) || [];
      section.hidden = rows.length === 0;  // no scores, no section: no empty state, no placeholder
      const list = section.querySelector(".jg-rows");
      list.replaceChildren();
      for (const row of rows) {
        const li = document.createElement("li");
        li.className = "jg-row" + (row.mine ? " mine" : "");
        if (row.mine) li.setAttribute("aria-current", "true");
        for (const [cls, text] of [["rk", String(row.rank)], ["nm", row.name], ["sc", Number(row.score).toLocaleString("en-US")]]) {
          const span = document.createElement("span");
          span.className = cls;
          span.textContent = text;
          li.appendChild(span);
        }
        list.appendChild(li);
      }
    }
    layout();
  }
  async function refresh() {
    const mine = ++fetchId;
    try {
      const response = await fetch(root.dataset.topUrl, { credentials: "same-origin", headers: { Accept: "application/json" } });
      const data = response.ok ? await response.json() : null;
      if (mine === fetchId) render(data);
    } catch { if (mine === fetchId) render(null); }  // a failed read shows the title and nothing else
  }

  games.addEventListener("mb:drawer", (event) => {
    const next = Boolean(event.detail && event.detail.open);
    if (timer !== null) clearTimeout(timer);
    if (next) refresh();  // read the board during the lag, so it is there when the panel lands
    timer = setTimeout(() => move(next), LAG);
  });
  window.addEventListener("resize", layout);
  const twin = document.getElementById("mb-panel");
  if (twin && typeof window.ResizeObserver === "function") new window.ResizeObserver(layout).observe(twin);
  layout();
  window.JungleGym = { open: () => open, layout };  // layout: mentalbreak.js re-measures the panel when the gamer tag's status line (pinned at its bottom, #402) appears or clears
})();
