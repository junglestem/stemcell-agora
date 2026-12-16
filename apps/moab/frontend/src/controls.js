// Interactive controls (#238): the parameters of a saved view's bound query, kept apart from the Lang they change. The browser never holds a query or a Lang copy to edit: it holds the
// PARAMETERS the viewer chose ({window, hidden, filters, group_by, period}) and sends them to the server, which applies them to the saved-view binding and answers with a fresh composed view.

// The windows a range selector offers: ids the time domain resolves (a contract test holds this list against the server's vocabulary).
export const RANGE_PRESETS = [["hour", "Hour"], ["last_six_hours", "6 hours"], ["day", "Day"], ["week", "Week"]];

const present = (v) => (Array.isArray(v) ? v.length > 0 : v && typeof v === "object" ? Object.keys(v).length > 0 : v !== "" && v != null);

// `patch` changes some parameters: a scalar or list replaces its key; filters and select (a value picked in a widget, #362 WS9) merge per query and field; group_by and period merge per query; range
// replaces a query's {from, to}. An empty choice clears its parameter ("all"). A field chosen in a filter and picked in a widget cannot be both: the later choice replaces the earlier.
const PER_FIELD = ["filters", "select"];
const PER_QUERY = ["group_by", "period", "range"];

export function mergeParams(params, patch) {
  const next = { ...params };
  for (const [key, value] of Object.entries(patch)) {
    if ((PER_FIELD.includes(key) || PER_QUERY.includes(key)) && value && typeof value === "object") {
      const merged = { ...(next[key] || {}) };
      for (const [alias, change] of Object.entries(value)) {
        if (PER_FIELD.includes(key)) {
          const fields = { ...(merged[alias] || {}), ...change };
          for (const f of Object.keys(fields)) if (!present(fields[f])) delete fields[f];
          if (Object.keys(fields).length) merged[alias] = fields; else delete merged[alias];
        } else if (key === "range") {
          const ends = Object.fromEntries(Object.entries(change || {}).filter(([, day]) => present(day)));
          if (Object.keys(ends).length) merged[alias] = ends; else delete merged[alias];
        } else if (present(change)) merged[alias] = change;
        else delete merged[alias];
      }
      next[key] = merged;
    } else {
      next[key] = value;
    }
    if (!present(next[key])) delete next[key];
  }
  for (const [chosen, other] of [["select", "filters"], ["filters", "select"]]) {  // the choice made in this change wins over the other kind on the same field
    for (const [alias, fields] of Object.entries((patch[chosen] && typeof patch[chosen] === "object" && patch[chosen]) || {})) {
      for (const f of Object.keys(fields || {})) {
        if (!present(fields[f]) || !next[other] || !next[other][alias]) continue;
        const rest = { ...next[other][alias] };
        delete rest[f];
        next[other] = { ...next[other] };
        if (Object.keys(rest).length) next[other][alias] = rest; else delete next[other][alias];
        if (!Object.keys(next[other]).length) delete next[other];
      }
    }
  }
  return next;
}

// The board's own choices (#362): what is filtering it, for the chips and "clear all". Window, hidden and group_by belong to other controls and are not a board's filters.
export const BOARD_KEYS = ["period", "range", "filters", "select"];

// Every value picked in a widget, as chips: [{ alias, field, value }].
export function picks(params) {
  return Object.entries(params.select || {}).flatMap(([alias, fields]) => Object.entries(fields).map(([field, value]) => ({ alias, field, value })));
}

// How many choices are narrowing the board.
export function activeCount(params) {
  return BOARD_KEYS.reduce((n, key) => n + Object.values(params[key] || {}).reduce((m, v) => m + (v && typeof v === "object" ? (key === "range" ? 1 : Object.keys(v).length) : 1), 0), 0);
}

// The patch that clears every one of the board's choices (merged with `mergeParams`, so each empty value removes its parameter).
export function clearPatch(params) {
  const patch = {};
  for (const key of BOARD_KEYS) {
    const asked = params[key] || {};
    if (!Object.keys(asked).length) continue;
    patch[key] = Object.fromEntries(Object.entries(asked).map(([alias, v]) => [alias, PER_FIELD.includes(key) ? Object.fromEntries(Object.keys(v).map((f) => [f, ""])) : key === "range" ? {} : ""]));
  }
  return patch;
}

// What a series toggle shows for an endpoint it names, which has no chart of its own once it is hidden: the endpoint's own words, without its domain.
export function seriesName(key) {
  return String(key).split(".").slice(1).join(" · ") || String(key);
}

// Toggle one series in a hidden list.
export function toggleHidden(hidden, key) {
  const list = hidden || [];
  return list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
}
