// One ABOS dropdown. A signed-in page's native <select> stays in the document and is the
// submitted control (its name and value, HTMX change handlers, and React onChange). This
// element draws the trigger and the menu. The filter variant (variant="filter") is the
// filter-panel reading: title, text Close, marked current row, and a text Reset.
(() => {
  const openMenus = new Set();

  function fieldLabel(select) {
    const named = select.getAttribute("aria-label");
    if (named) return named.trim();
    if (select.id) {
      const owner = document.querySelector(`label[for="${CSS.escape(select.id)}"]`);
      if (owner) return owner.textContent.replace(/\s+/g, " ").trim();
    }
    const wrap = select.closest("label");
    if (!wrap) return "";
    const text = [];
    for (const node of wrap.childNodes) {
      if (node === select || (node.nodeType === 1 && node.contains(select))) continue;
      text.push(node.textContent);
    }
    return text.join(" ").replace(/\s+/g, " ").trim();
  }

  function readItems(select) {
    const items = [];
    const take = (option) => {
      items.push({
        type: "option",
        value: option.value,
        label: (option.label || option.textContent || "").trim(),
        disabled: option.disabled,
      });
    };
    for (const child of select.children) {
      if (child.tagName === "OPTGROUP") {
        items.push({ type: "group", label: child.label || "" });
        for (const option of child.children) if (option.tagName === "OPTION") take(option);
      } else if (child.tagName === "OPTION") {
        take(child);
      }
    }
    return items;
  }

  function chevron() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("abos-dropdown-chevron");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "m6 9 6 6 6-6");
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", "currentColor");
    path.setAttribute("stroke-width", "1.65");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    svg.append(path);
    return svg;
  }

  function checkMark() {
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 24 24");
    svg.setAttribute("aria-hidden", "true");
    svg.classList.add("abos-dropdown-check");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    path.setAttribute("d", "m5 12 5 5L19 7");
    path.setAttribute("fill", "none");
    path.setAttribute("stroke", "currentColor");
    path.setAttribute("stroke-width", "2");
    path.setAttribute("stroke-linecap", "round");
    path.setAttribute("stroke-linejoin", "round");
    svg.append(path);
    return svg;
  }

  class AbosDropdown extends HTMLElement {
    connectedCallback() {
      queueMicrotask(() => this.mount());
    }

    disconnectedCallback() {
      this.teardown();
    }

    mount() {
      if (this._ready || !this.isConnected) return;
      const select = this.querySelector("select");
      if (!select) return;
      this._ready = true;
      this.select = select;
      this.label = fieldLabel(select);
      this.variant = this.getAttribute("variant") || this.getAttribute("data-variant") || select.dataset.variant || "";
      this.listId = `abos-dropdown-${AbosDropdown.nextId++}`;
      this.signal = (this.abort = new AbortController()).signal;
      this.isOpen = false;
      this.highlight = 0;
      this.typed = "";
      this.typedAt = 0;
      this.repeatingChar = "";
      this.enabled = [];

      select.tabIndex = -1;
      select.setAttribute("aria-hidden", "true");
      const valueDesc = Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, "value");
      Object.defineProperty(select, "value", {
        configurable: true,
        enumerable: valueDesc.enumerable,
        get() { return valueDesc.get.call(this); },
        set: (next) => {
          const prev = valueDesc.get.call(select);
          valueDesc.set.call(select, next);
          const current = valueDesc.get.call(select);
          if (current === prev) return;
          const index = this.indexOf(current);
          if (index >= 0) this.highlight = index;
          this.paint();
        },
      });

      // Select-only combobox: role supports aria-activedescendant while the
      // clipped native <select> stays the submitted control (APG pattern).
      const trigger = document.createElement("button");
      trigger.type = "button";
      trigger.className = "abos-dropdown-trigger";
      // A restored select builds its own trigger and menu.
      trigger.setAttribute("data-section-private", "");
      trigger.setAttribute("role", "combobox");
      trigger.setAttribute("aria-haspopup", "listbox");
      trigger.setAttribute("aria-expanded", "false");
      trigger.setAttribute("aria-controls", this.listId);
      trigger.setAttribute("aria-autocomplete", "none");
      const value = document.createElement("span");
      value.className = "abos-dropdown-value";
      trigger.append(value, chevron());
      this.trigger = trigger;
      this.valueEl = value;

      const menu = document.createElement("div");
      menu.className = "abos-dropdown-menu";
      menu.hidden = true;
      if (this.variant) menu.dataset.variant = this.variant;
      const head = document.createElement("div");
      head.className = "abos-dropdown-head";
      const title = document.createElement("strong");
      title.className = "abos-dropdown-title";
      title.textContent = this.label || "Options";
      const close = document.createElement("button");
      close.type = "button";
      close.className = "abos-dropdown-close";
      close.setAttribute("aria-label", "Close");
      close.textContent = "Close";
      head.append(title, close);
      const options = document.createElement("div");
      options.className = "abos-dropdown-options";
      options.id = this.listId;
      options.setAttribute("role", "listbox");
      if (this.label) options.setAttribute("aria-label", this.label);
      const reset = document.createElement("button");
      reset.type = "button";
      reset.className = "abos-dropdown-reset";
      reset.textContent = "Reset";
      menu.append(head, options, reset);
      this.menu = menu;
      this.optionsEl = options;
      this.append(trigger);

      const listen = (node, type, fn, options) => node.addEventListener(type, fn, { signal: this.signal, ...options });
      listen(trigger, "click", () => {
        if (this.isOpen) this.close(false);
        else this.show("selected");
      });
      listen(trigger, "keydown", (event) => {
        if (this.isOpen) return;
        if (["ArrowDown", "ArrowUp", "Enter", " "].includes(event.key)) {
          event.preventDefault();
          this.show(event.key === "ArrowUp" ? "last" : "selected");
          return;
        }
        // Native closed <select>: Home and End choose the first and last option
        // without opening, and fire the same change path as a click.
        if ((event.key === "Home" || event.key === "End") && !event.altKey && !event.ctrlKey && !event.metaKey) {
          event.preventDefault();
          if (!this.enabled.length) return;
          const index = event.key === "Home" ? 0 : this.enabled.length - 1;
          const item = this.enabled[index];
          this.highlight = index;
          this.commit(item.value);
          return;
        }
        // Native closed <select> typeahead: typing selects without opening.
        if (event.key.length === 1 && !event.altKey && !event.ctrlKey && !event.metaKey) {
          event.preventDefault();
          this.typeahead(event.key);
        }
      });
      listen(close, "click", () => this.close(true));
      listen(reset, "click", () => {
        this.commit(this.resetValue());
        this.setHighlight(Math.max(0, this.indexOf(this.select.value)));
      });
      listen(select, "focus", () => {
        if (trigger.disabled || this._moving) return;
        this._moving = true;
        if (!this.isOpen) this.show("selected");
        trigger.focus();
        this._moving = false;
      });
      listen(select, "invalid", () => trigger.focus());
      if (select.form) listen(select.form, "reset", () => queueMicrotask(() => this.paint()));
      this.observer = new MutationObserver(() => {
        this.syncDisabled();
        this.rebuild();
      });
      this.observer.observe(select, {
        childList: true,
        subtree: true,
        attributes: true,
        attributeFilter: ["disabled", "label", "selected"],
      });

      this.rebuild();
      this.syncDisabled();
    }

    teardown() {
      if (!this._ready) return;
      this.close(false);
      this.abort.abort();
      this.observer?.disconnect();
      if (this.select) delete this.select.value;
      this.menu?.remove();
      this._ready = false;
    }

    enabledItems() {
      return this.enabled;
    }

    indexOf(value) {
      return this.enabled.findIndex((item) => item.value === value);
    }

    resetValue() {
      const blank = this.enabled.find((item) => item.value === "");
      return blank ? blank.value : (this.enabled[0] ? this.enabled[0].value : "");
    }

    currentLabel() {
      const items = readItems(this.select).filter((item) => item.type === "option");
      const match = items.find((item) => item.value === this.select.value);
      return match ? match.label : (items[0] ? items[0].label : "Select");
    }

    paint() {
      if (!this.valueEl) return;
      const text = this.currentLabel();
      this.valueEl.textContent = text;
      this.trigger.setAttribute("aria-label", this.label ? `${this.label}, ${text}` : text);
      const filter = this.variant === "filter";
      for (const el of this.optionsEl.querySelectorAll('[role="option"]')) {
        const selected = el.dataset.value === this.select.value;
        el.setAttribute("aria-selected", selected ? "true" : "false");
        const slot = el.querySelector(".abos-dropdown-check-slot");
        if (!slot) continue;
        slot.replaceChildren();
        if (filter && selected) slot.append(checkMark());
      }
      if (this.isOpen) {
        const current = this.enabled[this.highlight];
        this.trigger.setAttribute("aria-activedescendant", current ? current.id : "");
      }
    }

    rebuild() {
      const items = readItems(this.select);
      this.enabled = [];
      this.optionsEl.replaceChildren();
      let groupEl = null;
      let groupCount = 0;
      items.forEach((item) => {
        if (item.type === "group") {
          // APG grouped listbox: the category is a named group that owns its options.
          // The visible heading is presentation so assistive tech does not announce it as loose text.
          groupEl = document.createElement("div");
          groupEl.className = "abos-dropdown-group";
          groupEl.setAttribute("role", "group");
          const label = document.createElement("div");
          label.className = "abos-dropdown-group-label";
          label.id = `${this.listId}-group-${groupCount}`;
          label.setAttribute("role", "presentation");
          label.textContent = item.label;
          groupEl.setAttribute("aria-labelledby", label.id);
          groupEl.append(label);
          this.optionsEl.append(groupEl);
          groupCount += 1;
          return;
        }
        const index = this.enabled.length;
        const id = `${this.listId}-${index}`;
        const row = document.createElement("div");
        row.className = "abos-dropdown-option";
        row.setAttribute("role", "option");
        row.id = id;
        row.dataset.value = item.value;
        row.dataset.index = String(index);
        row.setAttribute("aria-disabled", item.disabled ? "true" : "false");
        if (this.variant === "filter") {
          const slot = document.createElement("span");
          slot.className = "abos-dropdown-check-slot";
          slot.setAttribute("aria-hidden", "true");
          row.append(slot);
        }
        const text = document.createElement("span");
        text.textContent = item.label;
        row.append(text);
        if (!item.disabled) {
          this.enabled.push({ value: item.value, label: item.label, id, el: row });
          row.addEventListener("pointermove", () => this.setHighlight(index));
          row.addEventListener("click", () => this.choose(item.value));
        }
        (groupEl || this.optionsEl).append(row);
      });
      const selected = this.indexOf(this.select.value);
      this.highlight = selected >= 0 ? selected : 0;
      this.paint();
      if (this.isOpen) this.setHighlight(this.highlight);
    }

    syncDisabled() {
      this.trigger.disabled = this.select.disabled;
      if (this.select.disabled && this.isOpen) this.close(false);
    }

    layer() {
      // Keep the menu inside the active presentation layer and outside the board's scroller.
      return this.closest("dialog, :fullscreen, .board-stage-present")
        || document.querySelector(".app-signed-in") || document.body;
    }

    place = () => {
      if (!this.isOpen) return;
      const rect = this.trigger.getBoundingClientRect();
      const menu = this.menu;
      const margin = 8;
      menu.style.position = "fixed";
      menu.style.minWidth = `${rect.width}px`;
      menu.style.maxWidth = `${Math.min(480, window.innerWidth - margin * 2)}px`;
      const width = Math.min(Math.max(rect.width, menu.offsetWidth), window.innerWidth - margin * 2);
      let left = rect.left;
      if (left + width > window.innerWidth - margin) left = window.innerWidth - margin - width;
      if (left < margin) left = margin;
      menu.style.left = `${left}px`;
      menu.style.width = `${width}px`;
      const below = window.innerHeight - rect.bottom;
      const want = Math.min(menu.scrollHeight, 384);
      if (below < want + margin && rect.top > below) {
        menu.style.top = "auto";
        menu.style.bottom = `${window.innerHeight - rect.top + 4}px`;
        menu.style.maxHeight = `${Math.max(160, rect.top - margin)}px`;
      } else {
        menu.style.bottom = "auto";
        menu.style.top = `${rect.bottom + 4}px`;
        menu.style.maxHeight = `${Math.max(160, below - margin)}px`;
      }
    };

    bindGlobal() {
      if (this.bound) return;
      this.bound = true;
      document.addEventListener("pointerdown", this.onPointer, true);
      document.addEventListener("keydown", this.onKey, true);
      window.addEventListener("resize", this.place);
      window.addEventListener("scroll", this.place, true);
    }

    unbindGlobal() {
      if (!this.bound) return;
      this.bound = false;
      document.removeEventListener("pointerdown", this.onPointer, true);
      document.removeEventListener("keydown", this.onKey, true);
      window.removeEventListener("resize", this.place);
      window.removeEventListener("scroll", this.place, true);
    }

    onPointer = (event) => {
      if (this.contains(event.target) || this.menu.contains(event.target)) return;
      this.close(false);
    };

    onKey = (event) => {
      if (!this.isOpen) return;
      const key = event.key;
      if (key === "Escape") {
        event.preventDefault();
        event.stopPropagation();
        this.close(true);
        return;
      }
      if (event.target !== this.trigger && !this.menu.contains(event.target)) return;
      if (key === "ArrowDown") this.move(1, event);
      else if (key === "ArrowUp") this.move(-1, event);
      else if (key === "Home") this.moveTo(0, event);
      else if (key === "End") this.moveTo(this.enabled.length - 1, event);
      else if (key === "Enter" || key === " ") {
        event.preventDefault();
        event.stopPropagation();
        this.chooseHighlighted();
      } else if (key === "Tab") {
        this.chooseHighlighted();
        this.close(false);
      } else if (key.length === 1 && !event.altKey && !event.ctrlKey && !event.metaKey) {
        this.typeahead(key);
      }
    };

    show(where) {
      if (!this.trigger || this.trigger.disabled || this.isOpen) return;
      for (const other of openMenus) if (other !== this) other.close(false);
      this.isOpen = true;
      openMenus.add(this);
      this.setAttribute("open", "");
      this.trigger.setAttribute("aria-expanded", "true");
      this.menu.hidden = false;
      this.layer().append(this.menu);
      const selected = this.indexOf(this.select.value);
      const index = where === "last" ? this.enabled.length - 1 : (selected >= 0 ? selected : 0);
      this.place();
      this.setHighlight(index);
      this.bindGlobal();
    }

    close(restoreFocus) {
      if (!this.isOpen) return;
      this.isOpen = false;
      openMenus.delete(this);
      this.removeAttribute("open");
      this.trigger.setAttribute("aria-expanded", "false");
      this.trigger.removeAttribute("aria-activedescendant");
      this.menu.hidden = true;
      this.append(this.menu);
      this.unbindGlobal();
      if (restoreFocus && this.trigger.isConnected) this.trigger.focus();
    }

    setHighlight(index) {
      if (!this.enabled.length) {
        this.highlight = 0;
        this.paint();
        return;
      }
      this.highlight = Math.max(0, Math.min(index, this.enabled.length - 1));
      const current = this.enabled[this.highlight];
      for (const el of this.optionsEl.querySelectorAll('[role="option"]')) {
        el.classList.toggle("is-highlight", el === current.el);
      }
      this.trigger.setAttribute("aria-activedescendant", current.id);
      current.el.scrollIntoView({ block: "nearest" });
    }

    move(step, event) {
      event.preventDefault();
      event.stopPropagation();
      if (!this.enabled.length) return;
      const next = this.highlight + step;
      this.setHighlight(Math.max(0, Math.min(next, this.enabled.length - 1)));
    }

    moveTo(index, event) {
      event.preventDefault();
      event.stopPropagation();
      this.setHighlight(index);
    }

    typeahead(char) {
      // Native select typeahead (Chromium TypeAhead, 1s window): the same letter
      // again cycles matches of that letter. A different letter extends the prefix
      // and the search includes the current row so the prefix can stay on it.
      const now = Date.now();
      if (this.typedAt && now - this.typedAt > 1000) this.typed = "";
      this.typedAt = now;
      const letter = char.toLowerCase();
      this.typed += letter;
      const count = this.enabled.length;
      if (!count) return;
      let prefix = this.typed;
      let offset = 1;
      if (this.repeatingChar && letter === this.repeatingChar) {
        prefix = letter;
      } else if (this.typed.length > 1) {
        this.repeatingChar = "";
        offset = 0;
      } else {
        this.repeatingChar = letter;
      }
      const start = this.highlight >= 0 ? this.highlight : 0;
      for (let step = 0; step < count; step += 1) {
        const index = (start + offset + step) % count;
        const item = this.enabled[index];
        const label = item.label.replace(/^[\s\u00a0]+/, "").toLowerCase();
        if (!label.startsWith(prefix)) continue;
        if (this.isOpen) this.setHighlight(index);
        else {
          this.highlight = index;
          this.commit(item.value);
        }
        return;
      }
    }

    chooseHighlighted() {
      const item = this.enabled[this.highlight];
      if (item) this.choose(item.value);
    }

    choose(value) {
      this.commit(value);
      this.close(true);
    }

    commit(value) {
      if (this.select.value === value) {
        this.paint();
        return;
      }
      this.select.value = value;
      this.select.dispatchEvent(new Event("input", { bubbles: true }));
      this.select.dispatchEvent(new Event("change", { bubbles: true }));
      this.paint();
    }
  }

  AbosDropdown.nextId = 1;
  customElements.define("abos-dropdown", AbosDropdown);

  function upgrade(select) {
    if (!(select instanceof HTMLSelectElement)) return;
    if (select.multiple || Number(select.size) > 1) return;
    if (select.closest("abos-dropdown, .canvas, .board-view")) return;
    const host = document.createElement("abos-dropdown");
    const variant = select.dataset.variant;
    if (variant) host.setAttribute("variant", variant);
    select.replaceWith(host);
    host.append(select);
  }

  function scan(node) {
    if (!node || node.nodeType !== 1) return;
    if (node.matches("select")) upgrade(node);
    if (node.matches("abos-dropdown, .canvas, .board-view")) return;
    node.querySelectorAll("select").forEach(upgrade);
  }

  const frame = document.querySelector(".app-signed-in");
  if (!frame) return;
  scan(frame);
  new MutationObserver((records) => {
    for (const record of records) {
      for (const node of record.addedNodes) scan(node);
    }
  }).observe(frame, { childList: true, subtree: true });
})();
