// My Settings > Change password (#191), the reset of #184 run for the signed-in account (stemcell-agora docs/consumer-contract.md section 9): send a code -> code -> new
// password -> done, in place. The browser calls only Moab's own /settings/password/* endpoints (CSRF-protected, form-encoded) and never sends an address: Moab's server
// uses the account's own and calls Agora with its login client. Every sentence shown is the server's `message`. Codes and passwords live only in the fields until sent.
(function () {
  const root = document.getElementById("settings-password");
  if (!root) return;
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const error = document.getElementById("settings-error");
  const steps = {};
  root.querySelectorAll("[data-panel]").forEach((el) => { steps[el.dataset.panel] = el; });
  let code = "";

  function say(message) { error.textContent = message || ""; error.hidden = !message; }
  function show(name, note) {
    say("");
    Object.keys(steps).forEach((key) => { steps[key].hidden = key !== name; });
    const noteEl = steps[name].querySelector("[data-note]");
    if (noteEl && note) noteEl.textContent = note;
    const first = steps[name].querySelector("input, button");
    if (first) first.focus();
  }
  async function post(step, fields) {
    try {
      const response = await fetch(root.dataset[step + "Url"], {
        method: "POST", credentials: "same-origin", headers: { "X-CSRFToken": csrf, Accept: "application/json" }, body: new URLSearchParams(fields),
      });
      const data = await response.json();
      if (data && (data.status || data.error)) return data;
    } catch (e) { /* fall through: the same generic answer as Agora being down */ }
    return { error: "unavailable", message: root.dataset.unavailable };
  }
  function onSubmit(form, run) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button[type=submit]");
      button.disabled = true;
      try { await run(); } finally { button.disabled = false; }
    });
  }

  onSubmit(steps.start, async () => {
    const answer = await post("request", {});
    if (answer.status === "accepted") { steps.code.elements.code.value = ""; show("code", answer.message); } else say(answer.message);
  });
  onSubmit(steps.code, async () => {
    code = steps.code.elements.code.value;
    const answer = await post("validate", { code });
    if (answer.status === "valid") show("password"); else say(answer.message);
  });
  onSubmit(steps.password, async () => {
    const f = steps.password.elements;
    const answer = await post("complete", { code, new_password: f.new_password.value, confirm_password: f.confirm_password.value });
    if (answer.status === "ok") {
      f.new_password.value = f.confirm_password.value = ""; code = "";
      show("done", answer.message);
    } else if (answer.error === "invalid_code") {
      f.new_password.value = f.confirm_password.value = ""; code = ""; steps.code.elements.code.value = "";
      show("code"); say(answer.message);  // the code died (expired, spent, too many tries): back to the code step; "Send a new code" is on it
    } else {
      say(answer.message);  // invalid_password (Agora's validator messages; the code is still live) or a mismatch: try again on this step
      f.new_password.focus();
    }
  });
  steps.code.querySelector("[data-new-code]").addEventListener("click", async (event) => {
    event.preventDefault();
    const answer = await post("request", {});
    if (answer.status === "accepted") { show("code", answer.message); } else say(answer.message);
  });
})();
