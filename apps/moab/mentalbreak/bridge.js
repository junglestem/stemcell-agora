// Mental Break game bridge (#333). Every game page loads this FIRST, before the game's own scripts. A game runs in an iframe on the CRT monitor overlay (mentalbreak.js);
// the iframe is same-origin static files, so the page and the game can see each other and nothing here touches the network. The bridge does three jobs for a game that was written
// to run on its own page:
//   - Escape: the keydown is taken at the window's capture phase (a game's own Escape, such as a pause menu, never sees it) and sent up as {mb: "escape"}: the monitor powers off.
//   - sound: Party Mode (window.MoabSound.enabled(), read from the parent page) gates every sound the game makes, however it makes it: HTMLMediaElement
//     playback is muted while the master is off, and everything a WebAudio context sends to its destination goes through one master gain that is 0 while it is off. A change takes
//     effect within a quarter of a second, with the game running. Standing alone (no parent page) the game is simply on.
//     The monitor's volume buttons (#365, window.parent.MoabGameVolume) scale the same two paths: HTMLMediaElement.volume (the game's own volume, kept and multiplied) and the master
//     gain. A button press tells the page to re-apply at once (window.MentalBreak.applySound). This is the game's audio only: the bridge is the only reader of the knob.
//   - score: window.MentalBreak.score(n) tells the monitor the player's current score; the shelf keeps the best, in this browser (localStorage). The game page itself sends nothing anywhere.
//   - over: window.MentalBreak.over(n, result) tells the monitor a game just FINISHED, with its final score (and "win" or "loss" where the game has one). It is the only thing a
//     game ever reports to the leaderboard (#363): the final score and the result, never moves or state. The monitor (mentalbreak.js) is what posts it, signed in or as arcade initials; a game
//     calls this once per finished game and never waits on an answer.
// The game's focus: the page takes keyboard focus on load and on any click, so the game, never the composer, gets the keys.
(function () {
  var host = window.parent !== window ? window.parent : null;
  function post(message) { try { if (host) host.postMessage(message, location.origin); } catch (e) { /* no monitor to tell */ } }
  function soundOn() {
    try { return !(host && host.MoabSound && host.MoabSound.enabled() === false); } catch (e) { return true; }
  }
  function knob() {  // the monitor's volume knob (0..1): 1 when there is none (standing alone, or an older page)
    try { var g = host && host.MoabGameVolume && host.MoabGameVolume.gain(); return typeof g === "number" && g >= 0 && g <= 1 ? g : 1; } catch (e) { return 1; }
  }

  window.addEventListener("keydown", function (event) {
    if (event.key !== "Escape") return;
    event.preventDefault();
    event.stopImmediatePropagation();
    post({ mb: "escape" });
  }, true);

  var tracked = new Set(), masters = [];
  var rawMuted = window.HTMLMediaElement ? Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "muted") : null;
  var rawVolume = window.HTMLMediaElement ? Object.getOwnPropertyDescriptor(HTMLMediaElement.prototype, "volume") : null;
  function applySound() {
    var on = soundOn(), level = knob();
    tracked.forEach(function (media) {
      rawMuted.set.call(media, !on || media.mbOwnMute === true);
      rawVolume.set.call(media, Math.min(1, Math.max(0, media.mbOwnVolume * level)));
    });
    masters.forEach(function (gain) { gain.gain.value = on ? level : 0; });
  }

  if (window.HTMLMediaElement) {
    var realPlay = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = function () {
      if (!tracked.has(this)) {
        tracked.add(this);
        var element = this;
        element.mbOwnMute = element.muted;  // the game's own mute (a preload plays muted; the game's mute switch): kept, the master only ever adds to it
        element.mbOwnVolume = rawVolume.get.call(element);  // the game's own volume: kept, the monitor's knob multiplies it
        Object.defineProperty(element, "volume", {
          configurable: true,
          get: function () { return element.mbOwnVolume; },
          set: function (value) { rawVolume.set.call(element, value); element.mbOwnVolume = rawVolume.get.call(element); rawVolume.set.call(element, element.mbOwnVolume * knob()); },  // the native setter validates (a bad value throws as it always did)
        });
        Object.defineProperty(element, "muted", {
          configurable: true,
          get: function () { return rawMuted.get.call(element); },
          set: function (value) { element.mbOwnMute = Boolean(value); rawMuted.set.call(element, Boolean(value) || !soundOn()); },
        });
      }
      if (!soundOn()) rawMuted.set.call(this, true);
      rawVolume.set.call(this, this.mbOwnVolume * knob());
      return realPlay.apply(this, arguments);
    };
  }

  if (window.AudioNode && window.AudioDestinationNode) {
    var realConnect = AudioNode.prototype.connect, byContext = new WeakMap();
    AudioNode.prototype.connect = function (destination) {
      if (destination instanceof AudioDestinationNode) {
        var context = destination.context, master = byContext.get(context);
        if (!master) {
          master = context.createGain();
          realConnect.call(master, destination);
          master.gain.value = soundOn() ? knob() : 0;
          byContext.set(context, master);
          masters.push(master);
        }
        if (this !== master) { realConnect.call(this, master); return destination; }
      }
      return realConnect.apply(this, arguments);
    };
  }
  setInterval(applySound, 250);

  window.MentalBreak = {
    applySound: applySound,
    score: function (n) { if (isFinite(n)) post({ mb: "score", n: Math.max(0, Math.floor(n)) }); },
    over: function (n, result) { if (isFinite(n)) post({ mb: "over", n: Math.max(0, Math.floor(n)), result: result === "win" || result === "loss" ? result : "" }); },
    escape: function () { post({ mb: "escape" }); },
  };

  function grab() { try { window.focus(); } catch (e) { /* not focusable */ } }
  window.addEventListener("pointerdown", grab, true);
  window.addEventListener("load", function () { grab(); post({ mb: "ready" }); });
})();
