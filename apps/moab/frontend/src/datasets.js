// Pure helpers for the integration surface (#204): a dataset is one query's rows as the server staged them ({entity, fields, currency_field, rows, total, truncated, source}).
// Query-backed figures arrive as server reductions. Legacy payloads can still fold their rows.
// Amounts use scaled integers and retain their currency groups.
const SCALE = 6;
const TEN = 10n ** BigInt(SCALE);

export function toScaled(text) {
  const m = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(text).trim());
  if (!m) return null;
  const frac = (m[3] || "").slice(0, SCALE).padEnd(SCALE, "0");
  const value = BigInt(m[2]) * TEN + BigInt(frac);
  return m[1] ? -value : value;
}

export function fromScaled(value, minFraction = 2) {
  const negative = value < 0n;
  const abs = negative ? -value : value;
  const whole = (abs / TEN).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  let frac = (abs % TEN).toString().padStart(SCALE, "0").replace(/0+$/, "");
  frac = frac.padEnd(minFraction, "0");
  return `${negative ? "-" : ""}${whole}${frac ? `.${frac}` : ""}`;
}

const numeric = (type) => type === "decimal" || type === "integer";

// One cell, as text. A decimal carries its row's currency when the dataset has one; a missing value is a dash, never a zero.
export function cell(value, field, row, currencyField) {
  if (value === null || value === undefined || value === "") return "—";
  if (field.type === "boolean") return value ? "yes" : "no";
  if (field.type === "decimal") {
    const scaled = toScaled(value);
    const text = scaled === null ? String(value) : fromScaled(scaled);
    const code = currencyField && row[currencyField];
    return code ? `${text} ${code}` : text;
  }
  if (field.type === "integer") return Number(value).toLocaleString("en-US");
  return String(value);
}

export function displayDate(value) {
  return globalThis.ABOSLocalTime?.format(value) ?? value;
}

// A public share of a figure-only tile sends the folded figures and no source rows (`share_payload.py`).
// `scaled` is the scaled integer as a decimal string; revive it so compact format still divides it.
function preparedFigures(dataset, key) {
  const hit = dataset.figures && dataset.figures[key];
  if (!hit) return null;
  return hit.map((figure) => (figure.scaled == null ? figure : { ...figure, scaled: BigInt(figure.scaled) }));
}

// [{ currency, value (text), rows }] for a count / sum / max / min over a dataset. A dataset with a currency field yields one entry per currency present; otherwise one entry with
// currency "". Count has no currency split (a count of rows is a count of rows).
export function aggregate(dataset, kind, fieldName) {
  const prepared = preparedFigures(dataset, `${kind}|${fieldName || ""}`);
  if (prepared) return prepared;
  const rows = dataset.rows || [];
  if (kind === "count") return [{ currency: "", value: rows.length.toLocaleString("en-US"), rows: rows.length }];
  const field = (dataset.fields || []).find((f) => f.name === fieldName);
  if (!field || !numeric(field.type)) return [];
  const split = field.type === "decimal" && dataset.currency_field;
  const groups = new Map();
  for (const row of rows) {
    const raw = row[fieldName];
    if (raw === null || raw === undefined) continue; // a missing value is not zero: it is left out
    const scaled = toScaled(raw);
    if (scaled === null) continue;
    const key = split ? row[dataset.currency_field] || "" : "";
    const g = groups.get(key) || { currency: key, sum: 0n, max: null, min: null, rows: 0 };
    g.sum += scaled;
    g.max = g.max === null || scaled > g.max ? scaled : g.max;
    g.min = g.min === null || scaled < g.min ? scaled : g.min;
    g.rows += 1;
    groups.set(key, g);
  }
  const pick = { sum: (g) => g.sum, max: (g) => g.max, min: (g) => g.min }[kind];
  return [...groups.values()]
    .sort((a, b) => a.currency.localeCompare(b.currency))
    .map((g) => ({ currency: g.currency, value: field.type === "integer" ? Number(pick(g) / TEN).toLocaleString("en-US") : fromScaled(pick(g)), rows: g.rows, scaled: pick(g) }));
}

