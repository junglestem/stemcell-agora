// A second edit while a save is in flight waits on the shared queue. htmx
// reads the form when that request starts, which is after the first response
// has already swapped. Those swaps put the submitted value back into both
// capture dropdowns and the beat field, so the queued post would repeat it.
// Snapshot the edit as it happens, send that snapshot, and keep it across the
// swap. An edit that matches what this control already submitted is the
// server's confirmation or its refusal, so that response still replaces it.
// queue:last keeps only the newest waiting edit; an older one was dropped.
(function () {
    if (document.documentElement.dataset.healthCaptureQueue) return;
    document.documentElement.dataset.healthCaptureQueue = "1";

    const pending = new Map();
    const submitted = new Map();
    let queuedId = "";

    function controlId(elt) {
        if (!elt || !elt.id) return "";
        if (elt.id === "system-beat-seconds") return elt.id;
        if (elt.id.indexOf("capture-mode-") === 0 || elt.id.indexOf("capture-hold-") === 0) return elt.id;
        return "";
    }

    function requestControl(elt) {
        if (!elt) return "";
        if (elt.id === "system-beat-form") return "system-beat-seconds";
        return controlId(elt);
    }

    function parameterName(id) {
        if (id === "system-beat-seconds") return "system_beat_seconds";
        if (id.indexOf("capture-mode-") === 0) return "capture_mode";
        if (id.indexOf("capture-hold-") === 0) return "capture_hold";
        return "";
    }

    function remember(id, value) {
        if (queuedId && queuedId !== id) pending.delete(queuedId);
        pending.set(id, value);
        queuedId = id;
    }

    // Capture runs before htmx's own change listener, so the snapshot is the
    // value the queue will send even when this request does not start yet.
    document.addEventListener("change", function (event) {
        const id = controlId(event.target);
        if (!id) return;
        remember(id, event.target.value);
    }, true);

    document.addEventListener("htmx:configRequest", function (event) {
        const detail = event.detail || {};
        const id = requestControl(detail.elt);
        const name = parameterName(id);
        if (!id || !name || !detail.parameters || !pending.has(id)) return;
        const value = pending.get(id);
        detail.parameters[name] = value;
        submitted.set(id, value);
        if (queuedId === id) queuedId = "";
    });

    function waiting(id) {
        return Boolean(id) && id === queuedId && pending.has(id) && pending.get(id) !== submitted.get(id);
    }

    function optionsIn(node) {
        if (!node) return [];
        if (node.options) return Array.prototype.slice.call(node.options);
        if (node.querySelectorAll) return Array.prototype.slice.call(node.querySelectorAll("option"));
        return [];
    }

    function selectOnly(node, value) {
        const options = optionsIn(node);
        let found = false;
        for (let i = 0; i < options.length; i++) {
            const option = options[i];
            const chosen = option.value === value;
            if (chosen) found = true;
            option.selected = chosen;
            if (chosen) option.setAttribute("selected", "");
            else option.removeAttribute("selected");
        }
        return found;
    }

    function incoming(fragment, id) {
        if (!fragment) return null;
        if (fragment.id === id) return fragment;
        if (fragment.querySelector) return fragment.querySelector("#" + CSS.escape(id));
        return null;
    }

    document.addEventListener("htmx:oobBeforeSwap", function (event) {
        const detail = event.detail || {};
        const target = detail.target;
        const id = controlId(target);
        if (!waiting(id)) {
            if (id && id !== queuedId) {
                pending.delete(id);
                submitted.delete(id);
            }
            return;
        }
        const value = pending.get(id);
        if (target instanceof HTMLSelectElement) {
            const node = incoming(detail.fragment, id);
            if (node && selectOnly(node, value)) {
                detail.keptValue = value;
                return;
            }
            if (queuedId === id) queuedId = "";
            pending.delete(id);
            return;
        }
        // The beat swap replaces the input itself. Leaving it in place keeps
        // the unsent digits for the request that starts after this swap.
        detail.shouldSwap = false;
        detail.keptValue = value;
    });

    document.addEventListener("htmx:oobAfterSwap", function (event) {
        const detail = event.detail || {};
        const value = detail.keptValue;
        const id = controlId(detail.target);
        if (value == null || !id) return;
        const live = document.getElementById(id);
        if (!live) return;
        // shell.js applies the selected attribute after this listener. Mark the
        // pending option first so that pass keeps the unsent edit. Restoring
        // later is too late: the queue sends in this turn.
        if (live instanceof HTMLSelectElement && !selectOnly(live, value)) return;
        if (live.value !== value) live.value = value;
    });
})();
