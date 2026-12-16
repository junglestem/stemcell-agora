// Forgot password, in place on the login screen (stemcell-agora docs/consumer-contract.md section 9). "Forgot password?" swaps the sign-in form for
// the reset steps inside the same card, with no navigation: email -> code -> new password -> done. The browser calls only Moab's own /login/reset/*
// endpoints (CSRF-protected, form-encoded); Moab's server calls Agora with its login client, so no Agora URL, client id or secret is ever here.
// Every sentence shown comes from the server's answer (`message`), so the wording lives in one place. The code and the passwords live only in the
// fields and in this closure until they are sent; nothing is stored or logged.
(function () {
  const root = document.getElementById("moab-reset");
  const link = document.getElementById("forgot-link"), panel = document.getElementById("signin-panel");
  if (!root || !link || !panel) return;
  const csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || "";
  const error = document.getElementById("reset-error");
  const steps = {};
  root.querySelectorAll("[data-panel]").forEach((el) => { steps[el.dataset.panel] = el; });
  let email = "", code = "";

  function say(message) { error.textContent = message || ""; error.hidden = !message; }
  function show(name, note) {
    say("");
    Object.keys(steps).forEach((key) => { steps[key].hidden = key !== name; });
    const noteEl = steps[name].querySelector("[data-note]");
    if (noteEl && note) noteEl.textContent = note;
    const first = steps[name].querySelector("input, button");
    if (first) first.focus();
  }
  function open() {
    const typed = document.querySelector("#moab-login input[name=email]").value.trim();
    email = typed || email;
    steps.email.elements.email.value = email;
    panel.hidden = true; root.hidden = false;
    show("email");
  }
  function back() {
    code = "";
    steps.code.reset(); steps.password.reset();
    root.hidden = true; panel.hidden = false; say("");
    const login = document.getElementById("moab-login");
    login.elements.email.value = email;
    login.elements.password.value = "";
    (email ? login.elements.password : login.elements.email).focus();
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
  // One submit at a time per form; the button stays disabled until the answer is in.
  function onSubmit(form, run) {
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button[type=submit]");
      button.disabled = true;
      try { await run(); } finally { button.disabled = false; }
    });
  }

  onSubmit(steps.email, async () => {
    email = steps.email.elements.email.value.trim();
    const answer = await post("request", { email });
    if (answer.status === "accepted") { steps.code.elements.code.value = ""; show("code", answer.message); } else say(answer.message);
  });
  onSubmit(steps.code, async () => {
    code = steps.code.elements.code.value;
    const answer = await post("validate", { email, code });
    if (answer.status === "valid") show("password"); else say(answer.message);
  });
  onSubmit(steps.password, async () => {
    const f = steps.password.elements;
    const answer = await post("complete", { email, code, new_password: f.new_password.value, confirm_password: f.confirm_password.value });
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
    const answer = await post("request", { email });
    if (answer.status === "accepted") { show("code", answer.message); } else say(answer.message);
  });
  root.querySelectorAll("[data-back]").forEach((el) => el.addEventListener("click", (event) => { event.preventDefault(); back(); }));
  link.addEventListener("click", (event) => { event.preventDefault(); open(); });
})();