const order = (field, a, b) => {
  const values = field.values || [];
  if (values.length) {
    const at = (x) => (values.includes(x.label) ? values.indexOf(x.label) : values.length); // a value the schema does not list (none) sorts last
    return at(a) - at(b);
  }
  if (field.type === "date") return a.label < b.label ? -1 : a.label > b.label ? 1 : 0;
  return b.scaled - a.scaled > 0n ? 1 : b.scaled - a.scaled < 0n ? -1 : 0; // otherwise the biggest bar first
};

// The query layer sends one row per group, with each requested measure already reduced.
function preparedGroups(dataset, dimensions, specs, mode = "group") {
  const key = [mode, ...dimensions, ...specs.map((s) => `${s.aggregate}:${s.field || ""}`)].join("|");
  return dataset.groups?.[key];
}

// Bars for a BarChart: one panel per currency when the sum is of an amount that has one, else a single panel. Each bar: { label, value (text), scaled, share (0..1 of the panel's largest) }.
export function bars(dataset, categoryName, kind, valueName) {
  const category = (dataset.fields || []).find((f) => f.name === categoryName);
  if (!category) return [];
  const valueField = kind === "sum" ? (dataset.fields || []).find((f) => f.name === valueName) : null;
  if (kind === "sum" && (!valueField || !numeric(valueField.type))) return [];
  const split = kind === "sum" && valueField.type === "decimal" && dataset.currency_field;
  const panels = new Map();
  const prepared = preparedGroups(dataset, [categoryName], [{ aggregate: kind, field: valueName }]);
  for (const row of prepared ?? dataset.rows ?? []) {
    const label = row[categoryName] === null || row[categoryName] === undefined ? "none" : cell(row[categoryName], category, row, "");
    const currency = split ? row[dataset.currency_field] || "" : "";
    let amount = 1n * TEN;
    if (prepared) {
      if (row._values[0] === null) continue;
      amount = BigInt(row._values[0]);
    } else if (kind === "sum") {
      if (row[valueName] === null || row[valueName] === undefined) continue;
      amount = toScaled(row[valueName]);
      if (amount === null) continue;
    }
    const panel = panels.get(currency) || new Map();
    panel.set(label, (panel.get(label) || 0n) + amount);
    panels.set(currency, panel);
  }
  return [...panels.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([currency, panel]) => {
    const list = [...panel.entries()].map(([label, scaled]) => ({ label, scaled }));
    list.sort((a, b) => order(category, a, b));
    const top = list.reduce((m, b) => (b.scaled > m ? b.scaled : m), 0n);
    return {
      currency,
      bars: list.map((b) => ({
        label: b.label, scaled: b.scaled, share: top > 0n ? Number((b.scaled * 1000n) / top) / 1000 : 0,
        value: kind === "count" ? (b.scaled / TEN).toString() : valueField.type === "integer" ? Number(b.scaled / TEN).toLocaleString("en-US") : fromScaled(b.scaled),
      })),
    };
  });
}

// --- the display visualization set (#237): pie, stacked bars, scatter and the sparkline trends, over the same staged rows. Figures are computed here, from the rows, never from Lang;
// amounts stay scaled integers until they are drawn, and are never mixed across currencies (one panel per currency, as BarChart does).
export const MAX_SEGMENTS = 8; // the palette's size: beyond it the smallest are gathered into "other"
const OTHER = "other";

// A scaled value as a whole number, rounded half away from zero (an average of 1 and 2 is 2, not 1).
const roundedWhole = (scaled) => (scaled < 0n ? -((-scaled + TEN / 2n) / TEN) : (scaled + TEN / 2n) / TEN);
const toNumber = (scaled) => Number(scaled) / Number(TEN); // for drawing positions only; a figure shown as text is formatted from the scaled integer
const figureText = (field, kind, scaled) => (kind === "count" ? (scaled / TEN).toString() : field && field.type === "integer" ? Number(scaled / TEN).toLocaleString("en-US") : fromScaled(scaled));

