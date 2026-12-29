// Thumbs on an Analytics answer, and the miss explanation a thumbs-down can carry. The vote is stored per user per answer. A second click withdraws it.
(function () {
  const form = document.getElementById("ask");
  const url = form && form.dataset.vote;
  const template = document.getElementById("answer-feedback");
  const status = document.getElementById("status");
  // The board's name has to survive a section restore. Reloading this script
  // would otherwise mint a new id, and the server rejects the original answer
  // handle paired with that id. The attribute is the name, not a draft.
  const interactionAttribute = "data-board-interaction";

  function mintId() {
    if (typeof crypto !== "undefined" && crypto.randomUUID) return crypto.randomUUID();
    return "xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx".replace(/[xy]/g, (ch) => {
      const n = Math.floor(Math.random() * 16);
      return (ch === "x" ? n : (n & 3) | 8).toString(16);
    });
  }

  function remember(id) {
    if (!form) return;
    if (id) form.setAttribute(interactionAttribute, id);
    else form.removeAttribute(interactionAttribute);
  }

  let boardId = form?.getAttribute(interactionAttribute) || null;

  function interaction() {
    if (!boardId) {
      boardId = mintId();
      remember(boardId);
    }
    return boardId;
  }

  function say(message, tone) {
    if (!status) return;
    status.textContent = message || "";
    status.className = "status " + (tone || "");
  }

  async function post(body) {
    if (!url) return null;
    const csrf = document.querySelector('meta[name="csrf-token"]');
    let response;
    try {
      response = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json", "X-CSRFToken": csrf ? csrf.content : "" },
        body: JSON.stringify(body),
      });
    } catch (e) {
      return { error: "Could not record your vote." };
    }
    const data = await response.json().catch(() => null);
    if (!response.ok) return { error: (data && data.error) || "Could not record your vote." };
    return data;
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
    const miss = article.querySelector(".feedback-form");
    const text = miss ? miss.querySelector("textarea") : null;
    const problem = miss ? miss.querySelector(".feedback-error") : null;
    const fields = miss ? Array.from(miss.querySelectorAll("input")) : [];
    const submit = miss ? miss.querySelector(".feedback-send") : null;
    let revision = 0;
    const base = { answer: token, interaction: interactionId };

    function closeForm() {
      if (!miss) return;
      miss.hidden = true;
      if (text) text.value = "";
      if (problem) problem.hidden = true;
      fields.forEach((field) => { field.checked = false; });
    }

    const apply = (sent, data) => {
      if (sent !== revision || !data || data.error) return;
      pressed(article, data.vote || "");
      if (miss) miss.hidden = data.vote !== "down";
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
        closeForm();
        post({ ...base, vote }).then((data) => {
          if (sent !== revision) return;
          if (!data || data.error) {
            say((data && data.error) || "Could not record your vote.", "bad");
            return;
          }
          apply(sent, data);
          say(data.vote ? "Thanks, recorded." : "Vote withdrawn.", "ok");
        });
      });
    });
    if (miss) {
      miss.addEventListener("submit", (event) => {
        event.preventDefault();
        if (miss.hidden || (submit && submit.disabled)) return;
        const categories = fields.filter((input) => input.checked).map((input) => input.value);
        const explanation = text ? text.value.trim() : "";
        if (!categories.length && !explanation) {
          if (problem) {
            problem.textContent = "Choose a category or write a few words, or skip.";
            problem.hidden = false;
          }
          return;
        }
        const sent = revision;
        if (submit) submit.disabled = true;
        // The miss is not another downvote. A thumb that lands first keeps the vote it stored.
        post({ ...base, categories, text: explanation }).then((data) => {
          if (submit) submit.disabled = false;
          if (sent !== revision || miss.hidden) return;
          if (!data || data.error) {
            if (problem) {
              problem.textContent = (data && data.error) || "Could not record your feedback.";
              problem.hidden = false;
            }
            return;
          }
          closeForm();
          pressed(article, data.vote || "");
          say(data.vote ? "Thanks, recorded." : "Vote withdrawn.", "ok");
        });
      });
      const cancel = miss.querySelector(".feedback-cancel");
      if (cancel) cancel.addEventListener("click", closeForm);
      miss.addEventListener("keydown", (event) => {
        if (event.key === "Escape" && !miss.hidden) {
          event.stopPropagation();
          closeForm();
        }
      });
    }
  }

  window.MoabTraining = {
    interaction,
    answered(payload, article) { mount(article, payload); },
    cleared() { boardId = null; remember(null); },
    recent() { return []; },
  };
})();
