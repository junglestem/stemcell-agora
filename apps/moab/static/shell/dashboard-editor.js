(function () {
  const form = document.getElementById("dashboard-editor");
  const dialog = document.getElementById("dashboard-inspector");
  const inspector = document.getElementById("dashboard-component-form");
  const preview = document.getElementById("dashboard-preview");
  const previewStatus = document.getElementById("dashboard-preview-status");
  const save = document.getElementById("dashboard-save");
  const saveStatus = document.getElementById("dashboard-save-status");
  const { draft, sources, components } = JSON.parse(document.getElementById("dashboard-editor-data").textContent);
  let key = draft?.key;
  let binding = draft?.binding || "exact";
  const queries = draft?.tree ? draft.spec.queries : [];
  const newQueries = new WeakSet();
  for (const query of queries) query.integration ||= draft.spec.keys[0];
  const root = draft?.tree || { name: "Dashboard", args: [[{ name: "Section", args: ["", []] }]] };
  let selected = root;
  const structure = new Set(["Section", "Row", "Card"]);
  const paletteIcon = document.getElementById("dashboard-palette-icon");

  function element(tag, parent, text) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    parent.append(node);
    return node;
  }

  function button(parent, text, click, className = "shell-ghost") {
    const control = element("button", parent, text);
    control.type = "button";
    control.className = className;
    control.addEventListener("click", click);
    return control;
  }

  function dropdown(parent, label, choices, value, change, placeholder) {
    const field = element("label", parent, label);
    const select = element("select", element("abos-dropdown", field));
    const options = placeholder ? [["", placeholder], ...choices] : choices;
    if (value && !options.some(([id]) => id === value)) options.push([value, value]);
    for (const [id, text] of options) element("option", select, text).value = id;
    select.value = value ?? "";
    select.addEventListener("change", () => change(select.value));
  }

  function walk(node, parent = null, index = -1, inherited = null) {
    const prop = components[node.name].findIndex(item => item.type === "dataset_ref");
    const current = prop < 0 ? inherited : queries.find(item => item.id === node.args[prop]);
    const entries = [{ node, parent, index, query: current }];
    node.args.forEach((arg, i) => {
      for (const child of Array.isArray(arg) ? arg : [arg]) {
        if (child && typeof child === "object") entries.push(...walk(child, node, i, current));
      }
    });
    return entries;
  }

  function title(node) {
    const index = components[node.name].findIndex(prop => prop.name === "title" || prop.name === "label");
    return node.args[index] || node.name;
  }

  function add(name, parent, index) {
    const args = components[name].map(prop => {
      if (prop.type === "children") return [];
      if (prop.name === "width") return "full";
      if (prop.type === "enum" && prop.required) return prop.values[0];
      if (prop.type === "text" && prop.required) return name === "Section" ? "" : name;
      return null;
    });
    const node = { name, args };
    if (components[parent.name][index].type === "part") {
      parent.args[index] = node;
    } else {
      const siblings = parent.args[index] ||= [];
      if (name === "FilterBar" || name === "Kpis") siblings.unshift(node);
      else siblings.push(node);
    }
    selected = node;
    changed(true);
  }

  function siblings(entry) {
    return entry.parent?.args[entry.index];
  }

  function detach(entry) {
    const list = siblings(entry);
    if (Array.isArray(list)) list.splice(list.indexOf(entry.node), 1);
    else entry.parent.args[entry.index] = null;
  }

  function move(entry, parent, index, order) {
    detach(entry);
    parent.args[index].splice(order, 0, entry.node);
    changed(true);
  }

  function placement(entry, entries) {
    const { node, parent, index } = entry;
    const list = siblings(entry);
    if (node.name === "Card" || node.name === "Kpi" || node.name === "Row") {
      const sections = entries.filter(item => item.node.name === "Section").map(item => item.node);
      const containers = section => node.name === "Row" ? [section] :
        section.args[1].filter(row => row.name === (node.name === "Card" ? "Row" : "Kpis"));
      const section = node.name === "Row" ? parent : sections.find(item => item.args[1].includes(parent));
      const available = sections.filter(item => containers(item).length);
      dropdown(inspector, "Section", available.map((item, i) => [String(i), title(item)]),
        String(available.indexOf(section)), value => {
          const destination = containers(available[Number(value)])[0];
          move(entry, destination, node.name === "Row" ? 1 : 0, destination.args[node.name === "Row" ? 1 : 0].length);
        });
      if (node.name === "Card") {
        const rows = containers(section);
        dropdown(inspector, "Row", rows.map((row, i) => [String(i), `Row ${i + 1}`]),
          String(rows.indexOf(parent)), value => move(entry, rows[Number(value)], 0, rows[Number(value)].args[0].length));
      }
    }
    if (Array.isArray(list) && list.length > 1 && !["FilterBar", "Kpis"].includes(node.name)) {
      const positions = list.flatMap((item, i) => ["FilterBar", "Kpis"].includes(item.name) ? [] : [[String(i), String(i + 1)]]);
      dropdown(inspector, "Order", positions, String(list.indexOf(node)),
        value => move(entry, parent, index, Number(value)));
    }
  }

  function schema(query) {
    return sources.find(source => source.key === query?.integration)?.datasets.find(dataset => dataset.name === query.entity);
  }

  function bind(node, index, integration, entity, existing) {
    let query = existing || queries.find(item => item.integration === integration && item.entity === entity && !item.where?.length && !item.order_by?.length);
    if (!query) {
      let id = "data";
      while (queries.some(item => item.id === id)) id += "_";
      query = { id, integration, entity, select: [], limit: 100 };
      queries.push(query);
      newQueries.add(query);
    }
    node.args[index] = query.id;
    changed(true);
  }

  function bindingFields(node, index, query) {
    const source = sources.find(item => item.key === query?.integration);
    dropdown(inspector, "Integration", sources.map(item => [item.key, item.label]), source?.key, value => {
      if (!value) {
        node.args[index] = null;
        changed(true);
      } else {
        const chosen = sources.find(item => item.key === value);
        bind(node, index, value, chosen.datasets[0]?.name);
      }
    }, "Choose integration");
    if (!source) return;
    const choices = source.datasets.map(item => [item.name, item.name]);
    dropdown(inspector, "Dataset", choices, query.entity,
      value => bind(node, index, source.key, value));
    const bindings = queries.filter(item => item.integration === source.key && item.entity === query.entity);
    if (bindings.length > 1) {
      dropdown(inspector, "Query", bindings.map(item => [item.id, item.id]), query.id,
        value => bind(node, index, source.key, query.entity, bindings.find(item => item.id === value)));
    }
  }

  function palette(parent, index, label, names) {
    const rows = element("fieldset", inspector);
    element("legend", rows, label);
    const choices = names.filter(name => !structure.has(name));
    for (const name of names.filter(name => structure.has(name))) {
      button(rows, `Add ${name}`, () => add(name, parent, index));
    }
    if (!choices.length) return;
    let choice;
    const controls = choices.map(name => {
      const control = button(rows, "", () => {
        choice = name;
        for (const row of controls) row.setAttribute("aria-pressed", String(row === control));
        insert.disabled = false;
      }, "src");
      control.setAttribute("aria-pressed", "false");
      control.append(paletteIcon.content.cloneNode(true));
      element("span", control, name.replace(/([a-z])([A-Z])/g, "$1 $2")).className = "src-label";
      return control;
    });
    const insert = button(rows, "Add component", () => add(choice, parent, index));
    insert.disabled = true;
  }

  function renderInspector() {
    const entries = walk(root);
    const entry = entries.find(item => item.node === selected);
    const previous = document.activeElement?.closest("[data-editor-focus]")?.getAttribute("data-editor-focus");
    inspector.replaceChildren();
    dropdown(inspector, "Component", entries.map(({ node }, i) => [String(i), `${i + 1}. ${title(node)}`]),
      String(entries.indexOf(entry)), value => {
        selected = entries[Number(value)].node;
        renderInspector();
      });
    placement(entry, entries);
    const { node, query } = entry;
    if (node === root && binding === "open" && draft?.binding === "open") {
      const current = queries[0]?.integration;
      dropdown(inspector, "Integration", sources.map(item => [item.key, item.label]), current, value => {
        for (const item of queries) item.integration = value;
        changed(true);
      }, "Choose integration");
    }
    components[node.name].forEach((prop, index) => {
      const value = node.args[index];
      const label = prop.name === "width" ? "Card span" : prop.name.replace(/([A-Z])/g, " $1").replace(/^./, ch => ch.toUpperCase());
      const change = next => {
        node.args[index] = next;
        changed(false);
      };
      if (prop.type === "children" || prop.type === "part") {
        if (prop.type === "part" && value) return;
        const options = prop.holds.filter(name => !["FilterBar", "Kpis"].includes(name) || !value?.some(item => item.name === name));
        if (node.name === "Card" && value?.length) return;
        if (!options.length) return;
        palette(node, index, label, options);
      } else if (prop.type === "dataset_ref") {
        bindingFields(node, index, query);
      } else if (prop.type === "enum") {
        dropdown(inspector, label, prop.values.map(item => [item, item]),
          value ?? (prop.name === "width" ? "half" : null), next => change(next || null), "Default");
      } else if (prop.type === "field_ref") {
        const options = (schema(query)?.fields || []).filter(item => !prop.field_types || prop.field_types.includes(item.type));
        dropdown(inspector, label, options.map(item => [item.name, item.name]), value,
          next => change(next || null), "Choose field");
      } else if (prop.type === "text") {
        const input = element("input", element("label", inspector, label));
        input.value = value ?? "";
        input.addEventListener("input", () => change(input.value));
      }
    });
    if (entry.parent) {
      const remove = document.getElementById("dashboard-component-remove").content.firstElementChild.cloneNode(true);
      const name = title(node);
      remove.title = `Remove ${name}`;
      remove.setAttribute("aria-label", remove.title);
      remove.addEventListener("click", () => {
        const { parent, index } = entry;
        const list = siblings(entry);
        const position = Array.isArray(list) ? list.indexOf(node) : null;
        detach(entry);
        selected = parent;
        changed(true);
        window.abosUndo(`Removed ${name} from the dashboard.`, () => {
          const destination = parent.args[index];
          if (!walk(root).some((item) => item.node === parent)) throw new Error("The parent component was removed");
          if (Array.isArray(destination)) {
            const singleton = node.name === "FilterBar" || node.name === "Kpis";
            if ((parent.name === "Card" && destination.length) || (singleton && destination.some((item) => item.name === node.name))) {
              throw new Error("A replacement component already occupies this position");
            }
            destination.splice(position, 0, node);
          } else {
            if (destination) throw new Error("A replacement component already occupies this position");
            parent.args[index] = node;
          }
          selected = node;
          changed(true);
        }, dialog);
      });
      inspector.append(remove);
    }
    Array.from(inspector.querySelectorAll("label,input,button")).forEach((control, index) => {
      control.setAttribute("data-editor-focus", String(index));
    });
    if (dialog.open) {
      queueMicrotask(() => {
        const target = inspector.querySelector(`[data-editor-focus="${previous}"]`);
        (target?.querySelector(".abos-dropdown-trigger") || target ||
          inspector.querySelector(".abos-dropdown-trigger"))?.focus();
      });
    }
  }

  function boardSpec() {
    const lines = [];
    let counter = 0;
    function nextName() {
      let value = ++counter;
      let suffix = "";
      while (value) {
        value -= 1;
        suffix = String.fromCharCode(97 + value % 26) + suffix;
        value = Math.floor(value / 26);
      }
      return "component_" + suffix;
    }
    function serialize(value, rootName) {
      if (Array.isArray(value)) return "[" + value.map(item => serialize(item)).join(", ") + "]";
      if (value && typeof value === "object") {
        const name = rootName || nextName();
        const args = value.args.map(item => item ?? null);
        while (args.length && args.at(-1) === null) args.pop();
        const line = `${name} = ${value.name}(${Array.from(args, item => serialize(item)).join(", ")})`;
        if (rootName) lines.unshift(line);
        else lines.push(line);
        return name;
      }
      return typeof value === "string" ? JSON.stringify(value).replace(/\\r/g, "\\n") : JSON.stringify(value ?? null);
    }
    serialize(root, "root");
    const fields = new Map();
    for (const { node, query } of walk(root)) {
      if (!query) continue;
      if (!fields.has(query)) fields.set(query, new Set(newQueries.has(query) ? [] : query.select));
      components[node.name].forEach((prop, index) => {
        if (prop.type === "field_ref" && node.args[index]) fields.get(query).add(node.args[index]);
      });
    }
    const active = [...fields.keys()];
    const keys = [...new Set(active.map(query => query.integration).filter(Boolean))];
    return {
      keys, lang: lines.join("\n") + "\n", summary: draft?.spec.summary || "",
      queries: active.map(item => {
        const { integration, ...query } = item;
        const selectedFields = [...fields.get(item)];
        const firstField = schema(item)?.fields[0]?.name;
        return {
          ...query,
          select: selectedFields.length ? selectedFields : [firstField].filter(Boolean),
          ...(keys.length > 1 ? { integration } : {}),
        };
      }),
    };
  }

  async function send(action, { signal, spec = boardSpec(), params } = {}) {
    const response = await fetch(form.action, {
      method: "POST", signal,
      headers: { "Content-Type": "application/json", "X-CSRFToken": form.elements.csrfmiddlewaretoken.value },
      body: JSON.stringify({
        action, key, binding, spec, params, title: form.elements.title.value,
        audience: new FormData(form).getAll("audience"),
      }),
    });
    const payload = await response.json();
    if (!response.ok) throw new Error(payload.error || "The dashboard could not be processed.");
    return payload;
  }

  let timer;
  let pending;
  function changed(redraw) {
    if (redraw) renderInspector();
    clearTimeout(timer);
    pending?.abort();
    previewStatus.textContent = "Updating preview…";
    timer = setTimeout(async () => {
      const request = new AbortController();
      pending = request;
      try {
        const spec = boardSpec();
        const signal = request.signal;
        const payload = await send("preview", { spec, signal });
        if (signal.aborted) return;
        window.MoabCanvas.mount(preview, payload, {
          refreshMs: 0,
          rerun: params => send("preview", { spec, params, signal }),
        });
        previewStatus.textContent = "";
      } catch (error) {
        if (request.signal.aborted) return;
        window.MoabCanvas.unmount(preview);
        previewStatus.textContent = error.message;
      }
    }, 350);
  }

  const bindingButtons = form.querySelectorAll("[data-binding]");
  function showBinding() {
    for (const control of bindingButtons) control.setAttribute("aria-pressed", String(control.dataset.binding === binding));
  }
  for (const control of bindingButtons) control.addEventListener("click", () => {
    binding = control.dataset.binding;
    showBinding();
    changed(false);
  });
  document.getElementById("dashboard-components").addEventListener("click", () => {
    renderInspector();
    dialog.showModal();
  });
  form.addEventListener("submit", async event => {
    event.preventDefault();
    save.disabled = true;
    saveStatus.textContent = "Saving…";
    try {
      const { template } = await send("save");
      key = template.id;
      const url = new URL(location.href);
      url.searchParams.set("template", key);
      history.replaceState(null, "", url);
      form.action = url;
      const picker = document.getElementById("dashboard-template");
      let option = Array.from(picker.options).find(item => item.value === key);
      if (!option) {
        option = element("option", picker);
        option.value = key;
      }
      option.textContent = `${template.title} · v${template.version}`;
      picker.value = key;
      save.textContent = "Save as new version";
      saveStatus.textContent = `Saved version ${template.version}.`;
    } catch (error) {
      saveStatus.textContent = error.message;
    } finally {
      save.disabled = false;
    }
  });
  showBinding();
  if (draft?.tree) changed(false);
  else previewStatus.textContent = "Add a bound component to preview the dashboard.";
})();
