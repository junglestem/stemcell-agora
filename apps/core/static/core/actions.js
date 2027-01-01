(() => {
  const undoSelector = ".abos-undo-toast";
  const undoTimers = new WeakSet();

  function armUndo(toast) {
    if (undoTimers.has(toast)) return;
    undoTimers.add(toast);
    window.setTimeout(() => toast.remove(), 3000);
  }

  document.querySelectorAll(undoSelector).forEach(armUndo);
  // Fragment swaps and sidecar saves can insert or move a toast after page load.
  new MutationObserver((mutations) => {
    for (const mutation of mutations) {
      for (const node of mutation.addedNodes) {
        if (!(node instanceof Element)) continue;
        if (node.matches(undoSelector)) armUndo(node);
        node.querySelectorAll(undoSelector).forEach(armUndo);
      }
    }
  }).observe(document.body, { childList: true, subtree: true });

  document.addEventListener("click", (event) => {
    for (const toast of document.querySelectorAll(undoSelector)) {
      if (!toast.contains(event.target)) toast.remove();
    }
  }, true);

  const dialog = document.getElementById("abos-delete-dialog");
  const confirmed = new WeakSet();

  document.addEventListener("click", (event) => {
    const button = event.target.closest?.("[data-delete-name], [data-state-name]");
    if (!button || confirmed.has(button)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (dialog.open) return;

    const { deleteName: name, deleteKind: kind, deleteConsequence: consequence } = button.dataset;
    const { stateName, stateConsequence } = button.dataset;
    const verb = stateName ? "Deactivate" : "Delete";
    dialog.querySelector("h2").textContent = `${verb} ${stateName || name}?`;
    dialog.querySelector("p").textContent = stateConsequence || consequence || `This deletes ${name} and all its data. This cannot be undone.`;
    dialog.querySelector('[value="delete"]').textContent = stateName ? verb : `Delete ${kind}`;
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

  window.abosUndo = (statement, restore, parent = document.body) => {
    document.querySelector(".abos-undo-toast[data-client-undo]")?.remove();
    const toast = document.createElement("div");
    toast.dataset.clientUndo = "";
    toast.className = "abos-undo-toast";
    const status = document.createElement("span");
    status.setAttribute("role", "status");
    const undo = document.createElement("button");
    undo.type = "button";
    undo.textContent = "Undo";
    toast.append(status, undo);
    parent.append(toast);
    if (parent instanceof HTMLDialogElement) {
      parent.addEventListener("close", () => {
        if (toast.isConnected) document.body.append(toast);
      }, { once: true });
    }
    status.textContent = statement;
    undo.addEventListener("click", async () => {
      undo.disabled = true;
      try {
        await restore();
        toast.remove();
      } catch {
        status.textContent = "Could not undo the removal.";
        undo.disabled = false;
      }
    });
  };
})();