// Slices for a PieChart: bars() grouped the same way, then only what is part of a whole: a zero or negative total is left out (and counted), and past MAX_SEGMENTS the smallest
// are gathered into "other". Each slice: { label, scaled, value (text), share (0..1 of the panel's whole) }. A panel: { currency, slices, total (text), omitted }.
export function slices(dataset, categoryName, kind, valueName) {
  const valueField = kind === "sum" ? (dataset.fields || []).find((f) => f.name === valueName) : null;
  return bars(dataset, categoryName, kind, valueName).map((panel) => {
    const positive = panel.bars.filter((b) => b.scaled > 0n);
    const omitted = panel.bars.length - positive.length;
    let list = positive.map((b) => ({ label: b.label, scaled: b.scaled }));
    if (list.length > MAX_SEGMENTS) {
      const sorted = [...list].sort((a, b) => (b.scaled > a.scaled ? 1 : b.scaled < a.scaled ? -1 : 0));
      const rest = sorted.slice(MAX_SEGMENTS - 1).reduce((sum, b) => sum + b.scaled, 0n);
      list = [...sorted.slice(0, MAX_SEGMENTS - 1), { label: OTHER, scaled: rest }];
    }
    const total = list.reduce((sum, b) => sum + b.scaled, 0n);
    return {
      currency: panel.currency, omitted, total: total > 0n ? figureText(valueField, kind, total) : "",
      slices: list.map((b) => ({ ...b, value: figureText(valueField, kind, b.scaled), share: total > 0n ? Number((b.scaled * 10000n) / total) / 10000 : 0 })),
    };
  }).filter((panel) => panel.slices.length > 0 || panel.omitted > 0);
}

// Bars for a StackedBarChart: one panel per currency (when summing an amount that has one); each row is a category, its segments one per sub-category value (the same colour
// down every row, so the legend is the panel's `keys`). Zero and negative amounts cannot be stacked: they are left out and counted. { currency, keys, rows: [{ label, scaled, total (text),
// share (0..1 of the panel's longest bar), segments: [{ key, scaled, value (text), width (0..1 of the panel's longest bar) }] }], omitted }.
export function stacks(dataset, categoryName, stackName, kind, valueName) {
  const category = (dataset.fields || []).find((f) => f.name === categoryName);
  const stack = (dataset.fields || []).find((f) => f.name === stackName);
  if (!category || !stack) return [];
  const valueField = kind === "sum" ? (dataset.fields || []).find((f) => f.name === valueName) : null;
  if (kind === "sum" && (!valueField || !numeric(valueField.type))) return [];
  const split = kind === "sum" && valueField.type === "decimal" && dataset.currency_field;
  const label = (row, name, field) => (row[name] === null || row[name] === undefined ? "none" : cell(row[name], field, row, ""));
  const panels = new Map();
  const prepared = preparedGroups(dataset, [categoryName, stackName], [{ aggregate: kind, field: valueName }], "stack");
  for (const row of prepared ?? dataset.rows ?? []) {
    const currency = split ? row[dataset.currency_field] || "" : "";
    let amount = 1n * TEN;
    if (prepared) {
      amount = row._values[0] === null ? 0n : BigInt(row._values[0]);
    } else if (kind === "sum") {
      if (row[valueName] === null || row[valueName] === undefined) continue;
      amount = toScaled(row[valueName]);
      if (amount === null) continue;
    }
    const panel = panels.get(currency) || { cells: new Map(), omitted: 0 };
    if (prepared) panel.omitted += row._omitted;
    if (amount <= 0n) { if (!prepared) panel.omitted += 1; panels.set(currency, panel); continue; }
    const bar = label(row, categoryName, category);
    const key = label(row, stackName, stack);
    const segments = panel.cells.get(bar) || new Map();
    segments.set(key, (segments.get(key) || 0n) + amount);
    panel.cells.set(bar, segments);
    panels.set(currency, panel);
  }
  return [...panels.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([currency, panel]) => {
    // the sub-categories, biggest overall first (or the schema's own order); past MAX_SEGMENTS the smallest become "other" in every row
    const byKey = new Map();
    for (const segments of panel.cells.values()) for (const [k, v] of segments) byKey.set(k, (byKey.get(k) || 0n) + v);
    let keys = [...byKey.entries()].map(([k, scaled]) => ({ label: k, scaled }));
    keys.sort((a, b) => order(stack, a, b));
    let folded = new Set();
    if (keys.length > MAX_SEGMENTS) {
      const bySize = [...keys].sort((a, b) => (b.scaled > a.scaled ? 1 : b.scaled < a.scaled ? -1 : 0));
      folded = new Set(bySize.slice(MAX_SEGMENTS - 1).map((k) => k.label));
      keys = [...bySize.slice(0, MAX_SEGMENTS - 1), { label: OTHER, scaled: 0n }];
    }
    const names = keys.map((k) => k.label);
    const rows = [...panel.cells.entries()].map(([name, segments]) => {
      const merged = new Map();
      for (const [k, v] of segments) { const into = folded.has(k) ? OTHER : k; merged.set(into, (merged.get(into) || 0n) + v); }
      const total = [...merged.values()].reduce((sum, v) => sum + v, 0n);
      return { label: name, scaled: total, merged };
    });
    rows.sort((a, b) => order(category, a, b));
    const top = rows.reduce((m, r) => (r.scaled > m ? r.scaled : m), 0n);
    return {
      currency, keys: names, omitted: panel.omitted,
      rows: rows.map((r) => ({
        label: r.label, scaled: r.scaled, total: figureText(valueField, kind, r.scaled), share: top > 0n ? Number((r.scaled * 1000n) / top) / 1000 : 0,
        segments: names.filter((k) => r.merged.has(k)).map((k) => ({ key: k, scaled: r.merged.get(k), value: figureText(valueField, kind, r.merged.get(k)), width: top > 0n ? Number((r.merged.get(k) * 10000n) / top) / 10000 : 0 })),
      })),
    };
  }).filter((panel) => panel.rows.length > 0 || panel.omitted > 0);
}

