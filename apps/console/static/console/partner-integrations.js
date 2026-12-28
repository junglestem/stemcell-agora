function maskCredential(form) {
    const field = form.querySelector('input[readonly]');
    const reveal = form.querySelector("[data-show]");
    field.type = "password";
    field.value = "••••••••";
    reveal.title = "Reveal";
    reveal.setAttribute("aria-label", "Reveal");
    reveal.setAttribute("aria-pressed", "false");
}

function bindCredential(form) {
    const field = form.querySelector('input[readonly]');
    const reveal = form.querySelector("[data-show]");
    const copy = form.querySelector("[data-copy]");
    const output = form.querySelector("output");

    async function readCredential() {
        const response = await fetch(form.getAttribute("action"), {method: "POST", body: new FormData(form)});
        if (!response.ok) throw new Error("Credential unavailable");
        return (await response.json()).value;
    }

    form.addEventListener("submit", async event => {
        event.preventDefault();
        output.textContent = "";
        if (field.type === "text") {
            maskCredential(form);
            return;
        }
        reveal.disabled = true;
        try {
            field.value = await readCredential();
            field.type = "text";
            reveal.title = "Hide";
            reveal.setAttribute("aria-label", "Hide");
            reveal.setAttribute("aria-pressed", "true");
        } catch {
            output.textContent = "Credential unavailable.";
        } finally {
            reveal.disabled = false;
        }
    });

    copy.addEventListener("click", async () => {
        copy.disabled = true;
        try {
            const value = await readCredential();
            await navigator.clipboard.writeText(value);
            output.textContent = "Copied.";
        } catch {
            output.textContent = "Could not copy credential.";
        } finally {
            copy.disabled = false;
        }
    });
}

// Wording matches apps/commondata/partner_integrations.py _cadence_note.
function cadencePreview(raw, beat) {
    const text = String(raw).trim();
    const ceiling = "The ceiling is 24 hours, and that cadence is unhealthy after 48 hours.";
    let seconds = beat;
    let lead = `Empty follows the system heartbeat (${beat} seconds).`;
    if (text !== "") {
        if (!/^[0-9]+$/.test(text) || text.length > 5) return "";
        seconds = Number(text);
        if (seconds < 1 || seconds > 86400) return "";
        lead = `This cadence is manual (${seconds} seconds).`;
    }
    return `${lead} Health marks the integration unhealthy after ${seconds * 2} seconds, twice that cadence. ${ceiling}`;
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
window.addEventListener("pagehide", () => {
    document.querySelectorAll("[data-reveal]").forEach(maskCredential);
});
