import { EmptyState, noData, noRows } from "./empty-state.jsx";
// React renderers for the Moab Lang dialect. Every fact-bound component shows each bound fact's
// age and mode (U2). Values come from the resolved-facts payload, never from Lang.
import React, { createContext, useContext, useEffect, useId, useState } from "react";
import { useRenderNode } from "@openuidev/react-lang";
import { displayAge } from "./facts-state.js";
import { aggregate, bars, cellText, displayDate, points, rowTrend, slices, stacks, trend } from "./datasets.js";
import { RANGE_PRESETS, seriesName, toggleHidden } from "./controls.js";

export const FactsContext = createContext({ facts: {}, families: {}, series: {}, logs: {}, checkNow: null, busy: {} });

export function chartDatum(label, value) {
  return { "data-chart-label": label, "data-chart-value": value };
}

export function formatAge(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 5) return "just now";
  if (s < 90) return `${s}s ago`;
  if (s < 5400) return `${Math.round(s / 60)}m ago`;
  if (s < 172800) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

function useTick() {
  const [, setN] = useState(0);
  useEffect(() => {
    const id = setInterval(() => setN((n) => n + 1), 5000);
    return () => clearInterval(id);
  }, []);
}

// The integration surface (#204): each query's staged rows, by the id Lang names them with. A dataset's provenance is its source fact's, shown like any fact's.
export const DatasetsContext = createContext({});

// Interactive controls (#238): `params` are the parameters of the saved view's bound query the viewer has chosen so far; `change(patch)` sends a change to the server, which re-runs the
// view with it. `change` is null when the view has no saved-view binding to re-run (nothing to send a change to): the control then shows its state and is disabled. No control holds a query.
export const ControlsContext = createContext({ params: {}, change: null, pending: false, error: "", options: {} });  // `options`: the values a SelectFilter lists, {query: {field: [values]}}, read by the server from the snapshot the widgets read (#362, WS9)

export function useControls() {
  return useContext(ControlsContext);
}

// One control's frame: its label, its buttons, and what a re-run is doing. A control that cannot re-run says so instead of silently doing nothing.
function ControlFrame({ label, kind, children }) {
  const { change, pending, error } = useControls();
  return (
    <section className={`moab-card moab-control moab-control-${kind}`} aria-busy={pending || undefined}>
      <div className="moab-row"><strong>{label}</strong>{pending ? <span className="moab-muted">updating…</span> : null}{!change ? <span className="moab-muted">sign in to change this view</span> : null}</div>
      <div className="moab-control-body">{children}</div>
      {error ? <div role="alert" className="moab-errors">{error}</div> : null}
    </section>
  );
}

export function useDataset(alias) {
  const datasets = useContext(DatasetsContext);
  useTick();
  const dataset = datasets[alias];
  if (!dataset) return { dataset: null, f: { ref: alias, fact: null } };
  const source = dataset.source;
  const label = dataset.integration ? dataset.integration.display_name : "";  // an answer over several selected integrations (#285): each dataset says whose data it is, so its freshness never reads as another source's
  if (source && source.outcome === "unavailable") {
    return { dataset, f: { ref: source.ref || alias, fact: null, label, unavailable: source.error || "This source is unavailable." } };
  }
  if (!source) return { dataset, f: { ref: alias, fact: null, label } }; // nothing staged for this entity yet
  const now = Date.now();
  const age = displayAge(source.age_seconds, dataset._receivedAt, now);
  const attempt = source.attempt || null;
  const attemptAge = attempt ? displayAge(attempt.age_seconds, dataset._receivedAt, now) : null;
  const fact = { ref: source.ref, mode: source.mode, observed_at: source.observed_at, no_value: Boolean(source.no_value), attempt, statement: source.statement || "" };
  return { dataset, f: { ref: source.ref, fact, age, attemptAge, stale: Boolean(source.stale), label } };
}

export function Coverage({ dataset }) {
  if (!dataset || !dataset.truncated) return null;
  return <div className="moab-muted">showing the first {dataset.rows.length.toLocaleString("en-US")} of {dataset.total.toLocaleString("en-US")} matching rows; figures cover the rows shown</div>;
}

function resolveFact(ctx, ref) {
  const fact = ctx.facts[ref];
  if (!fact || fact.empty) return { ref, fact: null };
  const now = Date.now();
  // `age` is the age of the VALUE shown (its own observation); `attemptAge` is the latest attempt's, kept separate.
  // Both are measured from THIS fact's receipt time (fact._receivedAt), never a shared clock.
  const age = displayAge(fact.age_seconds, fact._receivedAt, now);
  const attemptAge = fact.attempt ? displayAge(fact.attempt.age_seconds, fact._receivedAt, now) : null;
  const stale = fact.cadence_seconds && age != null ? age > fact.cadence_seconds * 2 : false;
  return { ref, fact, age, attemptAge, stale };
}

function useFact(ref) {
  const ctx = useContext(FactsContext);
  useTick();
  return resolveFact(ctx, ref);
}

function useFacts(refs) {
  const ctx = useContext(FactsContext);
  useTick();
  return (refs || []).map((r) => resolveFact(ctx, r));
}

// A series as the payload carries it ("<endpoint>@<window>"), in the shape Provenance reads: its age is the newest point's, its
// mode that point's, aged from this series' own receipt like every other fact. An empty series has no value to date.
function useSeries(ref, window) {
  const ctx = useContext(FactsContext);
  useTick();
  const series = (ctx.series || {})[`${ref}@${window}`];
  if (!series) return { ref, series: null, fact: null };
  const age = displayAge(series.age_seconds, series._receivedAt, Date.now());
  const stale = series.cadence_seconds && age != null ? age > series.cadence_seconds * 2 : false;
  const fact = series.empty ? null : { ref, mode: series.mode, observed_at: series.observed_at, no_value: false, attempt: null };
  return { ref, series, fact, age, attemptAge: null, stale };
}

// Several series in one window (a MultiSeriesChart): each resolved exactly as useSeries resolves one.
function useSeriesList(refs, window) {
  const ctx = useContext(FactsContext);
  useTick();
  return (refs || []).map((ref) => {
    const series = (ctx.series || {})[`${ref}@${window}`];
    if (!series) return { ref, series: null, fact: null };
    const age = displayAge(series.age_seconds, series._receivedAt, Date.now());
    const stale = series.cadence_seconds && age != null ? age > series.cadence_seconds * 2 : false;
    const fact = series.empty ? null : { ref, mode: series.mode, observed_at: series.observed_at, no_value: false, attempt: null };
    return { ref, series, fact, age, attemptAge: null, stale };
  });
}

// A log as the payload carries it ("<endpoint>@<window>"), in the shape Provenance reads: its age is the collector's last settled
// cycle, aged from this log's own receipt like every other fact. A log nothing has collected has no value to date.
function useLog(ref, window, show, focus, rank) {
  const ctx = useContext(FactsContext);
  useTick();
  // The server applies show/focus BEFORE it cuts the list, so each (endpoint, window, show, focus) is its own payload entry.
  // A component that ranks (the problems rollup) is keyed by its rank too: two ranks of one window are two lists.
  const log = (ctx.logs || {})[`${ref}@${window}|${show || "recorded"}|${focus || ""}${rank ? `|${rank}` : ""}`];
  if (!log) return { ref, log: null, fact: null };
  const now = Date.now();
  const age = displayAge(log.age_seconds, log._receivedAt, now);
  const stale = log.cadence_seconds && age != null ? age > log.cadence_seconds * 2 : false;
  const fact = log.collected ? { ref, mode: log.mode, observed_at: log.observed_at, no_value: false, attempt: null } : null;
  return { ref, log, fact, age, attemptAge: null, stale, now };
}

// The alert evidence a log's claims rest on, aged from THIS payload's receipt like every other age here (the tick re-renders every few seconds). A card that stays open outlives its
// evidence: once the alert read has aged past the limit the server stated with it, every claim that rests on it (an outage, a fail, an online, a pass) is withdrawn on the page, not
// only when the next answer is composed. A payload that does not say (no evidence, or a read the server already called not current) is left as the server served it.
function alertExpired(log, now) {
  const ev = log && log.context && log.context.evidence && log.context.evidence.alert_state;
  if (!ev || ev.current === false || ev.limit_seconds == null) return false;
  const age = displayAge(ev.age_seconds, log._receivedAt, now);
  return age != null && age > ev.limit_seconds;
}

const STATE_TONE = { up: "ok", settled: "ok", responding: "warn", transient: "warn", pending: "warn", down: "bad", failed: "bad", unknown: "muted" };

function Badge({ tone, children }) {
  return <span className={`moab-badge moab-${tone || "muted"}`}>{children}</span>;
}

// Value line: "observed 2m ago . polled" or "checked just now . probed", with its OWN observation time and mode; stale
// is called out. A separate line labels the latest attempt when it did not settle (pending / transient / failed), so a
// failed re-probe never makes old data read as freshly probed.
export function Provenance({ f }) {
  const from = f.label ? <span className="moab-prov-source">{f.label} · </span> : null;  // the source of this part, only when an answer spans several
  if (!f.fact) return <span className="moab-prov moab-muted">{from}no data yet</span>;
  const { fact, age, attemptAge, stale } = f;
  const attempt = fact.attempt;
  const unsettled = attempt && attempt.state !== "settled";
  const attemptLine = unsettled ? (
    <span className="moab-attempt">
      {attempt.state === "pending" ? `${attempt.mode} re-check in flight` : attempt.state === "transient" ? `${attempt.mode} attempt ${formatAge(attemptAge)} unconfirmed, retrying` : `latest ${attempt.mode} attempt ${formatAge(attemptAge)} ${attempt.state}${attempt.error ? ` (${attempt.error})` : ""}`}
      <Badge tone={STATE_TONE[attempt.state]}>{attempt.state}</Badge>
    </span>
  ) : null;
  if (fact.no_value) {
    return <span className="moab-prov">{from}no settled value yet {attemptLine}</span>;
  }
  if (fact.statement) {
    return <span className="moab-prov moab-muted" title={`${fact.ref} · ${fact.statement}`}>{from}{fact.statement}</span>;
  }
  const upload = fact.mode === "document";  // an uploaded file (#321): it was UPLOADED, once, and does not go stale like a poll
  const verb = fact.mode === "probed" ? "checked" : upload ? "uploaded" : "observed";
  return (
    <span className="moab-prov" title={`${fact.ref} · ${upload ? "uploaded" : "value observed"} ${displayDate(fact.observed_at)}`}>
      {from}{verb} {formatAge(age)} · {fact.mode}
      {stale ? <Badge tone="bad">stale</Badge> : null}
      {attemptLine}
    </span>
  );
}