// Points for a ScatterPlot: one panel per currency when either field is an amount that has one. A row missing either value (or holding something that is not a number) is left out and
// counted. { currency, points: [{ x, y, xText, yText }], skipped }.
export function points(dataset, xName, yName) {
  const xField = (dataset.fields || []).find((f) => f.name === xName);
  const yField = (dataset.fields || []).find((f) => f.name === yName);
  if (!xField || !yField || !numeric(xField.type) || !numeric(yField.type)) return [];
  const split = (xField.type === "decimal" || yField.type === "decimal") && dataset.currency_field;
  const panels = new Map();
  for (const row of dataset.rows || []) {
    const currency = split ? row[dataset.currency_field] || "" : "";
    const panel = panels.get(currency) || { points: [], skipped: 0 };
    const x = row[xName] === null || row[xName] === undefined ? null : toScaled(row[xName]);
    const y = row[yName] === null || row[yName] === undefined ? null : toScaled(row[yName]);
    if (x === null || y === null) panel.skipped += 1;
    else panel.points.push({ x: toNumber(x), y: toNumber(y), xText: cell(row[xName], xField, row, ""), yText: cell(row[yName], yField, row, "") });
    panels.set(currency, panel);
  }
  return [...panels.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([currency, panel]) => ({ currency, ...panel }));
}

