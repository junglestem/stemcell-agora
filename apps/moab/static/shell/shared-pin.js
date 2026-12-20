(function () {
  const data = document.getElementById("shared-data");
  const canvas = document.getElementById("shared-canvas");

  function draw() {
    const payload = JSON.parse(document.getElementById("shared-board-data").textContent);
    if (!window.MoabCanvas.adopt(canvas, payload)) {
      window.MoabCanvas.mount(canvas, payload, {});
    }
  }

  data.addEventListener("htmx:afterSwap", draw);
  data.addEventListener("htmx:beforeSwap", (event) => {
    if (event.detail.xhr.status !== 404) return;
    window.MoabCanvas.unmount(canvas);
    const message = document.createElement("p");
    message.textContent = "This shared view is unavailable.";
    data.replaceWith(message);
  });
  draw();
})();
