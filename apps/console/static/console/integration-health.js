(() => {
  if (document.documentElement.hasAttribute("data-integration-health-bound")) return;
  document.documentElement.setAttribute("data-integration-health-bound", "");
  function applyFilter(section, updateOptions = false) {
    const filter = section?.querySelector("#health-integration-filter");
    if (!filter) return;
    const cards = [...section.querySelectorAll("#capture-integrations .capture-card")];
    const selected = filter.value;
    if (updateOptions) {
      filter.replaceChildren(filter.options[0], ...cards.map(card =>
        new Option(card.querySelector("h2").textContent, card.id)));
      if (cards.some(card => card.id === selected)) filter.value = selected;
    }
    for (const card of cards) card.hidden = !!filter.value && card.id !== filter.value;
  }

  document.addEventListener("change", ({target}) => {
    if (target.id === "health-integration-filter") applyFilter(target.closest("[data-shell-section]"));
  });
  document.addEventListener("htmx:oobAfterSwap", ({detail}) => {
    if (detail.target.id === "capture-integrations") {
      applyFilter(detail.target.closest("[data-shell-section]"), true);
    }
  });
})();
