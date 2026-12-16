// Kiosk mode (#57): the browser side of the global kiosk flag. The flag is server-side state (a stored setting, default off), so this script
// only mirrors it, in three places, whichever of them the page has:
//   - the LOGIN screen (#kiosk-slot): the eye button (with its "See the demo." hint above it), lower-left, exists only while the flag is on. The page loads with it or without it as the
//     server drew it, and an open page follows the flag with no reload: it re-reads GET /kiosk/state when the tab regains focus and every
//     POLL_MS, drawing the button when the flag turns on and removing it when it turns off. Typed credentials are never touched.
//   - the KIOSK board (#kiosk-exit-form): when the flag turns off, the session is over and the page goes to the login screen.
//   - the admin's profile-menu row (#kiosk-item): the eye, outline/muted off, filled/accent on. A click flips the one global flag
//     (POST /kiosk, admins only; the server refuses anyone else) and the icon follows the server's answer, not the click.
// Entering the kiosk is a plain form POST to /kiosk/enter; the server decides, so nothing here can open a kiosk session by itself.
// Party Mode (#338): the modem plays when the eye is clicked, but the click ends this page, so the sound plays on the board's landing, the way a login's does. What is decided here is only
// whether it should: the form carries party=1 when this browser's own Party Mode is on (window.MoabParty.cached(), sound.js: this page has no account, so the browser's last choice is all there is).
(function () {
  const $ = (id) => document.getElementById(id);
  const slot = $("kiosk-slot"), exit = $("kiosk-exit-form"), item = $("kiosk-item"), status = $("status");
  if (!slot && !exit && !item) return;  // nothing on this page follows the kiosk flag
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const stateUrl = ((slot || exit || item).dataset || {}).stateUrl || "/kiosk/state";
  // The first render is the server's: the row arrives with aria-checked drawn from the stored flag, so that attribute (not a DOM property, which
  // aria-checked is not) is where the starting state is read. Starting from false instead would repaint the row off on every fresh load.
  let on = item ? item.getAttribute("aria-checked") === "true" : Boolean(slot && $("kiosk-enter-form"));

  const say = (message, tone) => { if (status) { status.textContent = message || ""; status.className = "status " + (tone || ""); } };

  // The eye: the same Feather-style single-stroke glyph the profile menu uses, in currentColor.
  const EYE = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/></svg>';
  const LABEL = "Kiosk mode: read-only public view, no sign-in";
  const HINT = "See the demo.";  // the quiet label above the eye; it lives in the same form as the button, so it is drawn and removed with it

  function drawButton() {
    if ($("kiosk-enter-form")) return;
    const form = document.createElement("form");
    form.id = "kiosk-enter-form"; form.method = "post"; form.action = slot.dataset.enterUrl || "/kiosk/enter";
    const token = document.createElement("input");
    token.type = "hidden"; token.name = "csrfmiddlewaretoken"; token.value = csrf;
    const button = document.createElement("button");
    button.type = "submit"; button.id = "kiosk-enter"; button.className = "kiosk-enter";
    button.setAttribute("aria-label", "Enter kiosk mode: read-only public view, no sign-in"); button.title = LABEL;
    button.innerHTML = EYE;
    const hint = document.createElement("span");
    hint.id = "kiosk-hint"; hint.className = "kiosk-hint"; hint.textContent = HINT;
    form.appendChild(token); form.appendChild(hint); form.appendChild(button);
    slot.appendChild(form);
  }

  function render() {
    if (item) item.setAttribute("aria-checked", String(on));
  }

  function follow(enabled) {
    if (slot) {
      const form = $("kiosk-enter-form");
      if (enabled) drawButton(); else if (form) form.remove();
    }
    if (exit && !enabled) window.location.assign(exit.dataset.loginUrl || "/login");  // the kiosk is switched off: the session ends here
    on = enabled;
    render();
  }

  const POLL_MS = 20000;
  async function refresh() {
    if (document.visibilityState === "hidden") return;
    let response = null;
    try { response = await fetch(stateUrl, { cache: "no-store" }); } catch (e) { return; }  // offline: keep what we have
    const data = response && response.ok ? await response.json().catch(() => null) : null;
    if (data && typeof data.enabled === "boolean") follow(data.enabled);
  }
  document.addEventListener("submit", (event) => {  // the eye's form, drawn by the server or by drawButton
    const form = event.target;
    if (!form || form.id !== "kiosk-enter-form") return;
    let field = form.querySelector('input[name="party"]');
    if (!field) { field = document.createElement("input"); field.type = "hidden"; field.name = "party"; form.appendChild(field); }
    field.value = window.MoabParty && window.MoabParty.cached() === true ? "1" : "";
  });

  setInterval(refresh, POLL_MS);
  document.addEventListener("visibilitychange", refresh);
  window.addEventListener("focus", refresh);

  if (item) {
    item.addEventListener("click", async () => {
      let result = null;
      try {
        const response = await fetch(item.dataset.url, { method: "POST", headers: { "Content-Type": "application/json", "X-CSRFToken": csrf }, body: JSON.stringify({ enabled: !on }) });
        result = { ok: response.ok, data: await response.json().catch(() => ({})) };
      } catch (e) { /* offline or aborted */ }
      if (!result || !result.ok || typeof result.data.enabled !== "boolean") { say((result && result.data.error) || "Could not change kiosk mode.", "bad"); return; }
      follow(result.data.enabled);
      say("");  // success is silent; this only clears an earlier error
    });
  }
  render();
})();