// The sparkline inside a StatTile: the same figure (count, or the sum / largest / smallest of a field) per value of a date field, oldest to newest, one run per currency as the tile's
// figures are. Fewer than two dates is no trend. [{ currency, values: [number] }].
export function trend(dataset, kind, fieldName, dateName) {
  const prepared = dataset.trends && dataset.trends[`${kind}|${fieldName || ""}|${dateName || ""}`];
  if (prepared) return prepared;
  const dateField = (dataset.fields || []).find((f) => f.name === dateName);
  if (!dateField || dateField.type !== "date") return [];
  const field = kind === "count" ? null : (dataset.fields || []).find((f) => f.name === fieldName);
  if (kind !== "count" && (!field || !numeric(field.type))) return [];
  const split = field && field.type === "decimal" && dataset.currency_field;
  const runs = new Map();
  for (const row of dataset.rows || []) {
    const day = row[dateName];
    if (day === null || day === undefined || day === "") continue;
    let amount = 1n * TEN;
    if (field) {
      if (row[fieldName] === null || row[fieldName] === undefined) continue;
      amount = toScaled(row[fieldName]);
      if (amount === null) continue;
    }
    const currency = split ? row[dataset.currency_field] || "" : "";
    const days = runs.get(currency) || new Map();
    const cur = days.get(day);
    days.set(day, cur === undefined ? amount : kind === "max" ? (amount > cur ? amount : cur) : kind === "min" ? (amount < cur ? amount : cur) : cur + amount);
    runs.set(currency, days);
  }
  return [...runs.entries()].sort(([a], [b]) => a.localeCompare(b))
    .map(([currency, days]) => ({ currency, values: [...days.entries()].sort(([a], [b]) => (a < b ? -1 : a > b ? 1 : 0)).map(([, v]) => toNumber(v)) }))
    .filter((run) => run.values.length >= 2);
}

// The sparkline inside a DataTable row: the row's own values of the named numeric fields, in the order named. A missing value is a gap (null), never a zero.
export function rowTrend(row, fieldNames) {
  return (fieldNames || []).map((name) => {
    if (row[name] === null || row[name] === undefined) return null;
    const scaled = toScaled(row[name]);
    return scaled === null ? null : toNumber(scaled);
  });
}

// --- the board library (#362): the same exact-decimal figures, for the board's widgets. Everything here reads the rows of ONE dataset (a query of the one answer), so two widgets reading the same
// dataset agree by construction; amounts stay scaled integers until drawn and are never mixed across currencies (one panel per currency, as everywhere above).

const COMPACT = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });

// A figure as text, in full or (format "compact") shortened: 1,234,567 -> 1.2M. `kind` count has no field; an integer field has no decimals; a decimal keeps its two.
export function figure(field, kind, scaled, format = "number") {
  if (format === "compact") return COMPACT.format(Number(scaled) / Number(TEN));
  return figureText(field, kind, scaled);
}

// One column's cell, with the column's own format (a compact figure keeps its row's currency code).
export function cellText(value, field, row, currencyField, format = "number") {
  if (format !== "compact" || !numeric(field.type) || value === null || value === undefined || value === "") return displayDate(cell(value, field, row, currencyField));
  const scaled = toScaled(value);
  if (scaled === null) return displayDate(cell(value, field, row, currencyField));
  const code = field.type === "decimal" && currencyField && row[currencyField];
  return code ? `${COMPACT.format(Number(scaled) / Number(TEN))} ${code}` : COMPACT.format(Number(scaled) / Number(TEN));
}

// Fold rows into one scaled number: a count of them, or the sum / largest / smallest of a field. A missing value is left out, never a zero. null when nothing was folded (no value at all).
function foldRows(rows, kind, valueName) {
  let seen = 0;
  let total = 0n;
  let best = null;
  for (const row of rows) {
    let amount = 1n * TEN;
    if (kind !== "count") {
      if (row[valueName] === null || row[valueName] === undefined) continue;
      amount = toScaled(row[valueName]);
      if (amount === null) continue;
    }
    seen += 1;
    total += amount;
    best = best === null || (kind === "max" ? amount > best : kind === "min" ? amount < best : false) ? amount : best;
  }
  if (seen === 0) return null;
  return kind === "count" || kind === "sum" ? total : best;
}

// Distinct raw dimension values can share a display label, such as null and "none".
function preparedValue(rows, kind, index) {
  return rows.reduce((result, row) => {
    const value = row._values[index];
    if (value === null) return result;
    const amount = BigInt(value);
    if (result === null) return amount;
    if (kind === "max") return amount > result ? amount : result;
    if (kind === "min") return amount < result ? amount : result;
    return result + amount;
  }, null);
}

