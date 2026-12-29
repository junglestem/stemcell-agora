// One binding generation for Analytics scripts. Re-running a script aborts the
// previous generation's document listeners before it binds the section now on screen.
(function () {
  if (window.MoabBind) return;
  const controllers = new Map();

  function bind(name) {
    controllers.get(name)?.abort();
    const controller = new AbortController();
    controllers.set(name, controller);
    return controller.signal;
  }

  bind.release = function () {
    for (const controller of controllers.values()) controller.abort();
    controllers.clear();
  };

  window.MoabBind = bind;
  document.addEventListener("abos:section-release", (event) => {
    const section = event.target;
    if (!section?.querySelector?.("#ask")) return;
    for (const canvas of section.querySelectorAll(".canvas, .board-view, #board-view-canvas")) window.MoabCanvas?.unmount(canvas);
    document.body.classList.remove("board-open");
    bind.release();
  });
})();
