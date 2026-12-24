// A second slot action during an upload is kept and sent after the swap.
// htmx's own queue reads the form again when the first response lands, and that
// swap has already removed the form, so the file or the remove would be lost.
(function () {
    if (document.documentElement.dataset.logoSlotQueue) return;
    document.documentElement.dataset.logoSlotQueue = "1";

    const waiting = [];
    const finished = new WeakSet();
    let inflight = 0;
    let replayOnSettle = false;

    function region() {
        return document.getElementById("company-logos");
    }

    function logoForm(elt) {
        const form = elt && elt.closest ? elt.closest("form") : null;
        const home = region();
        if (!form || !home || !home.contains(form)) return null;
        return form;
    }

    function isLogoEvent(event) {
        const target = event.detail && event.detail.target;
        if (target && target.id === "company-logos") return true;
        return Boolean(logoForm(event.detail && event.detail.elt));
    }

    function snapshot(form) {
        const slot = form.closest("[id^='logo-slot-']");
        const mode = slot ? slot.id.slice("logo-slot-".length) : "logo";
        const input = form.querySelector("input[type=file]");
        const file = input && input.files ? input.files[0] : null;
        return {
            slot: slot ? slot.id : "",
            label: mode.charAt(0).toUpperCase() + mode.slice(1) + "-mode logo",
            file: file || null,
            remove: !input,
        };
    }

    function renderStatus() {
        const node = document.getElementById("company-logo-pending");
        if (!node) return;
        if (waiting.length === 0) {
            node.hidden = true;
            node.textContent = "";
            return;
        }
        node.hidden = false;
        node.textContent = waiting.map(function (item) {
            return item.label + (item.remove ? " is waiting to be removed." : " is waiting to upload.");
        }).join(" ");
    }

    function replayNext() {
        const item = waiting.shift();
        const home = region();
        const slot = item && item.slot && home ? home.querySelector("#" + CSS.escape(item.slot)) : null;
        if (item && item.remove) {
            const button = slot && slot.querySelector('.company-logo-preview button[type="submit"]');
            if (!button) {
                replayNext();
                return;
            }
            renderStatus();
            button.click();
            return;
        }
        const input = slot && slot.querySelector("input[type=file]");
        if (!item || !input || !item.file) {
            if (waiting.length) replayNext();
            else renderStatus();
            return;
        }
        renderStatus();
        const transfer = new DataTransfer();
        transfer.items.add(item.file);
        input.files = transfer.files;
        input.dispatchEvent(new Event("change", {bubbles: true}));
    }

    document.addEventListener("htmx:confirm", function (event) {
        const form = logoForm(event.detail.elt);
        if (!form || inflight === 0) return;
        const item = snapshot(form);
        if (!item.slot || (!item.remove && !item.file)) return;
        event.preventDefault();
        const prior = waiting.findIndex(function (queued) { return queued.slot === item.slot; });
        if (prior !== -1) waiting.splice(prior, 1);
        waiting.push(item);
        renderStatus();
    });

    document.addEventListener("htmx:beforeRequest", function (event) {
        if (!isLogoEvent(event)) return;
        inflight += 1;
        const home = region();
        if (home) home.setAttribute("aria-busy", "true");
    });

    document.addEventListener("htmx:afterRequest", function (event) {
        const xhr = event.detail && event.detail.xhr;
        if (!xhr || finished.has(xhr) || !isLogoEvent(event)) return;
        finished.add(xhr);
        inflight = Math.max(0, inflight - 1);
        if (inflight > 0) return;
        const home = region();
        if (home) home.removeAttribute("aria-busy");
        if (!waiting.length) {
            renderStatus();
            return;
        }
        // The swap binds the new file input on settle, after this event. Replay then.
        replayOnSettle = true;
        setTimeout(function () {
            if (!replayOnSettle) return;
            replayOnSettle = false;
            replayNext();
        }, 50);
    });

    document.addEventListener("htmx:afterSettle", function (event) {
        if (!replayOnSettle) return;
        const home = region();
        const elt = event.target;
        if (!home || (elt !== home && !home.contains(elt))) return;
        replayOnSettle = false;
        replayNext();
    });

    // The theme form shares the logo region's queue, so a pick made during a logo
    // post is sent when that post's response lands. htmx builds the body then, from
    // the live select. Snapshot the pick while the change is still the owner's:
    // the logo response rewrites the options before the queue flushes.
    let pickedTheme = "";

    document.addEventListener("change", function (event) {
        const target = event.target;
        if (!target || target.id !== "tenant-theme") return;
        pickedTheme = target.value;
    }, true);

    document.addEventListener("htmx:configRequest", function (event) {
        const detail = event.detail || {};
        const elt = detail.elt;
        if (!elt || elt.id !== "tenant-theme-form" || !pickedTheme || !detail.parameters) return;
        detail.parameters.theme = pickedTheme;
    });

    // The slot response refreshes the theme options in place. Swapping the whole
    // <select> would drop the owner's pending choice and leave the signed-in
    // dropdown bound to a removed control. Keep that choice when it is still offered.
    function incomingThemeSelect(fragment) {
        if (!fragment) return null;
        if (fragment.id === "tenant-theme") return fragment;
        return fragment.querySelector ? fragment.querySelector("#tenant-theme") : null;
    }

    function optionWithValue(select, value) {
        const options = select && select.options ? select.options : [];
        for (let i = 0; i < options.length; i++) {
            if (options[i].value === value) return options[i];
        }
        return null;
    }

    function selectOnly(select, value) {
        const match = optionWithValue(select, value);
        if (!match) return false;
        const options = select.options;
        for (let i = 0; i < options.length; i++) {
            const option = options[i];
            const chosen = option === match;
            option.selected = chosen;
            if (chosen) option.setAttribute("selected", "");
            else option.removeAttribute("selected");
        }
        return true;
    }

    function markedValue(select) {
        const options = select && select.options ? select.options : [];
        for (let i = 0; i < options.length; i++) {
            if (options[i].hasAttribute("selected")) return options[i].value;
        }
        return options.length ? options[0].value : "";
    }

    document.addEventListener("htmx:oobBeforeSwap", function (event) {
        const detail = event.detail || {};
        const target = detail.target;
        if (!target || target.id !== "tenant-theme") return;
        const incoming = incomingThemeSelect(detail.fragment);
        const pending = target.value;
        // A choice the server no longer offers falls back to the option it marked.
        // The swap inserts the new options ahead of the old ones, so the select's
        // index can land on the wrong row once the old choice is gone.
        const next = optionWithValue(incoming, pending) ? pending : markedValue(incoming);
        if (!next) return;
        // The same detail object is handed to oobAfterSwap. Restoring in a
        // microtask is too late: the queue flushes in this turn, before that task.
        detail.keptTheme = next;
    });

    document.addEventListener("htmx:oobAfterSwap", function (event) {
        const detail = event.detail || {};
        const next = detail.keptTheme;
        const target = detail.target;
        if (!next || !target || target.id !== "tenant-theme") return;
        const live = document.getElementById("tenant-theme");
        if (!live || !optionWithValue(live, next) || live.value === next) return;
        live.value = next;
    });

    // The same response carries the server's resolved palette. The shell wears it
    // through <html> and #logo-theme, which a slot swap does not touch on its own.
    // Applying that palette leaves the select alone, so a pending choice stays put.
    function setFlag(root, state, name) {
        if (state.hasAttribute(name)) root.setAttribute(name, state.getAttribute(name));
        else root.removeAttribute(name);
    }

    function applyResolvedPalette(root) {
        const state = root.querySelector("[data-logo-palette-sync]");
        if (!state) return;
        const html = document.documentElement;
        html.setAttribute("data-palette", state.getAttribute("data-palette") || "junglestem");
        setFlag(html, state, "data-logo-palette");
        setFlag(html, state, "data-logo-theme");
        const held = root.querySelector("[data-logo-theme-sync]");
        const css = held ? held.textContent.trim() : "";
        let style = document.getElementById("logo-theme");
        if (!css) {
            if (style) style.remove();
            return;
        }
        if (!style) {
            style = document.createElement("style");
            style.id = "logo-theme";
            document.head.appendChild(style);
        }
        style.textContent = css;
    }

    document.addEventListener("htmx:afterRequest", function (event) {
        const { target, successful, requestConfig } = event.detail;
        if (target?.id !== "company-theme-state" || successful) return;
        const select = document.getElementById("tenant-theme");
        if (select.value === requestConfig.parameters.theme) {
            select.form.reset();
            pickedTheme = "";
        }
    });

    document.addEventListener("htmx:afterSwap", function (event) {
        const target = event.detail && event.detail.target;
        if (!target || !["company-logos", "company-theme-state"].includes(target.id)) return;
        applyResolvedPalette(target);
        if (target.id === "company-theme-state") {
            const select = document.getElementById("tenant-theme");
            const value = event.detail.requestConfig.parameters.theme;
            const pending = select.value;
            selectOnly(select, value);
            select.value = pending;
        }
    });
})();
