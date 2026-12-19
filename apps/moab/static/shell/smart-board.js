(() => {
  const toggle = document.getElementById("smart-board");
  if (!toggle) return;
  const status = document.getElementById("smart-board-status");
  const csrf = document.querySelector('meta[name="csrf-token"]').content;

  toggle.addEventListener("click", async () => {
    toggle.disabled = true;
    status.hidden = true;
    try {
      const response = await fetch(toggle.dataset.url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf },
        body: JSON.stringify({ values: { smart_board: toggle.getAttribute("aria-pressed") !== "true" } }),
      });
      if (!response.ok) throw new Error();
      const { preferences } = await response.json();
      toggle.setAttribute("aria-pressed", String(preferences.smart_board));
    } catch {
      status.hidden = false;
      status.textContent = "Could not save the Smart Board preference.";
    } finally {
      toggle.disabled = false;
    }
  });
})();