// The currencies a set of series specs splits a dataset into: one panel per currency when any spec totals a decimal field of an entity that names one, else a single panel ("").
function panelRows(dataset, specs, rows = dataset.rows || []) {
  const fields = dataset.fields || [];
  const split = dataset.currency_field && specs.some((s) => s.aggregate !== "count" && (fields.find((f) => f.name === s.field) || {}).type === "decimal");
  if (!split) return [["", rows]];
  const by = new Map();
  for (const row of rows) {
    const currency = row[dataset.currency_field] || "";
    by.set(currency, [...(by.get(currency) || []), row]);
  }
  return [...by.entries()].sort(([a], [b]) => a.localeCompare(b));
}

// Specs are { name, aggregate, field }. Valid when a count, or a sum / max / min of a numeric field of the dataset.
function usable(dataset, specs) {
  const fields = dataset.fields || [];
  return specs.filter((s) => s.aggregate === "count" || numeric((fields.find((f) => f.name === s.field) || {}).type));
}

// Points for a TimeSeries: one panel per currency, the dates of the `by` field oldest to newest, one run of values per series (null where a date has no value for it).
// [{ currency, dates: [text], series: [{ name, values: [number | null], texts: [text | null], scaled: [bigint | null] }] }]. Fewer than two dates is no trend: `dates` still says what there is.
export function timeSeries(dataset, byName, specList) {
  const dateField = (dataset.fields || []).find((f) => f.name === byName);
  const specs = usable(dataset, specList);
  if (!dateField || dateField.type !== "date" || specs.length === 0) return [];
  const prepared = preparedGroups(dataset, [byName], specs);
  return panelRows(dataset, specs, prepared).map(([currency, rows]) => {
    const days = [...new Set(rows.map((r) => r[byName]).filter((d) => d !== null && d !== undefined && d !== ""))].sort();
    const byDay = new Map(days.map((d) => [d, []]));
    for (const row of rows) if (byDay.has(row[byName])) byDay.get(row[byName]).push(row);
    const fieldOf = (s) => (dataset.fields || []).find((f) => f.name === s.field);
    return {
      currency, dates: days,
      series: specs.map((s, index) => {
        const scaled = days.map((d) => prepared
          ? preparedValue(byDay.get(d), s.aggregate, index)
          : foldRows(byDay.get(d), s.aggregate, s.field));
        return { name: s.name, scaled, values: scaled.map((v) => (v === null ? null : toNumber(v))), texts: scaled.map((v) => (v === null ? null : figureText(fieldOf(s), s.aggregate, v))) };
      }),
    };
  }).filter((panel) => panel.dates.length > 0);
}

// Groups for Bars (and the rows of a Leaderboard): one panel per currency, a group per value of the category, one bar per series, the bars of a panel scaled to its largest.
// { currency, groups: [{ label, bars: [{ name, scaled | null, value (text), share (0..1) }], key (the first series' scaled, to rank by) }] }. A category with an enum order or dates keeps that order;
// otherwise the biggest first.
export function grouped(dataset, categoryName, specList) {
  const category = (dataset.fields || []).find((f) => f.name === categoryName);
  const specs = usable(dataset, specList);
  if (!category || specs.length === 0) return [];
  const fieldOf = (s) => (dataset.fields || []).find((f) => f.name === s.field);
  const prepared = preparedGroups(dataset, [categoryName], specs);
  return panelRows(dataset, specs, prepared).map(([currency, rows]) => {
    const labels = new Map();
    for (const row of rows) {
      const label = row[categoryName] === null || row[categoryName] === undefined ? "none" : cell(row[categoryName], category, row, "");
      labels.set(label, [...(labels.get(label) || []), row]);
    }
    const groups = [...labels.entries()].map(([label, members]) => ({ label, scaled: specs.map((s, index) => prepared
      ? preparedValue(members, s.aggregate, index)
      : foldRows(members, s.aggregate, s.field)) }));
    groups.sort((a, b) => order(category, { label: a.label, scaled: a.scaled[0] ?? 0n }, { label: b.label, scaled: b.scaled[0] ?? 0n }));
    const top = groups.reduce((m, g) => g.scaled.reduce((mm, v) => (v !== null && v > mm ? v : mm), m), 0n);
    return {
      currency,
      groups: groups.map((g) => ({
        label: g.label, key: g.scaled[0] ?? 0n,
        bars: specs.map((s, i) => ({ name: s.name, scaled: g.scaled[i], value: g.scaled[i] === null ? "—" : figureText(fieldOf(s), s.aggregate, g.scaled[i]), share: g.scaled[i] !== null && top > 0n && g.scaled[i] > 0n ? Number((g.scaled[i] * 1000n) / top) / 1000 : 0 })),
      })),
    };
  }).filter((panel) => panel.groups.length > 0);
}