function CheckNow({ refs }) {
  const { checkNow, busy } = useContext(FactsContext);
  if (!checkNow) return null;
  const key = refs[0];
  return (
    <button type="button" className="moab-btn" disabled={!!busy[key]} onClick={() => checkNow(key)}>
      {busy[key] ? "checking…" : "check now"}
    </button>
  );
}

function verdictOf(fact) {
  if (!fact) return "unknown";
  if (fact.state === "pending" || fact.state === "failed") return fact.state;
  const v = fact.value || {};
  return v.state || fact.state;
}

const CHART = { w: 600, h: 180, left: 52, right: 12, top: 12, bottom: 26 };
const clock = (ms) => new Date(ms).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
// A window longer than twelve hours needs the day as well as the time, or both ends can read the same. A named day still does.
const axisWide = (series, windowName) => (series && series.since && series.until
  ? Date.parse(series.until) - Date.parse(series.since) > 12 * 3600 * 1000
  : windowName === "day");
const stamp = (ms, series, windowName) => (axisWide(series, windowName)
  ? new Date(ms).toLocaleString([], { weekday: "short", hour: "2-digit", minute: "2-digit" })
  : clock(ms));
// The caption is the payload's own label: the server resolved the window (a lookback of any length, today, since noon...) and says what it drew. The browser keeps no list of
// windows and parses none; before the payload arrives there is nothing to say. It names the bucket and the zone beside the label.
function windowCaption(series) {
  if (series && series.window_label) {
    const parts = [series.window_label];
    if (series.bucket_label) parts.push(series.bucket_label);
    if (series.window_zone) parts.push(series.window_zone_fallback ? `${series.window_zone} (no local zone)` : series.window_zone);
    return parts.join(" · ");
  }
  return "";
}
// A published span (a snapshot interval, a retention) in the largest whole unit that holds it.
export function spanText(seconds) {
  for (const [size, unit] of [[604800, "week"], [86400, "day"], [3600, "hour"], [60, "minute"]]) {
    if (seconds % size === 0) {
      const n = seconds / size;
      return `${n} ${unit}${n === 1 ? "" : "s"}`;
    }
  }
  return `${seconds} seconds`;
}
// What the record behind a window is, as the source publishes it: how often it takes a snapshot and how long it keeps them. Where the record begins is said beside the
// chart or list when it begins inside the window; this says the resolution the window was drawn at, so a short or long window reads as what the record can give.
export function recordLine(payload) {
  if (!payload) return "";
  const parts = [];
  if (payload.cadence_seconds > 0) parts.push(`recorded every ${spanText(payload.cadence_seconds)}`);
  if (payload.retention_seconds > 0) parts.push(`kept for ${spanText(payload.retention_seconds)}`);
  return parts.join(" · ");
}
// Readings are shown to a sensible precision (a source may hand back many decimals); the stored point is untouched.
export const fmt = (v) => (Math.abs(v) >= 10 ? String(Math.round(v)) : String(Math.round(v * 10) / 10));

// Smallest "round" ceiling for the y axis, so ticks read cleanly (1, 2, 5 x 10^n).
export function niceCeil(v) {
  if (!(v > 0)) return 1;
  const p = 10 ** Math.floor(Math.log10(v));
  return [1, 2, 5, 10].map((m) => m * p).find((c) => c >= v);
}

function pendingCaption(series) {
  if (!series || !series.window_pending) return "";
  return series.window_label === "since noon today" ? "noon has not happened yet today" : "that time has not happened yet today";
}

// Pure geometry for the line chart, exported for tests. Points are drawn exactly where they were observed: the line breaks
// at a missing reading (null value) and across any gap longer than twice the cadence and twice the bucket, so a 15-minute
// or hourly bucket still draws a line. Nothing is ever interpolated.
export function chartGeometry(series, shared = null) {
  const { w, h, left, right, top, bottom } = CHART;
  // `shared` ({ t0, t1, values }) is how several series are drawn on one set of axes: the time span and the value range are the whole set's, each line's gaps are its own.
  const t0 = shared ? shared.t0 : Date.parse(series.since);
  const t1 = shared ? shared.t1 : Date.parse(series.until);
  const pts = series.points.map((p) => ({ ...p, t: Date.parse(p.observed_at) }));
  // The axis always includes zero. Latency is never negative, but a sensor level can be (PRISM LOW_ fields are negative
  // decimals), so the range runs from the nice floor of the lowest reading to the nice ceiling of the highest.
  const values = shared ? shared.values : pts.map((p) => p.value ?? 0);
  const hi = Math.max(0, ...values);
  const lo = Math.min(0, ...values);
  const yMax = hi > 0 ? niceCeil(hi) : lo < 0 ? 0 : 1;
  const yMin = lo < 0 ? -niceCeil(-lo) : 0;
  const x = (t) => left + ((t - t0) / Math.max(1, t1 - t0)) * (w - left - right);
  const y = (v) => top + ((yMax - v) / (yMax - yMin)) * (h - top - bottom);
  const span = Math.max((series.cadence_seconds || 0) * 2000, (series.bucket_seconds || 0) * 2000);
  const gapLimit = span || Infinity;
  const runs = [];
  let prev = null;
  const placed = pts.map((p) => {
    const dot = { ...p, x: x(p.t), y: p.value == null ? null : y(p.value) };
    if (dot.y == null) { prev = null; return dot; }
    if (prev && p.t - prev.t <= gapLimit) runs[runs.length - 1].push(dot); else runs.push([dot]);
    prev = p;
    return dot;
  });
  const ticks = yMin < 0 && yMax > 0 ? [yMin, 0, yMax] : [yMin, (yMin + yMax) / 2, yMax];
  return { dots: placed, runs, yMax, yMin, ticks: ticks.map((v) => ({ v, y: y(v) })), baseline: h - bottom, t0, t1 };
}

// Several series on shared axes: one time span (the earliest start to the latest end) and one value range, the highest and lowest reading of any line. Each entry is a payload with points.
export function multiGeometry(list) {
  const t0 = Math.min(...list.map((s) => Date.parse(s.since)));
  const t1 = Math.max(...list.map((s) => Date.parse(s.until)));
  const values = list.flatMap((s) => s.points.map((p) => p.value ?? 0));
  return list.map((s) => chartGeometry(s, { t0, t1, values }));
}

// How a line is called in a legend: the part of its endpoint key that tells it from the others (its system, when that is what differs), else the whole key.
export function seriesNames(refs) {
  const parts = refs.map((r) => r.split("."));
  const names = parts.map((p) => p.filter((_, i) => new Set(parts.map((q) => q[i])).size > 1).join(" ").replace(/-/g, " "));
  return names.map((n, i) => (n && new Set(names).size === names.length ? n : refs[i]));
}

// The miniature chart (a Sparkline, and the trend inside a MetricTile, StatTile or DataTable row): no axes, no ticks. Each point is { t, v }; t is a time (or any ordinal), v a number
// or null for a gap (the line breaks there, nothing is interpolated). Scaled to its own range, so it shows shape, not size: the figure is printed beside it.
export function sparkGeometry(pointsIn, { w = 96, h = 26, pad = 3, t0 = null, t1 = null } = {}) {
  const pts = pointsIn.map((p, i) => ({ t: p.t ?? i, v: p.v }));
  const vals = pts.filter((p) => p.v != null).map((p) => p.v);
  if (vals.length === 0) return { runs: [], last: null, w, h };
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  const a = t0 ?? Math.min(...pts.map((p) => p.t));
  const b = t1 ?? Math.max(...pts.map((p) => p.t));
  const x = (t) => (b === a ? w / 2 : pad + ((t - a) / (b - a)) * (w - 2 * pad));
  const y = (v) => (hi === lo ? h / 2 : pad + ((hi - v) / (hi - lo)) * (h - 2 * pad));
  const runs = [];
  let open = false;
  for (const p of pts) {
    if (p.v == null) { open = false; continue; }
    const dot = { x: x(p.t), y: y(p.v), v: p.v };
    if (open) runs[runs.length - 1].push(dot); else runs.push([dot]);
    open = true;
  }
  const lastRun = runs[runs.length - 1];
  return { runs, last: lastRun[lastRun.length - 1], w, h };
}

export function Spark({ values, points: given, label, width = 96, height = 26, t0, t1, className = "" }) {
  const pts = given || (values || []).map((v, i) => ({ t: i, v }));
  const g = sparkGeometry(pts, { w: width, h: height, t0, t1 });
  if (!g.last) return null;
  const nums = pts.filter((p) => p.v != null);
  return (
    <svg className={`moab-spark-svg ${className}`} viewBox={`0 0 ${width} ${height}`} role="img" aria-label={`${label || "trend"}: from ${fmt(nums[0].v)} to ${fmt(nums[nums.length - 1].v)}`} style={{ width: `${width}px` }}>
      {g.runs.filter((r) => r.length > 1).map((r, i) => <polyline key={i} className="moab-spark-line" points={r.map((d) => `${d.x.toFixed(1)},${d.y.toFixed(1)}`).join(" ")} />)}
      <circle className="moab-spark-end" cx={g.last.x} cy={g.last.y} r="2.5" />
    </svg>
  );
}
const sparkPoints = (series) => series.points.map((p) => ({ t: Date.parse(p.observed_at), v: p.value }));

