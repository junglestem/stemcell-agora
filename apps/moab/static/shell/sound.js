// Party Mode (#338): Moab's one switch for its playful layer, and the ONE lookup every sound asks. It replaced the #314 master and per-effect switches: there is nothing else to configure.
//   window.MoabParty                       the mode itself. on(), set(next) (the user's choice: it writes through to the server), onChange(fn) (called with the new value whenever it changes, however it came to
//                                          change: the menu, or the server's value adopted on load), cached() (this browser's last seen state, true/false/null: what the sign-in page reads), stored() and adopt(value) (preferences.js's adapter).
//   window.MoabSound.enabled()             true while Party Mode is on. Every playback site asks it each time it is about to play, so a change takes effect immediately. Nothing plays while it is false.
//   window.MoabSound.play(url, volume)     a one-shot clip, gated by enabled(). Silent (never an error) when blocked, undecodable or the browser has no audio. Returns the Audio, or null.
//   window.MoabSound.playSwitch(url, vol) the rocker switch's own click (#467): plays whatever the mode is, because the click comes BEFORE the change (the mode flips a beat after the click ends). Only the Party Mode row asks it.
//   window.MoabSound.playLocked(url, vol)  the ONE exception (owner rule, #338): the door-lock clip of the locked games drawer plays only while the mode is OFF, because the mode is off.
// OFF is the default for everyone. On the signed-in board the state is that ACCOUNT's own: the server draws its saved `party` into <html data-party="on|off"> (off when it has none), and that is the only thing the
// initial state is read from, so one account's choice can never apply to, or be uploaded for, another account on the same browser. preferences.js adopts the server's value when it has one and never
// uploads a local one for Party Mode. localStorage ("moab-party": "on" | "off") is only a write-only cache of the last account state seen here, which the sign-in page (no account, no board) reads for the
// modem on the eye button. The public (kiosk) board keeps nothing: it starts OFF on every load and a visitor's choice lasts the page, so it is never inherited by the next visitor. The page root carries
// data-party (server-drawn for the first paint, kept here), which is what the chalkboard wallpaper and the locked-drawer look are drawn from.
//
// The Mental Break monitor's volume (#365) lives here too and is a different thing: it is the TV's one volume knob and it governs GAME AUDIO ONLY (bridge.js, inside the game page, reads it).
// window.MoabGameVolume: level() 0..10, muted(), gain() (what the game's audio is multiplied by: 0 while muted, else a squared curve of the level, so every step is audible), step(+1|-1), toggleMute().
// enabled() never reads it, so the drawer, the chalk, the modem, the clacks and the TV power clips are untouched by it. It sits UNDER Party Mode (a game is silent whenever the mode is off).
// Kept as {level, muted} in localStorage ("moab-game-volume") and, for a signed-in user, as the `game_volume` preference. Mute keeps the level, so unmute restores it. Default: 10, not muted.
(function () {
  const KEY = "moab-party", GAME_KEY = "moab-game-volume";
  const GAME_MAX = 10;
  const root = typeof document === "undefined" ? null : document.documentElement;
  const publicBoard = Boolean(typeof document !== "undefined" && document.body && document.body.classList && document.body.classList.contains("kiosk"));
  const drawn = root && root.getAttribute ? root.getAttribute("data-party") : null;  // present only on a signed-in page: that account's saved choice
  const account = !publicBoard && (drawn === "on" || drawn === "off");
  let on = account && drawn === "on";
  let stored = null;  // the account's value once the server's has been adopted (null: none known, so there is nothing for preferences.js to upload)
  let cache = null;  // this browser's last seen state, for the sign-in page's eye button only
  const listeners = [];
  const remember = (value) => {
    if (publicBoard) return;
    cache = value;
    try { localStorage.setItem(KEY, value ? "on" : "off"); } catch { /* applies for this page */ }
  };
  if (account) remember(on);  // the cache follows the signed-in account, never the other way round
  else if (!publicBoard) {
    try { const raw = localStorage.getItem(KEY); if (raw === "on" || raw === "off") cache = raw === "on"; } catch { /* storage unavailable: no cache */ }
  }
  const paint = () => { if (root && root.setAttribute) root.setAttribute("data-party", on ? "on" : "off"); };
  paint();

  function change(next) {
    const was = on;
    on = Boolean(next);
    paint();
    if (on !== was) for (const fn of listeners) { try { fn(on); } catch { /* one listener's trouble is not another's */ } }
  }

  let game = { level: GAME_MAX, muted: false }, gameStored = null;  // gameStored: the same pair once the user has pressed a button, else null
  const gameValue = (next) => {
    if (!next || typeof next !== "object" || Array.isArray(next)) return null;
    const level = Number(next.level);
    if (!Number.isInteger(level) || level < 0 || level > GAME_MAX || typeof next.muted !== "boolean") return null;
    return { level, muted: next.muted };
  };
  try {
    const raw = gameValue(JSON.parse(localStorage.getItem(GAME_KEY)));
    if (raw) { game = raw; gameStored = { ...raw }; }
  } catch { /* none or unreadable: full volume, not muted */ }

  function adoptGame(next) {
    const value = gameValue(next);
    if (!value) return;
    game = value;
    gameStored = { ...value };
    try { localStorage.setItem(GAME_KEY, JSON.stringify(game)); } catch { /* applies for this page */ }
  }
  function changeGame(next) {
    adoptGame(next);
    if (window.MoabPreferences) window.MoabPreferences.changed("game_volume", { ...game });
    return { ...game };
  }

  function adopt(next) {
    stored = Boolean(next);
    remember(stored);
    change(stored);
  }

  window.MoabParty = {
    on: () => on,
    cached: () => cache,
    stored: () => stored,
    adopt,
    onChange(fn) { listeners.push(fn); },
    set(next) {
      adopt(next);
      if (window.MoabPreferences) window.MoabPreferences.changed("party", on);
    },
  };

  function start(url, volume) {
    if (!url || typeof window.Audio !== "function") return null;
    try {
      const clip = new window.Audio(url);
      clip.volume = Number.isFinite(volume) ? volume : 1;
      Promise.resolve(clip.play()).catch(() => {});  // blocked or undecodable: silent, never an error
      return clip;
    } catch { return null; }
  }

  window.MoabSound = {
    enabled: () => on,
    play: (url, volume) => (on ? start(url, volume) : null),
    playSwitch: (url, volume) => start(url, volume),
    playLocked: (url, volume) => (on ? null : start(url, volume)),
  };
  // The Mental Break monitor's volume (#365): the `game_volume` preference's adapter is this object itself (`stored`, `adopt`), the same shape as the others.
  window.MoabGameVolume = {
    max: GAME_MAX,
    level: () => game.level,
    muted: () => game.muted,
    gain: () => (game.muted ? 0 : (game.level / GAME_MAX) ** 2),
    // A volume button while muted unmutes first (a TV's rule), then steps from the level that was remembered.
    step: (delta) => changeGame({ level: Math.min(GAME_MAX, Math.max(0, game.level + (delta > 0 ? 1 : -1))), muted: false }),
    // Mute remembers the level; unmute restores exactly that level (#365), a level of 0 included: it comes back at 0, still silent, and the stored level is never changed by a mute or an unmute.
    toggleMute: () => changeGame({ level: game.level, muted: !game.muted }),
    stored: () => (gameStored ? { ...gameStored } : null),
    adopt: adoptGame,
  };
})();
