// Each hx-sync queue keeps the newest edit that has not been sent. The beat
// form and a capture card name different queues, so a capture change must not
// drop a beat edit that is still waiting, or the reverse. queue last still
// drops an older waiting edit on that same queue. htmx reads the form when the
// queued request starts, which is after the in-flight response has swapped, so
// the snapshot is what that request sends and what the swap has to leave in
// place. An edit that matches what this control already submitted is the
// server's confirmation or its refusal, so that response still replaces it.
(function () {
    if (document.documentElement.dataset.healthCaptureQueue) return;
    document.documentElement.dataset.healthCaptureQueue = "1";

    const pending = new Map();
    const submitted = new Map();
    // Sync element → control id of the edit queue last has not sent yet.
    const queuedOn = new Map();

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

    // The same element htmx queues on: hx-sync="this" is the posting element,
    // and a selector is resolved from its root the way a plain hx-sync id is.
    function syncNode(elt) {
        if (!elt || !elt.closest) return elt;
        const poster = elt.closest("[hx-post]") || elt;
        let spec = "";
        let owner = poster;
        let cursor = poster;
        while (cursor && cursor.getAttribute) {
            const found = cursor.getAttribute("hx-sync");
            if (found) {
                spec = found;
                owner = cursor;
                break;
            }
            cursor = cursor.parentElement;
        }
        if (!spec) return poster;
        const head = spec.split(":")[0].trim();
        if (!head || head === "this") return owner;
        const root = poster.getRootNode ? poster.getRootNode() : document;
        return (root.querySelector && root.querySelector(head)) || poster;
    }

    function remember(elt) {
        const id = controlId(elt);
        if (!id) return;
        const sync = syncNode(elt);
        const previous = queuedOn.get(sync);
        if (previous && previous !== id) pending.delete(previous);
        pending.set(id, elt.value);
        queuedOn.set(sync, id);
    }

    function dropQueued(id) {
        queuedOn.forEach(function (queued, sync) {
            if (queued === id) queuedOn.delete(sync);
        });
    }

    function isQueued(id) {
        let found = false;
        queuedOn.forEach(function (queued) {
            if (queued === id) found = true;
        });
        return found;
    }

    // Capture runs before htmx's own change listener, so the snapshot is the
    // value the queue will send even when this request does not start yet.
    document.addEventListener("change", function (event) {
        remember(event.target);
    }, true);

    document.addEventListener("htmx:configRequest", function (event) {
        const detail = event.detail || {};
        const id = requestControl(detail.elt);
        const name = parameterName(id);
        if (!id || !name || !detail.parameters || !pending.has(id)) return;
        const value = pending.get(id);
        detail.parameters[name] = value;
        submitted.set(id, value);
        dropQueued(id);
    });

    function waiting(id) {
        return Boolean(id) && isQueued(id) && pending.has(id) && pending.get(id) !== submitted.get(id);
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
            // A response for the edit already sent may replace that control.
            // A different queue's unsent edit stays snapshotted.
            if (id && !isQueued(id)) {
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
            dropQueued(id);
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
