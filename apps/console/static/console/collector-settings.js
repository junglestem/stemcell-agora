// Keep edits made while a previous value is saving. HTMX reads the latest
// value when the queued request starts.
const collectorSettingValues = new WeakMap();

document.addEventListener("htmx:configRequest", event => {
    const {elt} = event.detail;
    if (!elt.closest(".collector-scheduler-settings")) return;
    const input = elt.querySelector('input[type="number"]');
    if (input) collectorSettingValues.set(input, input.value);
});

document.addEventListener("htmx:oobBeforeSwap", event => {
    const {target} = event.detail;
    if (collectorSettingValues.has(target) && target.value !== collectorSettingValues.get(target)) {
        event.detail.shouldSwap = false;
    }
});