function SeriesPlot({ label, series, window }) {
  const { w, h, left, right, top } = CHART;
  const g = chartGeometry(series);
  const unit = series.unit || "";
  const dense = g.dots.length > 60;
  const area = `moab-area-${useId().replace(/\W/g, "")}`;  // one gradient per chart; the display theme decides whether the fill under the line shows (Showcase) or not
  return (
    <svg className="moab-chart-svg" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${label}: ${g.dots.length} readings over ${windowCaption(series)}`}>
      {g.ticks.map((t) => (
        <g key={t.v}>
          <line className="moab-chart-grid" x1={left} x2={w - right} y1={t.y} y2={t.y} />
          <text className="moab-chart-text" x={left - 6} y={t.y + 4} textAnchor="end">{fmt(t.v)}{unit ? ` ${unit}` : ""}</text>
        </g>
      ))}
      <text className="moab-chart-text" x={left} y={h - 6} textAnchor="start">{stamp(g.t0, series, window)}</text>
      <text className="moab-chart-text" x={w - right} y={h - 6} textAnchor="end">{stamp(g.t1, series, window)}</text>
      <defs>
        <linearGradient id={area} x1="0" y1="0" x2="0" y2="1">
          <stop className="moab-chart-area-stop" offset="0%" stopOpacity=".38" />
          <stop className="moab-chart-area-stop" offset="100%" stopOpacity=".02" />
        </linearGradient>
      </defs>
      {g.runs.filter((r) => r.length > 1).map((r, i) => (
        <path key={`a${i}`} className="moab-chart-area" fill={`url(#${area})`} d={`M${r.map((d) => `${d.x.toFixed(1)},${d.y.toFixed(1)}`).join(" L")} L${r[r.length - 1].x.toFixed(1)},${g.baseline} L${r[0].x.toFixed(1)},${g.baseline} Z`} />
      ))}
      {g.runs.filter((r) => r.length > 1).map((r, i) => (
        <polyline key={i} className="moab-chart-line" points={r.map((d) => `${d.x.toFixed(1)},${d.y.toFixed(1)}`).join(" ")} />
      ))}
      {g.dots.map((d) => (
        <g key={d.observed_at} {...chartDatum(stamp(d.t, series, window),
          d.value == null ? `No reading (${d.state})` : `${fmt(d.value)}${unit ? ` ${unit}` : ""} · ${d.state} · ${d.mode}${d.partial ? " · partial bucket" : ""}`)}>
          {d.y == null ? (
            <line className="moab-chart-miss" x1={d.x} x2={d.x} y1={g.baseline - 10} y2={g.baseline} />
          ) : (
            <circle className={d.partial ? "moab-chart-dot moab-chart-partial" : "moab-chart-dot"} cx={d.x} cy={d.y} r={dense ? 1.5 : 4} style={dense ? { stroke: "none" } : undefined} />
          )}
          {dense ? null : <rect className="moab-chart-hit" x={d.x - 8} y={top} width="16" height={g.baseline - top} />}
        </g>
      ))}
    </svg>
  );
}

