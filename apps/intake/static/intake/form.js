/* Copy control and HTMX acknowledgement for the intake form.
   The signed-in shell script returns before this page has a search frame, and the
   pin copy handler is not global, so this ports that same clipboard result. */
(function () {
  function inForm(elt) {
    // Segment links sit above the form and save through the same mutation path.
    return elt && elt.closest && (
      elt.closest("#intake-form") || elt.form?.id === "intake-form" || elt.closest(".intake-progress")
    );
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy-share]");
    if (!button) return;
    var scope = button.closest("#intake-issued") || button.parentElement;
    var input = scope.querySelector("input[readonly]");
    var destination = scope.querySelector("[data-copy-value]");
    var status = scope.querySelector("[role=status]");
    var text = destination ? destination.textContent : (input ? input.value : "");
    if (!text || !navigator.clipboard) {
      if (status) status.textContent = "Could not copy the link.";
      return;
    }
    navigator.clipboard.writeText(text).then(function () {
      if (status) status.textContent = "Link copied.";
    }, function () {
      if (status) status.textContent = "Could not copy the link.";
    });
  });

  const upload = document.getElementById("intake-upload");
  if (upload) {
    const drop = document.getElementById("upload-drop");
    const choose = document.getElementById("upload-choose");
    const input = document.getElementById("upload-input");
    choose.addEventListener("click", () => input.click());
    drop.addEventListener("keydown", (event) => {
      if (event.target === drop && ["Enter", " "].includes(event.key)) {
        event.preventDefault();
        input.click();
      }
    });
    input.addEventListener("change", () => {
      if (input.files.length) upload.requestSubmit();
    });
    drop.addEventListener("dragover", (event) => {
      event.preventDefault();
      drop.classList.add("over");
    });
    drop.addEventListener("dragleave", () => drop.classList.remove("over"));
    drop.addEventListener("drop", (event) => {
      event.preventDefault();
      drop.classList.remove("over");
      const file = event.dataTransfer.files[0];
      if (!file) return;
      const selection = new DataTransfer();
      selection.items.add(file);
      input.files = selection.files;
      upload.requestSubmit();
    });
  }

  document.body.addEventListener("htmx:configRequest", function (event) {
    var elt = event.detail.elt;
    if (!elt || !elt.hasAttribute || !elt.hasAttribute("data-mutate")) return;
    var id = elt.getAttribute("data-pending");
    if (!id) {
      id = (window.crypto && crypto.randomUUID) ? crypto.randomUUID() : String(Date.now());
      elt.setAttribute("data-pending", id);
    }
    var slot = document.getElementById("mutation-id");
    if (slot) slot.value = id;
    event.detail.parameters.mutation_id = id;
  });

  document.body.addEventListener("htmx:beforeRequest", function (event) {
    if (!inForm(event.detail.elt)) return;
    var status = document.getElementById("intake-status");
    if (status) status.textContent = "Saving…";
    var pending = Number(document.documentElement.getAttribute("data-intake-pending") || "0") + 1;
    document.documentElement.setAttribute("data-intake-pending", String(pending));
  });

  document.body.addEventListener("htmx:beforeSwap", function (event) {
    var status = event.detail.xhr && event.detail.xhr.status;
    if (status === 400 || status === 409 || status === 413 || status === 429) event.detail.shouldSwap = true;
  });

  // Autosave replaces the progress root. A segment click queued on #intake-form
  // is dropped once that link leaves the document, so keep the link node and
  // copy the saved classes onto it before HTMX preserves it.
  document.body.addEventListener("htmx:oobBeforeSwap", function (event) {
    var detail = event.detail || {};
    var target = detail.target;
    var fragment = detail.fragment;
    if (!target || !fragment || !target.classList || !target.classList.contains("intake-progress")) return;
    if (!fragment.querySelectorAll) return;
    var incoming = fragment.querySelectorAll("a.intake-progress-segment[id]");
    for (var i = 0; i < incoming.length; i++) {
      var next = incoming[i];
      var current = document.getElementById(next.id);
      if (!current || current === next) continue;
      current.className = next.className;
      if (next.hasAttribute("aria-current")) {
        current.setAttribute("aria-current", next.getAttribute("aria-current"));
      } else {
        current.removeAttribute("aria-current");
      }
    }
  });

  document.body.addEventListener("htmx:afterRequest", function (event) {
    var elt = event.detail.elt;
    if (!inForm(elt)) return;
    var pending = Number(document.documentElement.getAttribute("data-intake-pending") || "0");
    document.documentElement.setAttribute("data-intake-pending", String(Math.max(0, pending - 1)));
    if (event.detail.successful) {
      if (elt.hasAttribute("data-mutate")) elt.removeAttribute("data-pending");
    } else {
      document.documentElement.setAttribute("data-intake-failed", "1");
    }
    var target = event.detail.target;
    if (target && target.id === "intake-status") return;
    var focus = document.querySelector("[data-intake-focus]");
    if (focus && focus.focus) focus.focus();
  });

  document.body.addEventListener("htmx:beforeOnLoad", function (event) {
    if (inForm(event.detail.elt) && event.detail.xhr.getResponseHeader("HX-Redirect")) {
      // Navigation saved the current page after the queued field requests.
      document.documentElement.removeAttribute("data-intake-pending");
      document.documentElement.removeAttribute("data-intake-failed");
    }
  });

  window.addEventListener("beforeunload", function (event) {
    var pending = Number(document.documentElement.getAttribute("data-intake-pending") || "0");
    if (pending > 0 || document.documentElement.hasAttribute("data-intake-failed")) {
      event.preventDefault();
      event.returnValue = "";
    }
  });
})();
