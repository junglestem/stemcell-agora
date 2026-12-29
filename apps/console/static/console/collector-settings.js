// Keep edits made while a previous value is saving. HTMX reads the latest
// value when the queued request starts.
const collectorSettingValues = new WeakMap();

document.addEventListener("htmx:configRequest", event => {
    const {elt} = event.detail;
    if (!elt.closest(".collector-scheduler-settings, .collector-setting")) return;
    const input = elt.querySelector('input[type="number"]');
    if (input) collectorSettingValues.set(input, input.value);
});

document.addEventListener("htmx:oobBeforeSwap", event => {
    const {target} = event.detail;
    if (collectorSettingValues.has(target) && target.value !== collectorSettingValues.get(target)) {
        event.detail.shouldSwap = false;
    }
});

// Update disabled states before the form's change handler serializes it.
document.addEventListener("change", event => {
    const daily = event.target;
    if (!daily.matches('#snapshot-schedule input[name="snapshot_daily"]')) return;
    for (const day of daily.form.querySelectorAll('input[name="snapshot_days"]')) {
        if (daily.checked) day.checked = true;
        day.disabled = daily.checked;
    }
}, {capture: true});
