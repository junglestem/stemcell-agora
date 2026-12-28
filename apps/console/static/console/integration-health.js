// Keep the newest queued beat edit when a response refreshes the input.
(function () {
    let pending = null;

    document.addEventListener("change", function (event) {
        if (event.target.id === "system-beat-seconds") pending = event.target.value;
    }, true);

    document.addEventListener("htmx:configRequest", function (event) {
        const detail = event.detail;
        if (detail.elt.id !== "system-beat-form" || pending === null) return;
        detail.parameters.system_beat_seconds = pending;
        pending = null;
    });

    document.addEventListener("htmx:oobBeforeSwap", function (event) {
        if (event.detail.target.id === "system-beat-seconds" && pending !== null) {
            event.detail.shouldSwap = false;
        }
    });
})();
