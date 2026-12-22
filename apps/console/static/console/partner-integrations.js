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

document.querySelectorAll("[data-reveal]").forEach(bindCredential);
document.addEventListener("shell-detail:mounted", event => {
    event.target.querySelectorAll("[data-reveal]").forEach(bindCredential);
});
window.addEventListener("pagehide", () => {
    document.querySelectorAll("[data-reveal]").forEach(maskCredential);
});
