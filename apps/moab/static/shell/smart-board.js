(() => {
  const toggle = document.getElementById("smart-board");
  if (!toggle) return;
  const status = document.getElementById("smart-board-status");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;

  const opener = document.getElementById("edit-smart-board");
  if (opener) {
    const card = opener.closest("dialog");
    const options = document.getElementById("scope-options");
    const editor = document.getElementById("smart-board-policy");

    function leaveEditor() {
      for (const request of [opener, ...editor.querySelectorAll("form")]) {
        window.htmx.trigger(request, "htmx:abort");
      }
      editor.hidden = true;
      editor.replaceChildren();
      options.hidden = false;
      if (card.open) opener.focus();
    }

    editor.addEventListener("htmx:afterSwap", event => {
      if (event.target !== editor || !card.open || !editor.hidden) return;
      options.hidden = true;
      editor.hidden = false;
      editor.querySelector("h3").focus({ preventScroll: true });
    });
    editor.addEventListener("click", event => {
      const binding = event.target.closest("[data-binding]");
      if (binding && editor.contains(binding)) {
        const form = binding.closest("form");
        const field = form && form.querySelector("[name=binding]");
        if (field) field.value = binding.dataset.binding;
        form?.querySelectorAll("[data-binding]").forEach(button => {
          button.setAttribute("aria-pressed", String(button === binding));
        });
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
    } catch {
      status.hidden = false;
      status.textContent = "Could not save the Smart Board preference.";
    } finally {
      toggle.disabled = false;
    }
  });
})();