function SeriesTable({ series }) {
  const unit = series.unit || "";
  return (
    <details className="moab-chart-table">
      <summary>readings</summary>
      <table>
        <thead><tr><th>time</th><th>value</th><th>state</th><th>mode</th></tr></thead>
        <tbody>
          {series.points.map((p) => (
            <tr key={p.observed_at}>
              <td>{displayDate(p.observed_at)}</td>
              <td>{p.value == null ? "no reading" : `${fmt(p.value)}${unit ? ` ${unit}` : ""}`}</td>
              <td>{p.state}</td><td>{p.mode}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </details>
  );
}


function SeriesCard({ props, area = false }) {
  const window = props.window || "hour";
  const f = useSeries(props.fact, window);
  const series = f.series;
  const n = series ? series.points.length : 0;
  const latest = series && n ? series.points[n - 1] : null;
  const beginsLater = series && series.covered_from && Date.parse(series.covered_from) > Date.parse(series.since);
  // Lang text carries no digits, so a label cannot name a device ("kpxe01rpi4"): the series' own system is shown beside it
  // whenever the label does not already say it (a site's label does; a scanner's does not).
  const system = series && series.system && !props.label.toLowerCase().includes(series.system.toLowerCase()) ? series.system : "";
  return (
    <section className={`moab-card moab-chart${area ? " moab-area" : ""}`}>
      <div className="moab-row">
        <strong>{props.label}</strong>
        {system ? <span className="moab-chart-system">{system}</span> : null}
        <span className="moab-muted">{windowCaption(series)}</span>
      </div>
      {!series ? (
        noData
      ) : series.empty ? (
        <EmptyState icon="chart" heading="No points in this window yet" body={pendingCaption(series) || "Readings in this time range will appear here."} />
      ) : (
        <>
          <SeriesPlot label={system ? `${props.label} (${system})` : props.label} series={series} window={window} />
          <div className="moab-muted">
            {n} {series.bucket ? (n === 1 ? "bucket" : "buckets") : (n === 1 ? "reading" : "readings")}
            {latest && latest.value != null ? ` · latest ${fmt(latest.value)}${series.unit ? ` ${series.unit}` : ""}` : ""}
          </div>
          {latest && latest.partial ? <div className="moab-muted">latest bucket is partial</div> : null}
          {series.truncated ? <div className="moab-muted">earlier readings in this window were left out</div> : null}
          <SeriesTable series={series} />
        </>
      )}
      {beginsLater ? <div className="moab-muted">history begins {new Date(series.covered_from).toLocaleString()}</div> : null}
      {series && recordLine(series) ? <div className="moab-muted moab-record">{recordLine(series)}</div> : null}
      {series && !series.empty ? <Provenance f={f} /> : null}
    </section>
  );
}

// --- outage history (S6) ---
const KIND_LABEL = { fired: "offline", pending: "pending only", no_data: "no data", error: "check error" };
const KIND_TONE = { fired: "bad", pending: "warn", no_data: "warn", error: "warn" };
const when = (iso) => new Date(iso).toLocaleString([], { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" });

// "12m", "3h 5m", "2d 4h": how long an outage ran (or has been running). Under a minute reads as such, never as zero.
export function formatDuration(seconds) {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return "under a minute";
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m`;
  const h = Math.floor(m / 60);
  if (h < 24) return `${h}h ${m % 60}m`;
  const d = Math.floor(h / 24);
  return `${d}d ${h % 24}h`;
}

function outageEmpty(log, show, focus, since) {
  const what = show === "ongoing" ? "No ongoing episodes" : "No episodes recorded";
  const who = focus ? ` for ${focus}` : "";
  const watching = (log.context && log.context.watching) || [];
  const airports = new Set(watching.map((w) => w.airport)).size;
  const beginsLater = log.covered_from && Date.parse(log.covered_from) > since;
  return (
    <>
      <EmptyState icon="logs" heading={what} body={`No episodes matched the selection${who} in this window.`} />
      {watching.length ? <div className="moab-muted">{watching.length} {watching.length === 1 ? "aid" : "aids"} watched at {airports} {airports === 1 ? "airport" : "airports"}</div> : null}
      {beginsLater ? <div className="moab-muted">record begins {new Date(log.covered_from).toLocaleString()}</div> : null}
    </>
  );
}

// An open episode is the RECORD of what the collector last folded, not evidence about now: "ongoing" and a running clock are claims only when the server says a current alert-state
// read still shows the rule in that state (`confirmed`). Otherwise it is shown as open in the record, with the duration the evidence bounds, never as running to now.
function OutageRow({ e, log, now, stale, expired }) {
  const live = e.open && e.confirmed === true && !expired;
  const recorded = e.open && !live;
  const running = live ? displayAge(e.duration_seconds, log._receivedAt, now) : e.duration_seconds;
  const unconfirmed = live && stale;
  const alerting = e.alerting_at && e.alerting_at !== e.started_at ? ` · alerting from ${when(e.alerting_at)}` : "";
  return (
    <li className={`moab-outage ${live ? "moab-outage-open" : recorded ? "moab-outage-recorded" : ""}`} title={`${e.id}${alerting}`}>
      <div className="moab-row">
        <strong>{e.aid} at {e.airport}</strong>
        <Badge tone={KIND_TONE[e.kind] || "muted"}>{KIND_LABEL[e.kind] || e.kind}</Badge>
        {live ? <Badge tone="bad">ongoing</Badge> : null}
        {recorded ? <Badge tone="warn">open in the record, not confirmed now</Badge> : null}
      </div>
      <div>
        {live ? `since ${when(e.started_at)} · running ${formatDuration(running)}` : recorded ? `since ${when(e.started_at)} · no current alert confirms it is still happening` : `${when(e.started_at)} to ${when(e.ended_at)} · ${formatDuration(running)}`}
        {unconfirmed ? <span className="moab-muted"> · not confirmed recently</span> : null}
      </div>
      <div className="moab-muted">{e.rule} · {e.device}{e.source === "derived" ? " · start approximate (from current alert state)" : ""}</div>
    </li>
  );
}


// --- status roster (#44, step 3): every airport on the roster with its current state, whether or not it has episodes ---
// The words (pass / fail / undetermined, online / offline, what each means, who acts) are the endpoint's, from the semantic layer's packs;
// nothing here names a state or writes a badge, so a state the pack words differently is shown as the pack words it; the tone maps below are presentation only, keyed
// by the state ids (an id they do not know reads as muted). The operator-only detail (source state, basis meaning, badge, level detail) arrives only for an operator.
const ROLLUP_TONE = { pass: "ok", fail: "bad", undetermined: "warn" };
const AID_TONE = { online: "ok", offline: "bad", undetermined: "warn" };
const LEVEL_TONE = { reporting: "ok", silent: "bad", unknown: "muted", not_observed: "muted" };

function RosterAid({ a }) {
  const detail = [a.rule, a.device, a.source_state ? `source state: ${a.source_state}` : null].filter(Boolean).join(" · ");  // a.source_state: operators only
  return (
    <li className="moab-roster-aid" title={a.id}>
      <div className="moab-row">
        <strong>{a.aid}</strong>
        <Badge tone={AID_TONE[a.state] || "muted"}>{a.state}</Badge>
        {a.badge ? <Badge tone="muted">{a.badge}</Badge> : null}
      </div>
      {a.meaning ? <div>{a.meaning}</div> : null}
      {a.basis_meaning ? <div className="moab-muted">{a.basis_meaning}</div> : null}
      {a.episode ? <div className="moab-muted">episode since {when(a.episode.started_at)}{a.episode.source === "derived" ? " (start approximate)" : ""}</div> : null}
      <div className="moab-muted">{detail}{a.responder && a.responder !== "none" ? ` · ${a.responder} acts` : ""}</div>
    </li>
  );
}

function RosterRow({ row }) {
  return (
    <li className={`moab-roster-row moab-roster-${row.state}`} title={row.id}>
      <div className="moab-row">
        <strong>{row.airport}</strong>
        <Badge tone={ROLLUP_TONE[row.state] || "muted"}>{row.state}</Badge>
        {row.identifiers && row.identifiers.length ? <span className="moab-muted">{row.identifiers.join(", ")}</span> : null}
      </div>
      {row.meaning ? <div>{row.meaning}</div> : null}
      {row.responder && row.responder !== "none" ? <div className="moab-muted">{row.responder} acts</div> : null}
      <details className="moab-roster-more">
        <summary>{row.aids.length} {row.aids.length === 1 ? "aid" : "aids"} and the levels beneath</summary>
        <ul className="moab-roster-aids">{row.aids.map((a) => <RosterAid key={a.id + a.rule} a={a} />)}</ul>
        <ol className="moab-roster-levels">
          {row.levels.map((l) => (
            <li key={l.level} title={l.detail || l.meaning}>
              <span>{l.label}</span>
              <Badge tone={LEVEL_TONE[l.state] || "muted"}>{l.state.replace("_", " ")}</Badge>
              {l.detail ? <span className="moab-muted"> {l.detail}</span> : null}
            </li>
          ))}
        </ol>
      </details>
    </li>
  );
}

function rosterCoverage(log) {
  const c = (log.context && log.context.coverage) || {};
  if (!c.expected_airports || c.listed_airports === c.expected_airports) return null;
  return <div className="moab-muted">{c.listed_airports} of {c.expected_airports} expected airports are on the roster</div>;
}


// --- problems rollup (Composer v2, M3): one row per aid, its state NOW first, then what the window held, then the levels beneath ---
// The words (online / offline / undetermined, what each means, who acts) are the endpoint's, from the packs. Nothing here writes a state or says a window is quiet that the
// payload's coverage does not prove: four look-alike cases (observed, partial, stale, uncollected) are each said as what they are.
function problemsEmpty(log) {
  const c = (log.context && log.context.coverage) || {};
  if (c.disposition === "observed") return "no problems recorded in this window";
  if (c.disposition === "stale") return `nothing is recorded in this window, but the collector last reported ${formatAge(c.age_seconds || 0)}, so a quiet window cannot be confirmed`;
  if (c.disposition === "partial") {
    return c.covered_from
      ? `nothing is recorded in this window, but the record begins ${new Date(c.covered_from).toLocaleString()}, so earlier problems cannot be ruled out`
      : "nothing is recorded in this window, but the record does not say where it begins, so a quiet window cannot be confirmed";
  }
  return "no problem history collected yet";
}

// With rows to show, what the record does not cover is said beside them (an empty window says it in problemsEmpty).
function coverageNote(c) {
  if (c.disposition === "stale") return `the collector last reported ${formatAge(c.age_seconds || 0)}`;
  if (c.disposition === "partial") return c.covered_from ? `the record begins ${new Date(c.covered_from).toLocaleString()}` : "the record does not say where it begins";
  return null;
}

// The headline (#84, the owner's Dec 5 exemplar): the roll-up of how everything in scope is NOW, state first, in the pack's words. It is computed from the roster, not from the
// rows below it (an aid that is online and quiet has no row), so a day that flapped and recovered reads pass with its recovered rows beneath. Nothing here words a state.
function Headline({ rollup }) {
  const counts = Object.entries(rollup.counts || {}).filter(([, n]) => n > 0).map(([state, n]) => `${n} ${state}`);
  const scope = `current status of ${rollup.aids} ${rollup.aids === 1 ? "aid" : "aids"} at ${rollup.airports} ${rollup.airports === 1 ? "airport" : "airports"}`;
  return (
    <div className={`moab-rollup moab-rollup-${rollup.state}`}>
      <div className="moab-row">
        <Badge tone={ROLLUP_TONE[rollup.state] || "muted"}>{rollup.state}</Badge>
        {rollup.meaning ? <strong>{rollup.meaning}</strong> : null}
      </div>
      <div className="moab-muted">
        {scope}{rollup.airports > 1 && counts.length ? ` · ${counts.join(" · ")}` : ""}{rollup.responder && rollup.responder !== "none" ? ` · ${rollup.responder} acts` : ""}
      </div>
    </div>
  );
}

// A row whose alert evidence has expired on a card left open reads what the server said it reads then (`if_expired`: undetermined, the pack's words and responder). An open episode
// it was asserting as ongoing becomes the record of one, "last recorded down", never an outage; the old basis words described a state it no longer has and go with it.
function withdrawn(row) {
  if (!row.if_expired || row.state === row.if_expired.state) return row;
  return { ...row, ...row.if_expired, ongoing: false, unconfirmed: !!(row.ongoing || row.unconfirmed), basis_meaning: null };
}

function ProblemRow({ row, log, now, stale }) {
  const unconfirmed = row.ongoing && stale;
  const running = row.ongoing ? displayAge(row.downtime_seconds, log._receivedAt, now) : row.downtime_seconds;
  const count = `${row.episodes} ${row.episodes === 1 ? "episode" : "episodes"} in this window`;
  // An open episode whose aid cannot be told now is a record, not a current fact: no downtime is claimed for it (it would run to now on an alert nobody can confirm).
  const history = !row.episodes ? "" : row.unconfirmed ? count : `${count} · down ${formatDuration(running)}${row.last_ended_at ? ` · last ended ${when(row.last_ended_at)}` : ""}`;
  return (
    <li className={`moab-roster-row moab-problem moab-problem-${row.state}`} title={row.id}>
      <div className="moab-row">
        <strong>{row.aid} at {row.airport}</strong>
        <Badge tone={AID_TONE[row.state] || "muted"}>{row.state}</Badge>
        {row.ongoing ? <Badge tone="bad">ongoing since {when(row.since)}</Badge> : null}
        {row.unconfirmed ? <Badge tone="warn">last recorded down since {when(row.since)}, not confirmed now</Badge> : null}
        {row.badge ? <Badge tone="muted">{row.badge}</Badge> : null}
      </div>
      {row.meaning ? <div>{row.meaning}</div> : null}
      {history ? <div>{history}{unconfirmed ? <span className="moab-muted"> · not confirmed recently</span> : null}</div> : null}
      {row.other_episodes ? <div className="moab-muted">{row.other_episodes} other {row.other_episodes === 1 ? "episode" : "episodes"} (pending or no data) in this window</div> : null}
      {row.basis_meaning ? <div className="moab-muted">{row.basis_meaning}</div> : null}
      {row.responder && row.responder !== "none" ? <div className="moab-muted">{row.responder} acts</div> : null}
      <details className="moab-roster-more">
        <summary>the levels beneath</summary>
        <ol className="moab-roster-levels">
          {row.levels.map((l) => (
            <li key={l.level} title={l.detail || l.meaning}>
              <span>{l.label}</span>
              <Badge tone={LEVEL_TONE[l.state] || "muted"}>{l.state.replace("_", " ")}</Badge>
              {l.detail ? <span className="moab-muted"> {l.detail}</span> : null}
            </li>
          ))}
        </ol>
      </details>
    </li>
  );
}


// --- the display visualization set (#237) ---
export const swatch = (i) => `moab-c${i % 8}`;
const quantity = (v, unit) => `${fmt(v)}${unit ? ` ${unit}` : ""}`;

// The dial's geometry, pure so it can be tested. The value, and each bound and target, come from facts. Scale: `min` (else zero) to `max` (else a round figure above the reading and the
// target, or one hundred for a percentage), and the gauge says when it set the scale itself. Judged only against a target: lower_is_better means at or under it is within.
export function gaugeGeometry({ value, min = null, max = null, target = null, direction = "lower_is_better", unit = "" }) {
  const lo = min != null ? min : 0;
  const percent = unit === "%" || unit === "percent";
  let hi = max;
  let scaleFromReading = false;
  if (hi == null) {
    scaleFromReading = true;
    hi = percent && value <= 100 && (target == null || target <= 100) ? 100 : lo + niceCeil(Math.max(value - lo, target != null ? target - lo : 0, 1e-9));
  }
  if (!(hi > lo)) hi = lo + 1;
  const frac = (v) => Math.min(1, Math.max(0, (v - lo) / (hi - lo)));
  let status = "none";
  if (target != null) status = (direction === "higher_is_better" ? value >= target : value <= target) ? "within" : direction === "higher_is_better" ? "under" : "over";
  return { lo, hi, frac: frac(value), targetFrac: target != null ? frac(target) : null, status, scaleFromReading, outside: value < lo ? "below" : value > hi ? "above" : "" };
}

const GAUGE = { cx: 100, cy: 100, r: 80 };
const polar = (f, r = GAUGE.r) => ({ x: GAUGE.cx - r * Math.cos(Math.PI * f), y: GAUGE.cy - r * Math.sin(Math.PI * f) });
const arc = (f0, f1) => {
  const a = polar(f0);
  const b = polar(f1);
  return `M ${a.x.toFixed(2)} ${a.y.toFixed(2)} A ${GAUGE.r} ${GAUGE.r} 0 0 1 ${b.x.toFixed(2)} ${b.y.toFixed(2)}`;
};

function GaugeDial({ g, text, label }) {
  const tick = g.targetFrac != null ? [polar(g.targetFrac, GAUGE.r - 14), polar(g.targetFrac, GAUGE.r + 10)] : null;
  return (
    <svg className="moab-chart-svg moab-gauge-svg" viewBox="0 0 200 124" role="img" aria-label={label}>
      <path className="moab-gauge-track" d={arc(0, 1)} />
      {g.frac > 0 ? <path className={`moab-gauge-value moab-gauge-${g.status}`} d={arc(0, g.frac)} /> : null}
      {tick ? <line className="moab-gauge-target" x1={tick[0].x} y1={tick[0].y} x2={tick[1].x} y2={tick[1].y}><title>target</title></line> : null}
      <text className="moab-chart-text" x={GAUGE.cx - GAUGE.r} y={118} textAnchor="middle">{fmt(g.lo)}</text>
      <text className="moab-chart-text" x={GAUGE.cx + GAUGE.r} y={118} textAnchor="middle">{fmt(g.hi)}</text>
      <text className="moab-gauge-text" x={GAUGE.cx} y={GAUGE.cy - 8} textAnchor="middle">{text}</text>
    </svg>
  );
}

const STATUS_WORD = { within: "within target", over: "over target", under: "under target" };

// A pie's slices as SVG paths (a donut when `inner` > 0), exported for tests. One slice of the whole is a full ring, which an arc cannot draw.
export function pieGeometry(shares, { r = 70, inner = 0, cx = 80, cy = 80 } = {}) {
  let at = 0;
  return shares.map((share) => {
    const f0 = at;
    at += share;
    const pt = (f, rad) => [cx + rad * Math.sin(2 * Math.PI * f), cy - rad * Math.cos(2 * Math.PI * f)];
    if (share >= 0.9999) return { full: true, d: "" };
    const [x0, y0] = pt(f0, r);
    const [x1, y1] = pt(at, r);
    const big = share > 0.5 ? 1 : 0;
    if (inner > 0) {
      const [x2, y2] = pt(at, inner);
      const [x3, y3] = pt(f0, inner);
      return { full: false, d: `M ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 ${big} 1 ${x1.toFixed(2)} ${y1.toFixed(2)} L ${x2.toFixed(2)} ${y2.toFixed(2)} A ${inner} ${inner} 0 ${big} 0 ${x3.toFixed(2)} ${y3.toFixed(2)} Z` };
    }
    return { full: false, d: `M ${cx} ${cy} L ${x0.toFixed(2)} ${y0.toFixed(2)} A ${r} ${r} 0 ${big} 1 ${x1.toFixed(2)} ${y1.toFixed(2)} Z` };
  });
}

const SCATTER = { w: 420, h: 240, left: 56, right: 14, top: 12, bottom: 34 };
const tickText = (v) => Number(v).toLocaleString("en-US", { maximumFractionDigits: 2 });
// A scatter's frame: each axis runs from the lowest to the highest value drawn (a single value gets a unit of room either side), with ticks at the ends and the middle.
export function scatterGeometry(pts) {
  const { w, h, left, right, top, bottom } = SCATTER;
  const range = (values) => {
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    return lo === hi ? [lo - 1, hi + 1] : [lo, hi];
  };
  const [x0, x1] = range(pts.map((p) => p.x));
  const [y0, y1] = range(pts.map((p) => p.y));
  const x = (v) => left + ((v - x0) / (x1 - x0)) * (w - left - right);
  const y = (v) => top + ((y1 - v) / (y1 - y0)) * (h - top - bottom);
  return {
    dots: pts.map((p) => ({ ...p, cx: x(p.x), cy: y(p.y) })),
    xTicks: [x0, (x0 + x1) / 2, x1].map((v) => ({ v, at: x(v) })),
    yTicks: [y0, (y0 + y1) / 2, y1].map((v) => ({ v, at: y(v) })),
  };
}

function ScatterPanel({ panel, xName, yName, title }) {
  const { w, h, left, right, top, bottom } = SCATTER;
  const g = scatterGeometry(panel.points);
  return (
    <div className="moab-dbar-panel">
      {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
      <svg className="moab-chart-svg moab-scatter-svg" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${title}: ${panel.points.length} points of ${yName.replace(/_/g, " ")} against ${xName.replace(/_/g, " ")}`}>
        {g.yTicks.map((t) => (
          <g key={`y${t.v}`}>
            <line className="moab-chart-grid" x1={left} x2={w - right} y1={t.at} y2={t.at} />
            <text className="moab-chart-text" x={left - 6} y={t.at + 4} textAnchor="end">{tickText(t.v)}</text>
          </g>
        ))}
        {g.xTicks.map((t) => (
          <g key={`x${t.v}`}>
            <line className="moab-chart-grid" x1={t.at} x2={t.at} y1={top} y2={h - bottom} />
            <text className="moab-chart-text" x={t.at} y={h - bottom + 14} textAnchor="middle">{tickText(t.v)}</text>
          </g>
        ))}
        <text className="moab-chart-text" x={(left + w - right) / 2} y={h - 4} textAnchor="middle">{xName.replace(/_/g, " ")}</text>
        <text className="moab-chart-text" x={12} y={(top + h - bottom) / 2} textAnchor="middle" transform={`rotate(-90 12 ${(top + h - bottom) / 2})`}>{yName.replace(/_/g, " ")}</text>
        {g.dots.map((d, i) => (
          <circle key={i} className="moab-scatter-dot" cx={d.cx} cy={d.cy} r="4" {...chartDatum(xName.replace(/_/g, " "), `${d.xText} · ${yName.replace(/_/g, " ")} ${d.yText}`)} />
        ))}
      </svg>
      {panel.skipped ? <div className="moab-muted">{panel.skipped} {panel.skipped === 1 ? "row" : "rows"} without both values left out</div> : null}
    </div>
  );
}

// An unavailable source names its cause and does not also say the table is empty.
function datasetGap(dataset, f) {
  if (dataset && dataset.source && dataset.source.date_bounded === false && dataset.source.statement) {
    return <span className="moab-muted">{dataset.source.statement}</span>;
  }
  if (f && f.unavailable) return <span className="moab-muted">{f.unavailable}</span>;
  if (!dataset || !f.fact) return noData;
  return null;
}

export const renderers = {
  // The interactive controls (#238). Each sends a parameter change to the server (`ControlsContext.change`); the charts and tables they govern are re-drawn from the fresh answer.
  RangeSelector({ props }) {
    const { params, change, pending } = useControls();
    return (
      <ControlFrame label={props.label} kind="range">
        <div className="moab-seg" role="group" aria-label={props.label}>
          {RANGE_PRESETS.map(([id, text]) => (
            <button key={id} type="button" className="moab-btn" aria-pressed={params.window === id} disabled={!change || pending} onClick={() => change({ window: id })}>{text}</button>
          ))}
        </div>
      </ControlFrame>
    );
  },
  SeriesToggle({ props }) {
    const { params, change, pending } = useControls();
    const hidden = params.hidden || [];
    const keys = props.series || [];
    return (
      <ControlFrame label={props.label} kind="series">
        <div className="moab-checks">
          {keys.map((key) => (
            <label key={key} className="moab-check">
              <input type="checkbox" checked={!hidden.includes(key)} disabled={!change || pending} onChange={() => change({ hidden: toggleHidden(hidden, key) })} /> {seriesName(key)}
            </label>
          ))}
        </div>
        {keys.length > 0 && keys.every((k) => hidden.includes(k)) ? <span className="moab-muted">every series is hidden</span> : null}
      </ControlFrame>
    );
  },
  TableFilter({ props }) {
    const { params, change, pending } = useControls();
    const { dataset } = useDataset(props.dataset);
    const spec = (dataset?.fields || []).find((x) => x.name === props.field);
    const current = (params.filters?.[props.dataset] || {})[props.field] || "";
    const [draft, setDraft] = useState(current);
    useEffect(() => setDraft(current), [current]);
    const choose = (value) => change({ filters: { [props.dataset]: { [props.field]: value } } });
    const options = spec?.values || (spec?.type === "boolean" ? ["true", "false"] : null);
    return (
      <ControlFrame label={props.label} kind="filter">
        {options ? (
          <abos-dropdown variant="filter" data-variant="filter">
            <select aria-label={props.label} value={current} disabled={!change || pending} onChange={(e) => choose(e.target.value)}>
              <option value="">All</option>
              {options.map((v) => <option key={v} value={v}>{v.replace(/_/g, " ")}</option>)}
            </select>
          </abos-dropdown>
        ) : (
          <form className="moab-row" onSubmit={(e) => { e.preventDefault(); choose(draft.trim()); }}>
            <input type="text" aria-label={props.label} value={draft} data-section-draft="" maxLength={200} disabled={!change || pending} onChange={(e) => setDraft(e.target.value)} placeholder={`${props.field.replace(/_/g, " ")} is…`} />
            <button type="submit" className="moab-btn" disabled={!change || pending}>Filter</button>
            {current ? <button type="button" className="moab-btn" disabled={!change || pending} onClick={() => choose("")}>Clear</button> : null}
          </form>
        )}
      </ControlFrame>
    );
  },
  GroupBySwitch({ props }) {
    const { params, change, pending } = useControls();
    const fields = props.fields || [];
    const current = params.group_by?.[props.dataset];
    return (
      <ControlFrame label={props.label} kind="group">
        <div className="moab-seg" role="group" aria-label={props.label}>
          {fields.map((name) => (
            <button key={name} type="button" className="moab-btn" aria-pressed={current === name} disabled={!change || pending} onClick={() => change({ group_by: { [props.dataset]: name } })}>{name.replace(/_/g, " ")}</button>
          ))}
        </div>
      </ControlFrame>
    );
  },
  DataTable({ props }) {
    const { dataset, f } = useDataset(props.dataset);
    const fields = (props.columns || []).map((name) => (dataset?.fields || []).find((x) => x.name === name)).filter(Boolean);
    const spark = (props.trend || []).filter((name) => (dataset?.fields || []).some((x) => x.name === name && (x.type === "decimal" || x.type === "integer")));
    const gap = datasetGap(dataset, f);
    return (
      <section className="moab-card moab-dataset">
        <div className="moab-row"><strong>{props.title}</strong>{dataset && !f.unavailable ? <span className="moab-muted">{dataset.total.toLocaleString("en-US")} {dataset.total === 1 ? "row" : "rows"}</span> : null}</div>
        {fields.length ? (
          <div className="moab-table-wrap">
            <table className="moab-table">
              <thead><tr>{fields.map((x) => <th key={x.name} scope="col" title={x.description} className={x.type === "decimal" || x.type === "integer" ? "moab-num" : ""}>{x.name.replace(/_/g, " ")}</th>)}{spark.length > 1 ? <th scope="col" title={`across ${spark.join(", ")}`}>trend</th> : null}</tr></thead>
              <tbody>
                {gap || !dataset.rows.length ? (
                  <tr><td className="empty-state-cell" colSpan={fields.length + (spark.length > 1 ? 1 : 0)}>
                    {gap || <EmptyState icon="table" heading="No matching rows" body="No records match the current selection." />}
                  </td></tr>
                ) : dataset.rows.map((row, i) => (
                  <tr key={i}>{fields.map((x) => <td key={x.name} className={x.type === "decimal" || x.type === "integer" ? "moab-num" : ""}>{cellText(row[x.name], x, row, dataset.currency_field)}</td>)}{spark.length > 1 ? <td><Spark values={rowTrend(row, spark)} label={`trend across ${spark.join(", ")}`} width={72} height={20} className="moab-spark-row" /></td> : null}</tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : gap || noRows}
        {f.unavailable ? null : <Coverage dataset={dataset} />}
        {f.fact && !f.unavailable ? <Provenance f={f} /> : null}
      </section>
    );
  },
  StatTile({ props }) {
    const { dataset, f } = useDataset(props.dataset);
    const figures = dataset && f.fact ? aggregate(dataset, props.aggregate, props.field) : [];
    const runs = dataset && f.fact && props.trend ? trend(dataset, props.aggregate, props.field, props.trend) : [];
    const verb = { count: "rows", sum: "total", max: "largest", min: "smallest" }[props.aggregate];
    const gap = datasetGap(dataset, f);
    return (
      <section className="moab-card moab-stat">
        <div className="moab-row"><strong>{props.label}</strong><span className="moab-muted">{verb}{props.field ? ` of ${props.field.replace(/_/g, " ")}` : ""}</span></div>
        {gap || (figures.length === 0 ? (
          props.aggregate === "count" ? <span className="moab-muted">0</span> : noRows
        ) : (
          <div className="moab-figures">{figures.map((g) => {
            const run = runs.find((r) => r.currency === g.currency);
            return (
              <div key={g.currency} className="moab-figure">
                <span className="moab-big">{g.value}</span>{g.currency ? <span className="moab-muted"> {g.currency}</span> : null}
                {run ? <div><Spark values={run.values} label={`${props.label} by ${props.trend.replace(/_/g, " ")}`} width={120} height={28} className="moab-spark-tile" /><div className="moab-muted">by {props.trend.replace(/_/g, " ")}</div></div> : null}
              </div>
            );
          })}</div>
        ))}
        {f.unavailable ? null : <Coverage dataset={dataset} />}
        {f.fact && !f.unavailable ? <Provenance f={f} /> : null}
      </section>
    );
  },
  BarChart({ props }) {
    const { dataset, f } = useDataset(props.dataset);
    const panels = dataset && f.fact ? bars(dataset, props.category, props.aggregate, props.value) : [];
    const gap = datasetGap(dataset, f);
    return (
      <section className="moab-card moab-dbars">
        <div className="moab-row"><strong>{props.title}</strong><span className="moab-muted">by {props.category.replace(/_/g, " ")}{props.value ? `, ${props.aggregate} of ${props.value.replace(/_/g, " ")}` : ", count"}</span></div>
        {gap || (panels.length === 0 ? (
          noRows
        ) : (
          panels.map((panel) => (
            <div key={panel.currency} className="moab-dbar-panel">
              {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
              <ul className="moab-dbar-list">
                {panel.bars.map((b) => (
                  <li key={b.label} className="moab-dbar-row">
                    <span className="moab-dbar-label">{b.label}</span>
                    <span className="moab-dbar-track" aria-hidden="true"><span className="moab-dbar-fill" style={{ width: `${Math.max(b.share * 100, b.scaled > 0n ? 1.5 : 0)}%` }} /></span>
                    <span className="moab-dbar-value">{b.value}</span>
                  </li>
                ))}
              </ul>
            </div>
          ))
        ))}
        {f.unavailable ? null : <Coverage dataset={dataset} />}
        {f.fact && !f.unavailable ? <Provenance f={f} /> : null}
      </section>
    );
  },
  PieChart({ props }) {
    const { dataset, f } = useDataset(props.dataset);
    const panels = dataset && f.fact ? slices(dataset, props.category, props.aggregate, props.value) : [];
    const donut = props.style === "donut";
    const gap = datasetGap(dataset, f);
    return (
      <section className="moab-card moab-pie">
        <div className="moab-row"><strong>{props.title}</strong><span className="moab-muted">by {props.category.replace(/_/g, " ")}{props.value ? `, ${props.aggregate} of ${props.value.replace(/_/g, " ")}` : ", count"}</span></div>
        {gap || (panels.length === 0 ? (
          noRows
        ) : (
          panels.map((panel) => {
            const geo = pieGeometry(panel.slices.map((x) => x.share), { inner: donut ? 42 : 0 });
            return (
              <div key={panel.currency} className="moab-dbar-panel moab-pie-panel">
                {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
                <div className="moab-pie-body">
                  <svg className="moab-chart-svg moab-pie-svg" viewBox="0 0 160 160" role="img" aria-label={`${props.title}: ${panel.slices.map((x) => `${x.label} ${(x.share * 100).toFixed(1)}%`).join(", ")}`}>
                    {panel.slices.map((x, i) => (
                      geo[i].full ? (
                        donut ? <circle key={x.label} className={`moab-slice ${swatch(i)}`} cx="80" cy="80" r="56" style={{ fill: "none", strokeWidth: 28 }} {...chartDatum(x.label, x.value)} />
                          : <circle key={x.label} className={`moab-slice ${swatch(i)}`} cx="80" cy="80" r="70" {...chartDatum(x.label, x.value)} />
                      ) : <path key={x.label} className={`moab-slice ${swatch(i)}`} d={geo[i].d} {...chartDatum(x.label, `${x.value} (${(x.share * 100).toFixed(1)}%)`)} />
                    ))}
                  </svg>
                  <ul className="moab-legend moab-pie-legend">
                    {panel.slices.map((x, i) => (
                      <li key={x.label} className="moab-legend-item">
                        <span className={`moab-swatch ${swatch(i)}`} aria-hidden="true" />
                        <span className="moab-legend-name">{x.label}</span>
                        <span className="moab-legend-latest">{x.value}</span>
                        <span className="moab-muted">{(x.share * 100).toFixed(1)}%</span>
                      </li>
                    ))}
                  </ul>
                </div>
                {panel.total ? <div className="moab-muted">total {panel.total}{panel.currency ? ` ${panel.currency}` : ""}</div> : null}
                {panel.omitted ? <div className="moab-muted">{panel.omitted} {panel.omitted === 1 ? "category" : "categories"} with nothing above zero left out: they are not part of a whole</div> : null}
              </div>
            );
          })
        ))}
        {f.unavailable ? null : <Coverage dataset={dataset} />}
        {f.fact && !f.unavailable ? <Provenance f={f} /> : null}
      </section>
    );
  },
  StackedBarChart({ props }) {
    const { dataset, f } = useDataset(props.dataset);
    const panels = dataset && f.fact ? stacks(dataset, props.category, props.stack, props.aggregate, props.value) : [];
    const gap = datasetGap(dataset, f);
    return (
      <section className="moab-card moab-dbars moab-stacked">
        <div className="moab-row"><strong>{props.title}</strong><span className="moab-muted">by {props.category.replace(/_/g, " ")}, split by {props.stack.replace(/_/g, " ")}{props.value ? `, ${props.aggregate} of ${props.value.replace(/_/g, " ")}` : ", count"}</span></div>
        {gap || (panels.length === 0 ? (
          noRows
        ) : (
          panels.map((panel) => (
            <div key={panel.currency} className="moab-dbar-panel">
              {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
              <ul className="moab-legend">
                {panel.keys.map((k, i) => <li key={k} className="moab-legend-item"><span className={`moab-swatch ${swatch(i)}`} aria-hidden="true" /><span className="moab-legend-name">{k}</span></li>)}
              </ul>
              <ul className="moab-dbar-list">
                {panel.rows.map((r) => (
                  <li key={r.label} className="moab-dbar-row">
                    <span className="moab-dbar-label">{r.label}</span>
                    <span className="moab-dbar-track moab-stack-track" aria-hidden="true">
                      {r.segments.map((x) => <span key={x.key} className={`moab-stack-seg ${swatch(panel.keys.indexOf(x.key))}`} style={{ width: `${Math.max(x.width * 100, 0.8)}%` }} title={`${x.key}: ${x.value}`} />)}
                    </span>
                    <span className="moab-dbar-value">{r.total}</span>
                  </li>
                ))}
              </ul>
              <details className="moab-chart-table">
                <summary>figures</summary>
                <table>
                  <thead><tr><th>{props.category.replace(/_/g, " ")}</th>{panel.keys.map((k) => <th key={k}>{k}</th>)}<th>total</th></tr></thead>
                  <tbody>{panel.rows.map((r) => <tr key={r.label}><td>{displayDate(r.label)}</td>{panel.keys.map((k) => <td key={k}>{(r.segments.find((x) => x.key === k) || {}).value || "—"}</td>)}<td>{r.total}</td></tr>)}</tbody>
                </table>
              </details>
              {panel.omitted ? <div className="moab-muted">{panel.omitted} {panel.omitted === 1 ? "row" : "rows"} with nothing above zero cannot be stacked and were left out</div> : null}
            </div>
          ))
        ))}
        {f.unavailable ? null : <Coverage dataset={dataset} />}
        {f.fact && !f.unavailable ? <Provenance f={f} /> : null}
      </section>
    );
  },
  ScatterPlot({ props }) {
    const { dataset, f } = useDataset(props.dataset);
    const panels = dataset && f.fact ? points(dataset, props.x, props.y).filter((p) => p.points.length > 0 || p.skipped > 0) : [];
    const gap = datasetGap(dataset, f);
    return (
      <section className="moab-card moab-scatter">
        <div className="moab-row"><strong>{props.title}</strong><span className="moab-muted">{props.y.replace(/_/g, " ")} against {props.x.replace(/_/g, " ")}</span></div>
        {gap || (panels.length === 0 ? (
          noRows
        ) : (
          panels.map((panel) => (panel.points.length === 0
            ? <EmptyState key={panel.currency} icon="chart" heading="No plottable points" body={`${panel.skipped} ${panel.skipped === 1 ? "row lacks" : "rows lack"} both values required for plotting.`} />
            : <ScatterPanel key={panel.currency} panel={panel} xName={props.x} yName={props.y} title={props.title} />))
        ))}
        {f.unavailable ? null : <Coverage dataset={dataset} />}
        {f.fact && !f.unavailable ? <Provenance f={f} /> : null}
      </section>
    );
  },
  Stack({ props }) {
    const renderNode = useRenderNode();
    return <div className="moab-stack">{(props.children || []).map((c, i) => <React.Fragment key={i}>{renderNode(c)}</React.Fragment>)}</div>;
  },
  SectionTitle({ props }) {
    return (
      <header className="moab-title">
        <h2>{props.text}</h2>
        {props.subtitle ? <p>{props.subtitle}</p> : null}
      </header>
    );
  },
  NoteCard({ props }) {
    return <div className={`moab-note moab-tone-${props.tone || "info"}`}>{props.text}</div>;
  },
  HealthItem({ props }) {
    const f = useFact(props.fact);
    const levels = useFacts(props.levels);
    const verdict = verdictOf(f.fact);
    const v = (f.fact && f.fact.value) || {};
    const site = f.fact?.site;
    return (
      <section className="moab-card moab-health">
        <div className="moab-row">
          <strong>{props.label}</strong>
          <Badge tone={STATE_TONE[verdict]}>{verdict}</Badge>
          {v.failing_level ? <span className="moab-muted">failing level: {v.failing_level}</span> : null}
          {v.disagreement ? <Badge tone="warn">levels disagree</Badge> : null}
          <span className="moab-spacer" />
          {f.fact && f.fact.reprobe_allowed ? <CheckNow refs={[props.fact]} /> : null}
        </div>
        {site ? (
          <div className="moab-muted">
            <div>Hostname: {site.hostname}</div>
            <div>URL: {site.url}</div>
          </div>
        ) : null}
        <Provenance f={f} />
        {levels.length ? (
          <ul className="moab-levels">
            {levels.map((l) => (
              <li key={l.ref}>
                <span className="moab-level-name">{l.ref.split(".").slice(-2).join(" ")}</span>
                <Badge tone={STATE_TONE[verdictOf(l.fact)]}>{verdictOf(l.fact)}</Badge>
                {l.fact && l.fact.value && l.fact.value.latency_ms != null ? <span>{l.fact.value.latency_ms} ms</span> : null}
                {l.fact && l.fact.value && l.fact.value.detail ? <span className="moab-muted">{l.fact.value.detail}</span> : null}
                <Provenance f={l} />
              </li>
            ))}
          </ul>
        ) : null}
      </section>
    );
  },
  AttentionItem({ props }) {
    const f = useFact(props.fact);
    const verdict = verdictOf(f.fact);
    const v = (f.fact && f.fact.value) || {};
    const needs = f.fact ? (props.fact.includes(".pr.") ? (v.blocking || []).length > 0 || v.draft : !["up", "settled"].includes(verdict)) : false;
    return (
      <section className={`moab-card moab-attention ${needs ? "moab-needs" : ""}`}>
        <div className="moab-row">
          <strong>{props.label}</strong>
          <Badge tone={needs ? "bad" : f.fact ? "ok" : "muted"}>{needs ? "needs attention" : f.fact ? "all clear" : "no data"}</Badge>
        </div>
        {props.note ? <p className="moab-muted">{props.note}</p> : null}
        {needs && v.blocking ? <p>{v.blocking.join("; ")}</p> : null}
        <Provenance f={f} />
      </section>
    );
  },
  MetricTile({ props }) {
    const f = useFact(props.fact);
    const t = useSeries(props.trend, props.window || "day");
    const v = f.fact && f.fact.value;
    const series = t.series && !t.series.empty ? t.series : null;
    return (
      <section className="moab-card moab-tile">
        <div className="moab-muted">{props.label}</div>
        {v?.number != null || series ? <div className="moab-tile-figure">
          <div className="moab-big">{v && v.number != null ? `${v.number} ${v.unit || ""}` : "—"}</div>
          {series ? <Spark points={sparkPoints(series)} label={`${props.label}, ${windowCaption(series)}`} t0={Date.parse(series.since)} t1={Date.parse(series.until)} width={120} height={32} className="moab-spark-tile" /> : null}
        </div> : noData}
        {series ? <div className="moab-muted">trend: {windowCaption(series)}</div> : null}
        {props.trend && v?.number != null && !series ? <div className="moab-muted">{t.series ? "no trend points in this window yet" : "no trend data yet"}</div> : null}
        {f.fact ? <Provenance f={f} /> : null}
        {series ? <Provenance f={t} /> : null}
      </section>
    );
  },
  SeriesChart({ props }) {
    return <SeriesCard props={props} />;
  },
  AreaChart({ props }) {
    return <SeriesCard props={props} area />;
  },
  Sparkline({ props }) {
    const window = props.window || "hour";
    const f = useSeries(props.fact, window);
    const series = f.series;
    const n = series ? series.points.length : 0;
    const latest = series && n ? [...series.points].reverse().find((p) => p.value != null) : null;
    return (
      <section className="moab-card moab-sparkline">
        <div className="moab-row">
          <strong>{props.label}</strong>
          <span className="moab-muted">{windowCaption(series)}</span>
        </div>
        {!series ? (
          noData
        ) : series.empty ? (
          <EmptyState icon="chart" heading="No points in this window yet" body={pendingCaption(series) || "Readings in this time range will appear here."} />
        ) : (
          <div className="moab-tile-figure">
            <Spark points={sparkPoints(series)} label={`${props.label}, ${windowCaption(series)}`} t0={Date.parse(series.since)} t1={Date.parse(series.until)} width={200} height={40} className="moab-spark-wide" />
            {latest ? <span className="moab-big moab-spark-latest">{quantity(latest.value, series.unit)}</span> : null}
          </div>
        )}
        {series && !series.empty ? <Provenance f={f} /> : null}
      </section>
    );
  },
  MultiSeriesChart({ props }) {
    const window = props.window || "hour";
    const lines = useSeriesList(props.facts, window);
    const names = seriesNames(props.facts || []);
    const drawn = lines.map((l, i) => ({ ...l, i, name: names[i] })).filter((l) => l.series && !l.series.empty);
    const units = [...new Set(drawn.map((l) => l.series.unit || ""))];
    const first = drawn.length ? drawn[0].series : null;
    const geos = drawn.length ? multiGeometry(drawn.map((l) => l.series)) : [];
    const { w, h, left, right, top } = CHART;
    const unit = units.length === 1 ? units[0] : "";
    return (
      <section className="moab-card moab-chart moab-multi">
        <div className="moab-row">
          <strong>{props.label}</strong>
          <span className="moab-muted">{windowCaption(first || (lines.find((l) => l.series) || {}).series)}</span>
        </div>
        {drawn.length === 0 ? (
          lines.some((l) => l.series) ? <EmptyState icon="chart" heading="No points in this window yet" body={pendingCaption(lines.find((l) => l.series).series) || "Readings in this time range will appear here."} /> : noData
        ) : (
          <svg className="moab-chart-svg" viewBox={`0 0 ${w} ${h}`} role="img" aria-label={`${props.label}: ${drawn.length} series over ${windowCaption(first)}`}>
            {geos[0].ticks.map((t) => (
              <g key={t.v}>
                <line className="moab-chart-grid" x1={left} x2={w - right} y1={t.y} y2={t.y} />
                <text className="moab-chart-text" x={left - 6} y={t.y + 4} textAnchor="end">{fmt(t.v)}{unit ? ` ${unit}` : ""}</text>
              </g>
            ))}
            <text className="moab-chart-text" x={left} y={h - 6} textAnchor="start">{stamp(geos[0].t0, first, window)}</text>
            <text className="moab-chart-text" x={w - right} y={h - 6} textAnchor="end">{stamp(geos[0].t1, first, window)}</text>
            {drawn.map((l, k) => (
              <g key={l.ref + l.i} className={swatch(l.i)}>
                {geos[k].runs.filter((r) => r.length > 1).map((r, j) => <polyline key={j} className="moab-chart-line moab-multi-line" points={r.map((d) => `${d.x.toFixed(1)},${d.y.toFixed(1)}`).join(" ")} />)}
                {geos[k].dots.filter((d) => d.y != null).map((d) => (
                  <circle key={d.observed_at} className="moab-multi-dot" cx={d.x} cy={d.y} r={geos[k].dots.length > 60 ? 1.5 : 3}
                    {...chartDatum(l.name, `${quantity(d.value, l.series.unit)} · ${stamp(d.t, l.series, window)} · ${d.state} · ${d.mode}`)} />
                ))}
              </g>
            ))}
          </svg>
        )}
        <ul className="moab-legend">
          {lines.map((l, i) => {
            const latest = l.series && l.series.points.length ? [...l.series.points].reverse().find((p) => p.value != null) : null;
            return (
              <li key={l.ref + i} className="moab-legend-item">
                <span className={`moab-swatch ${swatch(i)}`} aria-hidden="true" />
                <span className="moab-legend-name" title={l.ref}>{names[i]}</span>
                {!l.series ? <span className="moab-muted">no data yet</span> : l.series.empty ? <span className="moab-muted">no points in this window yet</span> : (
                  <>
                    {latest ? <span className="moab-legend-latest">latest {quantity(latest.value, l.series.unit)}</span> : null}
                    <Provenance f={l} />
                  </>
                )}
              </li>
            );
          })}
        </ul>
        {units.length > 1 ? <div className="moab-muted">these series use different units ({units.map((u) => u || "none").join(", ")}) on one scale; read each by its own latest value</div> : null}
        {drawn.some((l) => l.series.truncated) ? <div className="moab-muted">earlier readings in this window were left out</div> : null}
        {drawn.length ? <div className="moab-muted moab-record">{recordLine(first)}</div> : null}
      </section>
    );
  },
  Gauge({ props }) {
    const [f, target, max, min] = useFacts([props.fact, props.target, props.max, props.min]);
    const number = (x) => (x && x.fact && x.fact.value && x.fact.value.number != null ? Number(x.fact.value.number) : null);
    const value = number(f);
    const unit = (f.fact && f.fact.value && f.fact.value.unit) || "";
    const g = value != null ? gaugeGeometry({ value, min: number(min), max: number(max), target: number(target), direction: props.direction || "lower_is_better", unit }) : null;
    const bounds = [["target", props.target, target], ["max", props.max, max], ["min", props.min, min]].filter(([, ref]) => ref);
    return (
      <section className="moab-card moab-gauge">
        <div className="moab-row">
          <strong>{props.label}</strong>
          {g && g.status !== "none" ? <Badge tone={g.status === "within" ? "ok" : "bad"}>{STATUS_WORD[g.status]}</Badge> : null}
        </div>
        {g ? (
          <>
            <GaugeDial g={g} text={quantity(value, unit)} label={`${props.label}: ${quantity(value, unit)} on a scale from ${fmt(g.lo)} to ${fmt(g.hi)}${target && number(target) != null ? `, target ${quantity(number(target), unit)}` : ""}`} />
            <div className="moab-muted">
              scale {fmt(g.lo)} to {fmt(g.hi)}{unit ? ` ${unit}` : ""}{g.scaleFromReading ? ", set from the reading" : ""}
              {g.targetFrac != null ? ` · target ${quantity(number(target), unit)}` : ""}
              {g.outside ? ` · the reading is ${g.outside} the scale` : ""}
            </div>
          </>
        ) : (
          <EmptyState icon="chart" heading="No reading" body="The gauge will appear when a numeric reading is available." />
        )}
        {f.fact ? <Provenance f={f} /> : null}
        {bounds.map(([name, , x]) => (
          <div key={name} className="moab-muted moab-gauge-bound">{name}: {number(x) != null ? quantity(number(x), unit) : "no data yet"} {number(x) != null ? <Provenance f={x} /> : null}</div>
        ))}
      </section>
    );
  },
  OutageHistory({ props }) {
    const window = props.window || "week";
    const f = useLog(props.fact, window, props.show, props.focus);
    const log = f.log;
    const shown = log ? log.entries : [];  // already narrowed by the server, then cut: `total` counts the narrowed list
    const expired = alertExpired(log, f.now);  // the card left open: its "ongoing" claims go when the alert read behind them has aged out
    const ongoing = expired ? 0 : shown.filter((e) => e.open && e.confirmed === true).length;
    const recorded = shown.filter((e) => e.open).length - ongoing;
    return (
      <section className="moab-card moab-outages">
        <div className="moab-row">
          <strong>{props.label}</strong>
          <span className="moab-muted">{windowCaption(log)}</span>
        </div>
        {!log ? (
          noData
        ) : !log.collected ? (
          <EmptyState icon="logs" heading="No outage history yet" body="Collected outage episodes will appear here." />
        ) : shown.length === 0 ? (
          outageEmpty(log, props.show, props.focus, Date.parse(log.since))
        ) : (
          <>
            {expired && recorded ? <div className="moab-muted moab-expired">the alert evidence behind this answer has expired, so no open episode is confirmed now; ask again to re-check</div> : null}
            <div className="moab-muted">
              {shown.length} {shown.length === 1 ? "episode" : "episodes"} · {ongoing} ongoing
              {recorded ? ` · ${recorded} open in the record, not confirmed now` : ""}
              {log.truncated ? ` · the newest ${log.entries.length} of ${log.total}` : ""}
            </div>
            <ul className="moab-outage-list">
              {shown.map((e) => <OutageRow key={e.id} e={e} log={log} now={f.now} stale={f.stale} expired={expired} />)}
            </ul>
          </>
        )}
        {log && log.collected && shown.length > 0 && log.covered_from && Date.parse(log.covered_from) > Date.parse(log.since) ? (
          <div className="moab-muted">record begins {new Date(log.covered_from).toLocaleString()}</div>
        ) : null}
        {log && log.collected && recordLine(log) ? <div className="moab-muted moab-record">{recordLine(log)}</div> : null}
        {log && log.collected ? <Provenance f={f} /> : null}
      </section>
    );
  },
  StatusRoster({ props }) {
    const f = useLog(props.fact, "week", "recorded", props.focus);
    const log = f.log;
    const rows = log ? log.entries : [];
    const counts = (log && log.context && log.context.counts) || {};
    return (
      <section className="moab-card moab-roster">
        <div className="moab-row">
          <strong>{props.label}</strong>
          {props.focus ? <span className="moab-muted">{props.focus}</span> : null}
        </div>
        {!log ? (
          noData
        ) : rows.length === 0 ? (
          <EmptyState icon="search" heading="No matching airports" body={props.focus ? `No airport on the roster matches ${props.focus}.` : "Airports will appear here when the roster is available."} />
        ) : (
          <>
            {rows.length > 1 ? (
              <div className="moab-muted">
                {Object.entries(counts).map(([state, n]) => `${n} ${state}`).join(" · ")}
              </div>
            ) : null}
            <ul className="moab-roster-list">{rows.map((r) => <RosterRow key={r.id} row={r} />)}</ul>
            {rosterCoverage(log)}
          </>
        )}
        {log && log.collected ? <Provenance f={f} /> : null}
      </section>
    );
  },
  ProblemsRollup({ props }) {
    const window = props.window || "today";
    const show = props.show || "recorded";
    const rank = props.rank || "recent";
    const f = useLog(props.fact, window, show, props.focus, rank);
    const log = f.log;
    const expired = alertExpired(log, f.now);  // the card left open outlived the alert read it rests on: withdraw every claim that rests on it
    const rows = log ? (expired ? log.entries.map(withdrawn) : log.entries) : [];
    const problems = rows.filter((r) => r.section === "problem");
    const unknown = rows.filter((r) => r.section === "undetermined");
    const coverage = (log && log.context && log.context.coverage) || {};
    const counts = (log && log.context && log.context.counts) || {};
    const served = log && log.context && log.context.rollup;
    const rollup = served && expired && served.if_expired ? { ...served, ...served.if_expired, counts: {} } : served;  // the per-state tally was of evidence that has expired
    return (
      <section className="moab-card moab-roster moab-problems">
        <div className="moab-row">
          <strong>{props.label}</strong>
          <span className="moab-muted">{windowCaption(log)}</span>
          {props.focus ? <span className="moab-muted">{props.focus}</span> : null}
        </div>
        {rollup && rank !== "frequent" ? <Headline rollup={rollup} /> : null}
        {expired ? <div className="moab-muted moab-expired">the alert evidence behind this answer has expired, so nothing here is confirmed now; ask again to re-check</div> : null}
        {!log ? (
          noData
        ) : !log.collected ? (
          <EmptyState icon="logs" heading="No problem history yet" body="Collected problem history will appear here." />
        ) : rows.length === 0 ? (
          <EmptyState icon="logs" heading="No matching problems" body={problemsEmpty(log)} />
        ) : (
          <>
            <div className="moab-muted">
              {counts.problem || 0} {(counts.problem || 0) === 1 ? "aid" : "aids"} with a problem · {expired ? 0 : counts.ongoing || 0} ongoing
              {rank === "frequent" ? " · ranked by how often each went down" : " · newest first"}
              {log.truncated ? ` · the first ${log.entries.length} of ${log.total}` : ""}
            </div>
            {problems.length ? <ul className="moab-roster-list">{problems.map((r) => <ProblemRow key={r.id} row={r} log={log} now={f.now} stale={f.stale} />)}</ul> : null}
            {unknown.length ? (
              <>
                <div className="moab-muted moab-problems-undetermined">cannot be determined from current evidence</div>
                <ul className="moab-roster-list">{unknown.map((r) => <ProblemRow key={r.id} row={r} log={log} now={f.now} stale={f.stale} />)}</ul>
              </>
            ) : null}
            {coverageNote(coverage) ? <div className="moab-muted">{coverageNote(coverage)}</div> : null}
          </>
        )}
        {log && log.collected ? <Provenance f={f} /> : null}
      </section>
    );
  },
  GateStepper({ props }) {
    const steps = useFacts(props.steps);
    return (
      <section className="moab-card moab-gate">
        <strong>{props.label}</strong>
        <ol className="moab-steps">
          {steps.map((s) => {
            const v = (s.fact && s.fact.value) || {};
            const noPrs = s.fact && !v.open_prs;
            const mainTone = { success: "ok", failure: "bad", pending: "warn", missing: "muted" }[v.main] || "muted";
            const tone = !s.fact ? "muted" : noPrs ? mainTone : v.failing ? "bad" : v.pending || v.missing ? "warn" : "ok";
            const word = !s.fact ? "unknown" : noPrs ? `main: ${v.main === "missing" ? "no run" : v.main}` : v.failing ? "failing" : v.pending ? "pending" : v.missing ? "missing" : "passing";
            return (
              <li key={s.ref} className={`moab-step moab-step-${tone}`}>
                <span className="moab-step-name">{v.check || s.ref.split(".").pop()}</span>
                <Badge tone={tone}>{word}</Badge>
                {s.fact && v.open_prs ? <span className="moab-muted">{v.passing}/{v.open_prs} open PRs pass</span> : null}
                <Provenance f={s} />
              </li>
            );
          })}
        </ol>
      </section>
    );
  },
  MergeItem({ props }) {
    const ctx = useContext(FactsContext);
    const refs = ctx.families[props.fact] || (props.fact.endsWith(".*") ? [] : [props.fact]);
    const items = useFacts(refs);
    if (!items.length) {
      return <section className="moab-card moab-merge"><EmptyState icon="logs" heading="No open pull requests" body="Open pull requests will appear here." /></section>;
    }
    return (
      <>
        {items.map((f) => {
          const v = (f.fact && f.fact.value) || {};
          const open = f.fact && !f.fact.retired && !v.closed;
          return (
            <section className="moab-card moab-merge" key={f.ref}>
              {open ? (
                <>
                  <div className="moab-row">
                    <strong>#{v.number} {v.title}</strong>
                    {v.draft ? <Badge tone="warn">draft</Badge> : null}
                    <Badge tone={v.blocking && v.blocking.length ? "bad" : "ok"}>{v.blocking && v.blocking.length ? "blocked" : "ready to merge"}</Badge>
                  </div>
                  <div className="moab-muted">{v.author} · {v.branch}</div>
                  {v.blocking && v.blocking.length ? <ul>{v.blocking.map((x) => <li key={x}>{x}</li>)}</ul> : null}
                </>
              ) : (
                f.fact ? <span className="moab-muted">no longer open</span> : noData
              )}
              {f.fact ? <Provenance f={f} /> : null}
            </section>
          );
        })}
      </>
    );
  },
  CostBars({ props }) {
    const series = useFacts(props.series);
    const max = Math.max(1, ...series.map((s) => (s.fact && s.fact.value && s.fact.value.number) || 0));
    return (
      <section className="moab-card moab-cost">
        <strong>{props.label}</strong>
        {series.map((s) => {
          const n = (s.fact && s.fact.value && s.fact.value.number) || 0;
          return (
            <div key={s.ref} className="moab-bar-row">
              <span className="moab-level-name">{s.ref.split(".").slice(-2).join(" ")}</span>
              <span className="moab-bar"><span style={{ width: `${(100 * n) / max}%` }} /></span>
              <span>{s.fact ? `${n} ${(s.fact.value || {}).unit || ""}` : "—"}</span>
              <Provenance f={s} />
            </div>
          );
        })}
      </section>
    );
  },
};
