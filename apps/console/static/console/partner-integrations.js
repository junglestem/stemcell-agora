function maskCredential(form) {
    const field = form.querySelector('input[readonly]');
    const reveal = form.querySelector("[data-show]");
    field.type = "password";
    field.value = "••••••••";
    reveal.title = "Reveal";
    reveal.setAttribute("aria-label", "Reveal");
    reveal.setAttribute("aria-pressed", "false");
}

const boundCredentials = new WeakSet();
const credentialReads = new Map();

function bindCredential(form) {
    if (boundCredentials.has(form)) return;
    boundCredentials.add(form);
    const field = form.querySelector('input[readonly]');
    const reveal = form.querySelector("[data-show]");
    const copy = form.querySelector("[data-copy]");
    const output = form.querySelector("output");

    const error = form.querySelector("[data-credential-error]");
    const errorBody = error.querySelector(".callout-copy > div");

    function showError(message) {
        errorBody.textContent = message;
        error.hidden = false;
    }

    async function readCredential() {
        const controller = new AbortController();
        credentialReads.set(controller, form);
        try {
            const response = await fetch(form.getAttribute("action"), {
                method: "POST", body: new FormData(form), signal: controller.signal,
            });
            const data = await response.json();
            if (!response.ok) throw Object.assign(new Error(), {configureMessage: data.busy ? data.error : ""});
            if (response.headers.get("X-Configure-Succeeded") === "true") {
                form.dispatchEvent(new Event("configure:succeeded", { bubbles: true }));
            }
            return data.value;
        } finally {
            credentialReads.delete(controller);
        }
    }

    form.addEventListener("submit", async event => {
        event.preventDefault();
        output.textContent = "";
        error.hidden = true;
        if (field.type === "text") {
            maskCredential(form);
            return;
        }
        reveal.disabled = true;
        try {
            const value = await readCredential();
            if (!form.isConnected) return;
            field.value = value;
            field.type = "text";
            reveal.title = "Hide";
            reveal.setAttribute("aria-label", "Hide");
            reveal.setAttribute("aria-pressed", "true");
        } catch (failure) {
            if (form.isConnected) showError(failure.configureMessage || "Credential unavailable.");
        } finally {
            reveal.disabled = false;
        }
    });

    copy.addEventListener("click", async () => {
        output.textContent = "";
        error.hidden = true;
        copy.disabled = true;
        try {
            const value = await readCredential();
            if (!form.isConnected) return;
            await navigator.clipboard.writeText(value);
            output.textContent = "Copied.";
        } catch (failure) {
            if (form.isConnected) showError(failure.configureMessage || "Could not copy credential.");
        } finally {
            copy.disabled = false;
        }
    });
}

// Wording matches apps/commondata/partner_integrations.py _cadence_note.
function cadencePreview(raw, beat) {
    const text = String(raw).trim();
    const ceiling = "The ceiling is 24 hours, with a dataset coverage window of 48 hours.";
    let seconds = beat;
    let lead = `Empty follows the system heartbeat (${beat} seconds).`;
    if (text !== "") {
        if (!/^[0-9]+$/.test(text) || text.length > 5) return "";
        seconds = Number(text);
        if (seconds < 1 || seconds > 86400) return "";
        lead = `This cadence is manual (${seconds} seconds).`;
    }
    return `${lead} Dataset coverage checks observations within ${seconds * 2} seconds at this cadence. ${ceiling}`;
}

function bindCadencePreview(root) {
    const input = root.querySelector('input[name="cadence_seconds"]');
    const note = root.querySelector("[data-cadence-note]");
    if (!input || !note || input.dataset.cadenceBound === "1") return;
    const beat = Number(note.dataset.heartbeat);
    if (!Number.isInteger(beat) || beat < 1) return;
    input.dataset.cadenceBound = "1";
    const paint = () => {
        const text = cadencePreview(input.value, beat);
        if (text) note.textContent = text;
    };
    input.addEventListener("input", paint);
    paint();
}

document.querySelectorAll("[data-reveal]").forEach(bindCredential);
document.querySelectorAll("#partner-integration-detail").forEach(bindCadencePreview);
document.addEventListener("shell-detail:mounted", event => {
    event.target.querySelectorAll("[data-reveal]").forEach(bindCredential);
    bindCadencePreview(event.target);
});
document.addEventListener("htmx:load", event => {
    event.detail.elt.querySelectorAll("[data-reveal]").forEach(bindCredential);
});
document.addEventListener("abos:section-unmount", ({target}) => {
    for (const [controller, form] of credentialReads) {
        if (target.contains(form)) controller.abort();
    }
    target.querySelectorAll("[data-reveal]").forEach(maskCredential);
});
window.addEventListener("pagehide", () => {
    document.querySelectorAll("[data-reveal]").forEach(maskCredential);
});

document.addEventListener("htmx:oobBeforeSwap", event => {
    if (event.detail.fragment.querySelector("[data-detail-saved-row]")) {
        // A beat request already in flight may have read the previous card.
        window.htmx.trigger("#partner-integration-poll", "htmx:abort");
    }
});

// The save replaces one card. Move that card when enablement changes its group.
document.addEventListener("htmx:oobAfterSwap", event => {
    const card = event.target;
    if (!card.matches(".partner-integration-card[data-detail-saved-row]")) return;
    const group = document.getElementById(card.hasAttribute("data-run-card") ?
        "enabled-integrations" : "unused-integrations");
    const next = document.getElementById(card.dataset.detailSavedRow);
    delete card.dataset.detailSavedRow;
    if (group && card.parentElement !== group) {
        group.insertBefore(card, next?.parentElement === group ? next : null);
    }
});

document.addEventListener("click", event => {
    const button = event.target.closest("[data-credential-rotate]");
    if (!button) return;
    const form = document.getElementById(button.getAttribute("aria-controls"));
    form.hidden = !form.hidden;
    button.setAttribute("aria-expanded", String(!form.hidden));
    if (!form.hidden) form.querySelector(".code-value").focus();
});
