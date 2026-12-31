// Shared presentation controls for dashboard and schema stages.
(function () {
  const EXPAND_PATH = "M8 3H5a2 2 0 0 0-2 2v3M21 8V5a2 2 0 0 0-2-2h-3M16 21h3a2 2 0 0 0 2-2v-3M3 16v3a2 2 0 0 0 2 2h3";

  function expandButton() {
    const button = document.createElement("button");
    button.className = "shell-dismiss board-expand";
    const label = "Present full screen";
    button.type = "button";
    button.setAttribute("aria-label", label);
    button.title = label;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    const shape = document.createElementNS("http://www.w3.org/2000/svg", "path");
    shape.setAttribute("d", EXPAND_PATH);
    svg.append(shape);
    button.append(svg);
    return button;
  }

  async function present(stage, onFallback) {
    try {
      if (stage.requestFullscreen) {
        await stage.requestFullscreen();
        return;
      }
    } catch {
      // A browser or embedding policy can deny fullscreen.
    }
    if (!stage.isConnected) return;
    stage.classList.add("board-stage-present");
    onFallback?.();
  }

  async function dismiss(stage) {
    stage.classList.remove("board-stage-present");
    if (document.fullscreenElement?.contains(stage)) {
      try {
        await document.exitFullscreen();
      } catch {
        // Browser fullscreen can also be dismissed with Escape.
      }
    }
  }

  window.ABOSPresentation = { expandButton, present, dismiss };

  const boundStages = new WeakSet();
  function bindSchemaStages() {
    for (const stage of document.querySelectorAll("[data-schema-stage]")) {
      const controls = stage.querySelector(".schema-stage-controls");
      if (boundStages.has(stage)) continue;
      boundStages.add(stage);
      const expand = controls.querySelector(".board-expand") || expandButton();
      const close = controls.querySelector(".schema-stage-close");
      controls.prepend(expand);
      controls.hidden = false;

      const presenting = () => document.fullscreenElement === stage ||
        stage.classList.contains("board-stage-present");
      expand.addEventListener("click", async () => {
        await present(stage);
        if (presenting()) close.focus();
      });
      const leave = async () => {
        await dismiss(stage);
        if (!presenting()) expand.focus();
      };
      close.addEventListener("click", leave);
      stage.addEventListener("fullscreenchange", () => {
        if (!presenting()) expand.focus();
      });
      stage.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && stage.classList.contains("board-stage-present")) {
          event.preventDefault();
          leave();
        }
        if (event.key === "Tab" && presenting()) {
          event.preventDefault();
          const diagram = stage.querySelector(".schema-diagram");
          (document.activeElement === close ? diagram : close).focus();
        }
      });
    }
  }

  bindSchemaStages();
  document.addEventListener("htmx:afterSwap", bindSchemaStages);
})();