// A Leaderboard's rows: grouped() with one series, biggest first, the top `limit` (ten), each with its rank. Sums of different currencies are different panels.
export function ranking(dataset, categoryName, aggregate, fieldName, limit = 10) {
  return grouped(dataset, categoryName, [{ name: "value", aggregate, field: fieldName }]).map((panel) => {
    const sorted = [...panel.groups].sort((a, b) => (b.key > a.key ? 1 : b.key < a.key ? -1 : 0));
    return { currency: panel.currency, omitted: Math.max(0, sorted.length - limit), rows: sorted.slice(0, limit).map((g, i) => ({ rank: i + 1, label: g.label, value: g.bars[0].value, share: g.bars[0].share })) };
  });
}

// Totals for a Table's columns that declare one: sum or average of the rows shown, never across currencies (a decimal column of an entity with a currency totals once per currency).
// { [field name]: [{ currency, value (text) }] }
export function totals(dataset, columns) {
  const out = {};
  for (const c of columns) {
    if (!c.total) continue;
    const field = (dataset.fields || []).find((f) => f.name === c.field);
    if (!field || !numeric(field.type)) continue;
    const prepared = dataset.column_totals?.[`${c.total}|${c.field}`];
    const parts = prepared ?? aggregate(dataset, "sum", c.field);
    out[c.field] = parts.map((p) => {
      const scaled = BigInt(p.scaled);
      const value = c.total === "average" && !prepared && p.rows > 0 ? scaled / BigInt(p.rows) : scaled;
      const text = c.format === "compact" ? COMPACT.format(Number(value) / Number(TEN))
        : c.total === "sum" ? p.value
        : field.type === "integer" ? Number(roundedWhole(value)).toLocaleString("en-US") : fromScaled(value);
      return { currency: p.currency, value: text };
    });
  }
  return out;
}

// Sort a table's rows by one field, ascending or descending: numbers as numbers, dates and text in order; a missing value is last either way.
export function sortRows(rows, field, direction) {
  if (!field) return rows;
  const sign = direction === "desc" ? -1 : 1;
  const key = (row) => {
    const v = row[field.name];
    if (v === null || v === undefined || v === "") return null;
    return field.type === "decimal" ? toScaled(v) : field.type === "integer" ? BigInt(Math.trunc(Number(v))) : field.type === "boolean" ? (v ? 1n : 0n) : String(v).toLowerCase();
  };
  return [...rows].sort((a, b) => {
    const x = key(a), y = key(b);
    if (x === null || y === null) return x === y ? 0 : x === null ? 1 : -1;
    return (x < y ? -1 : x > y ? 1 : 0) * sign;
  });
}

export const TABLE_PAGE = 10; // rows a board table shows at a time (the catalog's own default)

// The values a picker offers for one string or enum field, from the rows it was given: the schema's own order for an enum, otherwise alphabetical; a missing value is not a choice. The server lists them
// from the snapshot with the other choices left off (a picker must not lose its other values the moment one is chosen); this is the same reading of rows, for a board that came with none.
export const MAX_CHOICES = 50;
export function choices(dataset, fieldName) {
  const spec = (dataset?.fields || []).find((f) => f.name === fieldName);
  const present = new Set((dataset?.rows || []).map((r) => r[fieldName]).filter((v) => typeof v === "string" && v !== ""));
  const declared = ((spec && spec.values) || []).filter((v) => present.has(v));
  const rest = [...present].filter((v) => !declared.includes(v)).sort((a, b) => a.toLowerCase().localeCompare(b.toLowerCase()));
  return [...declared, ...rest].slice(0, MAX_CHOICES);
}
