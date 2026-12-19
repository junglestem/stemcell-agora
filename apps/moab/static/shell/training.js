// Thumbs on an Analytics answer. The vote is stored per user per answer. A second click withdraws it.
(function () {
  const form = document.getElementById("ask");
  const url = form && form.dataset.vote;
  const template = document.getElementById("answer-feedback");
  let boardId = null;

  function mintId() {
    if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
      const n = Math.floor(Math.random() * 16);
      return (ch === "x" ? n : (n & 3) | 8).toString(16);
    });
  }

  function interaction() {
    boardId ??= mintId();
    return boardId;
  }

  async function post(body) {
    if (!url) return null;
    const csrf = document.querySelector('meta[name="csrf-token"]');
    const response = await fetch(url, {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRFToken": csrf ? csrf.content : "" },
      body: JSON.stringify(body),
    });
    if (!response.ok) return null;
    return response.json().catch(() => null);
  }

  function pressed(root, vote) {
    root.querySelectorAll(".thumb").forEach((button) => {
      button.setAttribute("aria-pressed", button.dataset.vote === vote ? "true" : "false");
    });
  }

  function mount(article, payload) {
    if (!url || !template || !payload || !payload.feedback_token) return;
    const node = template.content.cloneNode(true);
    article.appendChild(node);
    const token = payload.feedback_token;
    const interactionId = interaction();
    let revision = 0;
    const base = { answer: token, interaction: interactionId };
    const apply = (sent, data) => {
      if (sent !== revision || !data) return;
      pressed(article, data.vote || "");
    };
    revision += 1;
    const opened = revision;
    post(base).then((data) => apply(opened, data));
    article.querySelectorAll(".thumb").forEach((button) => {
      button.addEventListener("click", () => {
        const withdrawing = button.getAttribute("aria-pressed") === "true";
        const vote = withdrawing ? "" : button.dataset.vote;
        revision += 1;
        const sent = revision;
        post({ ...base, vote }).then((data) => apply(sent, data));
      });
    });
  }

  window.MoabTraining = {
    interaction,
    answered(payload, article) { mount(article, payload); },
    cleared() { boardId = null; },
    recent() { return []; },
  };
})();
