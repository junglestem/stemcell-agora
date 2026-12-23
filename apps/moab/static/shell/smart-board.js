(() => {
  const toggle = document.getElementById("smart-board");
  if (!toggle) return;
  const status = document.getElementById("smart-board-status");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;

  const opener = document.getElementById("edit-smart-board");
  let leaveEditor = () => {};
  if (opener) {
    const card = opener.closest("dialog");
    const options = document.getElementById("scope-options");
    const editor = document.getElementById("smart-board-policy");

    leaveEditor = () => {
      for (const request of [opener, ...editor.querySelectorAll("form")]) {
        window.htmx.trigger(request, "htmx:abort");
      }
      editor.hidden = true;
      editor.replaceChildren();
      options.hidden = false;
      // A disabled Edit policy control is not focusable. Back still returns focus when the board is on.
      if (card.open && !opener.disabled) opener.focus();
    };

    card.addEventListener("htmx:configRequest", event => {
      if (event.target !== opener && !editor.contains(event.target)) return;
      const keys = window.MoabSelection?.keys() || [];
      event.detail.parameters.context_source = keys.length === 1 ? keys[0] : "";
    });
    editor.addEventListener("htmx:beforeSwap", event => {
      if (event.target !== editor || !opener.disabled) return;
      event.detail.shouldSwap = false;
    });
    editor.addEventListener("htmx:afterSwap", event => {
      if (event.target !== editor || !card.open || !editor.hidden) return;
      if (opener.disabled) {
        editor.hidden = true;
        editor.replaceChildren();
        options.hidden = false;
        return;
      }
      options.hidden = true;
      editor.hidden = false;
      editor.querySelector("h3").focus({ preventScroll: true });
    });
    editor.addEventListener("click", event => {
      if (event.target.closest("[data-profile-retire]")) {
        editor.querySelector("#profile-retire-dialog").showModal();
        return;
      }
      if (event.target.closest("[data-policy-back]")) leaveEditor();
    });
    card.addEventListener("close", leaveEditor);
  }

  toggle.addEventListener("click", async () => {
    toggle.disabled = true;
    status.hidden = true;
    try {
      const response = await fetch(toggle.dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ values: { smart_board: toggle.getAttribute("aria-checked") !== "true" } }),
      });
      if (!response.ok) throw new Error();
      const { preferences } = await response.json();
      toggle.setAttribute("aria-checked", String(preferences.smart_board));
      if (opener) {
        opener.disabled = preferences.smart_board !== true;
        if (opener.disabled) leaveEditor();
      }
    } catch {
      status.hidden = false;
      status.textContent = "Could not save the Smart Board preference.";
    } finally {
      toggle.disabled = false;
    }
  });
})();
