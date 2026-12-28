document.addEventListener("alpine:init", () => {
    Alpine.data("collectorRunOrder", () => ({
        source: null,
        target: null,

        start(event) {
            if (document.querySelector("#partner-integration-poll.htmx-request, #collector-run-order-form.htmx-request")) {
                event.preventDefault();
                return;
            }
            this.source = event.currentTarget.closest("[data-run-card]");
            event.dataTransfer.setData("text/plain", this.source.querySelector('input[name="run_order"]').value);
            event.dataTransfer.effectAllowed = "move";
            this.source.classList.add("is-dragging");
        },

        over(event) {
            if (!this.source) return;
            event.preventDefault();
            event.dataTransfer.dropEffect = "move";
            this.target?.classList.remove("drop-before", "drop-after");
            this.target = event.currentTarget;
            if (this.source === this.target) return;
            this.target.classList.add(this.after(event) ? "drop-after" : "drop-before");
        },

        after(event) {
            const bounds = event.currentTarget.getBoundingClientRect();
            return event.clientY >= bounds.top + bounds.height / 2;
        },

        drop(event) {
            if (!this.source) return;
            event.preventDefault();
            const target = event.currentTarget;
            const after = this.after(event);
            const source = this.source;
            this.clear();
            if (source === target || (after ? target.nextElementSibling : target.previousElementSibling) === source) return;
            if (after) target.after(source);
            else target.before(source);
            source.querySelector('input[name="run_order"]').form.requestSubmit();
        },

        clear() {
            this.source?.classList.remove("is-dragging");
            this.target?.classList.remove("drop-before", "drop-after");
            this.source = null;
            this.target = null;
        },
    }));
});
