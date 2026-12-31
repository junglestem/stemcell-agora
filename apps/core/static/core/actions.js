(() => {
  const dialog = document.getElementById("abos-delete-dialog");
  const confirmed = new WeakSet();

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-delete-name]");
    if (!button || confirmed.has(button)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (dialog.open) return;

    const { deleteName: name, deleteKind: kind, deleteConsequence: consequence } = button.dataset;
    dialog.querySelector("h2").textContent = `Delete ${name}?`;
    dialog.querySelector("p").textContent = consequence || `This deletes ${name} and all its data. This cannot be undone.`;
    dialog.querySelector('[value="delete"]').textContent = `Delete ${kind}`;
    dialog.returnValue = "cancel";
    dialog.showModal();
    dialog.addEventListener("close", () => {
      if (dialog.returnValue !== "delete" || !button.isConnected) return;
      confirmed.add(button);
      try {
        button.click();
      } finally {
        confirmed.delete(button);
      }
    }, { once: true });
  }, true);
})();
