// Pending edits are kept per field, in the order the operator made them.
// Capture mode, Stewardship, and Reason share one card queue whose strategy
// is "all", so a later field is appended and cannot replace an earlier
// field's request. Each of those requests sends the value from the edit that
// queued it, not whatever the last response wrote back into the control.
// The system beat is a different queue and keeps only its newest unsent
// value. A response may replace a control only when that field has nothing
// left to send.
(function () {
    if (document.documentElement.dataset.healthCaptureQueue) return;
    document.documentElement.dataset.healthCaptureQueue = "1";

    // Control id → values not yet handed to a request, oldest first.
    const unsent = new Map();
    // Last value this control told us about, so an unchanged blur is not a new edit.
    const seen = new Map();

    function controlId(elt) {
        if (!elt || !elt.id) return "";
        if (elt.id === "system-beat-seconds") return elt.id;
        if (elt.id.indexOf("capture-mode-") === 0 || elt.id.indexOf("capture-hold-") === 0) return elt.id;
        if (elt.id.indexOf("capture-reason-") === 0) return elt.id;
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
        if (id.indexOf("capture-reason-") === 0) return "capture_reason";
        return "";
    }

    function syncSpec(elt) {
        const poster = elt && elt.closest ? (elt.closest("[hx-post]") || elt) : elt;
        let cursor = poster;
        while (cursor && cursor.getAttribute) {
            const found = cursor.getAttribute("hx-sync");
            if (found) return found;
            cursor = cursor.parentElement;
        }
        return "";
    }

    // "queue all" keeps every request. A bare queue is htmx's default, last,
    // which retains one waiting request and is only safe for a single field.
    function keepsEveryEdit(elt) {
        const spec = syncSpec(elt);
        const strategy = (spec.split(":")[1] || "").trim();
        return strategy.indexOf("queue") === 0 && strategy.split(/\s+/)[1] === "all";
    }

    function originalValue(elt) {
        if (elt instanceof HTMLSelectElement) {
            const options = elt.options || [];
            for (let i = 0; i < options.length; i++) {
                if (options[i].defaultSelected) return options[i].value;
            }
        }
        if (elt && elt.defaultValue != null) return elt.defaultValue;
        return elt ? elt.value : "";
    }

    function remember(elt) {
        const id = controlId(elt);
        if (!id) return;
        const value = elt.value;
        const prior = seen.has(id) ? seen.get(id) : originalValue(elt);
        seen.set(id, value);
        if (value === prior) return;
        let queue = unsent.get(id);
        if (!queue) {
            queue = [];
            unsent.set(id, queue);
        }
        if (keepsEveryEdit(elt)) queue.push(value);
        else {
            queue.length = 0;
            queue.push(value);
        }
    }

    function latestUnsent(id) {
        const queue = unsent.get(id);
        if (!queue || !queue.length) return null;
        return queue[queue.length - 1];
    }

    // The capture listener runs before htmx, so the value is stored before a
    // request is queued or sent. Reason posts on blur; the other fields post
    // on change. Listening to both would record one reason edit twice.
    document.addEventListener("change", function (event) {
        const elt = event.target;
        if (!elt || (elt.id && elt.id.indexOf("capture-reason-") === 0)) return;
        remember(elt);
    }, true);

    document.addEventListener("blur", function (event) {
        const elt = event.target;
        if (!elt || !elt.id || elt.id.indexOf("capture-reason-") !== 0) return;
        remember(elt);
    }, true);

    document.addEventListener("htmx:configRequest", function (event) {
        const detail = event.detail || {};
        const id = requestControl(detail.elt);
        const name = parameterName(id);
        const queue = unsent.get(id);
        if (!id || !name || !detail.parameters || !queue || !queue.length) return;
        detail.parameters[name] = queue.shift();
        if (!queue.length) unsent.delete(id);
    });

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

    function selectedValue(node) {
        if (!node) return null;
        const options = optionsIn(node);
        if (options.length) {
            for (let i = 0; i < options.length; i++) {
                if (options[i].hasAttribute("selected")) return options[i].value;
            }
        }
        if (node.getAttribute && node.getAttribute("value") != null) return node.getAttribute("value");
        return node.value != null ? node.value : null;
    }

    document.addEventListener("htmx:oobBeforeSwap", function (event) {
        const detail = event.detail || {};
        const target = detail.target;
        const id = controlId(target);
        if (!id) return;
        const value = latestUnsent(id);
        if (value == null) {
            const settled = selectedValue(incoming(detail.fragment, id));
            if (settled != null) seen.set(id, settled);
            return;
        }
        if (target instanceof HTMLSelectElement) {
            const node = incoming(detail.fragment, id);
            if (node && selectOnly(node, value)) {
                detail.keptValue = value;
                return;
            }
            unsent.delete(id);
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
