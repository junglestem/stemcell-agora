// The board library (#362, phase 1): Moab-native renderers for the @openuidev/dashboard-library catalog's names (docs/board-library.md). Dashboard, Section, Row and Card lay widgets out on a
// twelve-column grid; Kpis/Kpi/Trend, Table/Column, TimeSeries/Series, Bars, Leaderboard and Donut draw one dataset's rows; FilterBar and its PeriodPicker, DateRangeFilter and SelectFilter are the board's controls, and a bar, a slice or a ranking row can be picked to filter the rest (#362, WS9). Hand-drawn SVG and HTML, no
// library, and every colour a --dt-* token or a series colour, so a board follows the display theme (Standard, Showcase, Editorial, Compact) and light and dark with no code of its own.
// Every widget reads a dataset of the one answer (a query, read once), so two widgets reading the same query show the same figures; each shows its own empty state and its own freshness.
import React, { Component, useEffect, useLayoutEffect, useRef, useState } from "react";
import { flushSync } from "react-dom";
import { useRenderNode } from "@openuidev/react-lang";
import { Coverage, Provenance, Spark, chartDatum, fmt, niceCeil, pieGeometry, renderers as base, swatch, useControls, useDataset } from "./components.jsx";
import { aggregate, cellText, choices, displayDate, figure, grouped, ranking, slices, sortRows, TABLE_PAGE, timeSeries, totals, trend } from "./datasets.js";
import { EmptyState, noData, noRows } from "./empty-state.jsx";
import { activeCount, clearPatch, picks } from "./controls.js";
import { CANONICAL_PAGE_ROWS, boardUnits, groupsFor, pageUnits, rowsForBoard, titledSections } from "./stage.js";

const nodes = (list) => (Array.isArray(list) ? list : []).filter((n) => n && n.props);
const propsOf = (list) => nodes(list).map((n) => n.props);
const words = (name) => String(name).replace(/_/g, " ");
const AXIS = new Intl.NumberFormat("en-US", { notation: "compact", maximumFractionDigits: 1 });
const SPANS = { quarter: 3, third: 4, half: 6, "two-thirds": 8, "three-quarters": 9, full: 12 }; // the twelve-column grid (apps/registry/composition.py holds the same table)
const numeric = (field) => field && (field.type === "decimal" || field.type === "integer");
const fieldOf = (dataset, name) => (dataset?.fields || []).find((f) => f.name === name);

// One widget that cannot be drawn is that widget's problem, never the board's.
class Guard extends Component {
  constructor(props) { super(props); this.state = { failed: false }; }
  static getDerivedStateFromError() { return { failed: true }; }
  render() { return this.state.failed ? <span className="moab-muted moab-b-empty" role="alert">this widget could not be drawn</span> : this.props.children; }
}

// The widget's own header line: what it measures, in the dataset's words.
const Footer = ({ dataset, f }) => (<><Coverage dataset={dataset} />{f.fact ? <Provenance f={f} /> : null}</>);

// A widget's three honest states: nothing staged yet, nothing matching, or the figures.
function Widget({ dataset, f, empty, children, className = "" }) {
  return (
    <div className={`moab-b-widget ${className}`}>
      {!dataset || !f.fact ? noData : empty ? noRows : children}
      <Footer dataset={dataset} f={f} />
    </div>
  );
}

// --- structure -----------------------------------------------------------------------------------------------------------------------------------

function StepChevron({ direction }) {
  return (
    <svg viewBox="0 0 24 24" aria-hidden="true">
      <path d={direction === "prev" ? "m15 18-6-6 6-6" : "m9 18 6-6-6-6"} />
    </svg>
  );
}

// The conversation's board is not a sized stage (#558): every row is on the page and the
// results pane scrolls. Fullscreen, present, and a pinned kiosk still measure the canvas.
function chatAnswerAtNaturalHeight(board) {
  const stage = board.closest(".board-stage");
  if (!stage || !stage.closest("#thread")) return false;
  if (stage.hasAttribute("data-kiosk") || stage.classList.contains("board-stage-present")) return false;
  const full = document.fullscreenElement;
  if (full && (full === stage || full.contains(stage))) return false;
  return true;
}

// E14, on the board: pale chevrons around the solid current-page indicator. Shown only when the
// canvas cannot hold every row. The shell turns pages from here too, when the board — not the
// question box — has focus.
function BoardPager({ page, pages, onPage }) {
  if (pages < 2) return null;
  return (
    <nav className="board-pager list-footer" aria-label="Board pages">
      <button type="button" className="board-page-step" aria-label="Previous page" disabled={page === 0} onClick={() => onPage(-1)}>
        <StepChevron direction="prev" />
      </button>
      <span className="list-page-current" aria-current="page" aria-label={`Page ${page + 1}`}>{page + 1}</span>
      <button type="button" className="board-page-step" aria-label="Next page" disabled={page >= pages - 1} onClick={() => onPage(1)}>
        <StepChevron direction="next" />
      </button>
    </nav>
  );
}

function Dashboard({ props }) {
  const renderNode = useRenderNode();
  const boardRef = useRef(null);
  const pagesRef = useRef(1);
  const [rowsPerPage, setRowsPerPage] = useState(CANONICAL_PAGE_ROWS);
  const [page, setPage] = useState(0);
  const [printing, setPrinting] = useState(false);
  const children = props.children || [];
  const after = children.findIndex((c) => c?.typeName === "FilterBar") + 1; // the active choices sit right under the filter bar, or at the top of a board that has none
  const units = boardUnits(children.slice(Math.max(after, 0)));
  const unitsRef = useRef(units);
  unitsRef.current = units;
  const layout = pageUnits(units, rowsPerPage, page);
  const groups = groupsFor(printing ? units : layout.units);
  pagesRef.current = layout.pages;
  const headerKey = units.map((unit) => {
    const section = unit.section?.props || {};
    return `${section.title || ""}\n${section.description || ""}`;
  }).join("\n");
  const probes = titledSections(units);

  useEffect(() => {
    const node = boardRef.current;
    if (!node) return undefined;
    const onPage = (event) => {
      const detail = event.detail;
      const delta = typeof detail === "number" ? detail : detail?.delta || 0;
      const wrap = Boolean(detail && typeof detail === "object" && detail.wrap);
      setPage((current) => {
        const count = pagesRef.current;
        const base = Math.min(current, count - 1);
        const next = base + delta;
        if (wrap) return ((next % count) + count) % count;
        if (next < 0 || next >= count) return base;
        return next;
      });
    };
    node.addEventListener("board-page", onPage);
    const print = node.closest("#analytics-results");
    // The browser captures the document immediately after beforeprint.
    const beforePrint = () => flushSync(() => setPrinting(true));
    const afterPrint = () => setPrinting(false);
    if (print) {
      window.addEventListener("beforeprint", beforePrint);
      window.addEventListener("afterprint", afterPrint);
    }
    return () => {
      node.removeEventListener("board-page", onPage);
      window.removeEventListener("beforeprint", beforePrint);
      window.removeEventListener("afterprint", afterPrint);
    };
  }, []);

  useEffect(() => {
    setPage((current) => Math.min(current, pagesRef.current - 1));
  }, [layout.pages]);

  useLayoutEffect(() => {
    const board = boardRef.current;
    if (!board) return undefined;
    // Header heights are read from the probe, which stays mounted on every page.
    // The pages on screen must not be an input: two titled sections at the fit
    // threshold otherwise alternate and retrigger this effect.
    const measure = () => {
      const list = unitsRef.current;
      let reserved = 16;
      for (const selector of [".moab-b-filterbar", ".moab-b-active"]) {
        const node = board.querySelector(selector);
        if (node) reserved += node.offsetHeight;
      }
      const heights = [];
      board.querySelectorAll("[data-section-probe]").forEach((node) => {
        heights[Number(node.dataset.sectionProbe)] = node.offsetHeight;
      });
      const order = titledSections(list);
      if (chatAnswerAtNaturalHeight(board)) {
        const all = Math.max(list.length, 1);
        setRowsPerPage((current) => (current === all ? current : all));
        return;
      }
      const fit = rowsForBoard(board.clientHeight, reserved, list, (section) => heights[order.indexOf(section)] || 0);
      setRowsPerPage((current) => (current === fit ? current : fit));
    };
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(board);
    board.querySelectorAll("[data-section-probe]").forEach((node) => observer.observe(node));
    document.addEventListener("fullscreenchange", measure);
    return () => {
      document.removeEventListener("fullscreenchange", measure);
      observer.disconnect();
    };
  }, [headerKey, units.length]);

  return (
    <div className="moab-board" data-board="" data-pages={layout.pages} data-page={layout.index + 1} data-rows-per-page={rowsPerPage} ref={boardRef}>
      {children.slice(0, Math.max(after, 0)).map((c, i) => <React.Fragment key={i}>{renderNode(c)}</React.Fragment>)}
      <ActiveChoices />
      <div className="moab-b-head-probe" aria-hidden="true">
        {probes.map((section, index) => (
          <header className="moab-b-section-head" data-section-probe={index} key={index}>
            <h2>{section.props.title}</h2>
            {section.props.description ? <p>{section.props.description}</p> : null}
          </header>
        ))}
      </div>
      <div className="moab-b-pages">
        {groups.map((group, i) => (
          <section className="moab-b-section" key={`${group.section.props?.title || "section"}-${i}`}>
            {group.section.props?.title ? (
              <header className="moab-b-section-head">
                <h2>{group.section.props.title}</h2>
                {group.section.props.description ? <p>{group.section.props.description}</p> : null}
              </header>
            ) : null}
            {group.rows.map((row, j) => <React.Fragment key={j}>{renderNode(row)}</React.Fragment>)}
          </section>
        ))}
      </div>
      <BoardPager page={layout.index} pages={layout.pages} onPage={(delta) => boardRef.current?.dispatchEvent(new CustomEvent("board-page", { detail: delta }))} />
    </div>
  );
}

function Section({ props }) {
  const renderNode = useRenderNode();
  return (
    <section className="moab-b-section">
      {props.title ? <header className="moab-b-section-head"><h2>{props.title}</h2>{props.description ? <p>{props.description}</p> : null}</header> : null}
      {(props.rows || []).map((r, i) => <React.Fragment key={i}>{renderNode(r)}</React.Fragment>)}
    </section>
  );
}

// A row's cards take their widths on twelve columns. A row that falls short shares the spare columns out (the last cards take the remainder), so a stored board never shows a hole.
export function rowSpans(widths) {
  const spans = widths.map((w) => SPANS[w || "half"] || 6);
  const total = spans.reduce((a, b) => a + b, 0);
  if (total >= 12 || spans.length === 0) return spans;
  const spare = 12 - total;
  return spans.map((s, i) => s + Math.floor(spare / spans.length) + (i >= spans.length - (spare % spans.length) ? 1 : 0));
}

function Row({ props }) {
  const renderNode = useRenderNode();
  const items = props.items || [];
  const spans = rowSpans(items.map((c) => c?.props?.width));
  return (
    <div className="moab-b-row" data-height={props.height || undefined}>
      {items.map((c, i) => <div key={i} className="moab-b-cell" style={{ "--span": spans[i] }} data-width={c?.props?.width || "half"}>{renderNode(c)}</div>)}
    </div>
  );
}

function Card({ props }) {
  const renderNode = useRenderNode();
  return (
    <section className="moab-card moab-b-card" aria-label={props.title}>
      <header className="moab-b-card-head"><h3>{props.title}</h3>{props.subtitle ? <p className="moab-muted">{props.subtitle}</p> : null}</header>
      <div className="moab-b-card-body"><Guard>{(props.content || []).map((c, i) => <React.Fragment key={i}>{renderNode(c)}</React.Fragment>)}</Guard></div>
    </section>
  );
}

// --- filters ------------------------------------------------------------------------------------------------------------------------------------

function FilterBar({ props }) {
  const renderNode = useRenderNode();
  return <div className="moab-b-filterbar" role="toolbar" aria-label="Board filters">{(props.filters || []).map((c, i) => <React.Fragment key={i}>{renderNode(c)}</React.Fragment>)}</div>;
}

export const PERIODS = [["", "All"], ["week", "Week"], ["month", "Month"], ["quarter", "Quarter"], ["year", "Year"]];

// One filter's frame: its label, its inputs, and what a re-run is doing. A filter that cannot re-run (no saved view) shows where it stands and says so, never silently does nothing.
function PickerFrame({ label, children }) {
  const { change, pending, error } = useControls();
  return (
    <div className="moab-b-picker" role="group" aria-label={label} aria-busy={pending || undefined}>
      <span className="moab-b-picker-label moab-muted">{label}</span>
      {children}
      {pending ? <span className="moab-muted">updating…</span> : null}
      {!change ? <span className="moab-muted">save this view to change it</span> : null}
      {error ? <span role="alert" className="moab-errors">{error}</span> : null}
    </div>
  );
}

// A trailing period over a date field of a query: a parameter of the saved view's bound query (#238's channel), so a choice re-runs the view on the server, every widget redraws from the fresh rows
// and no model is called. Without a saved view to re-run it shows where it stands and says so.
function PeriodPicker({ props }) {
  const { params, change, pending } = useControls();
  const current = (params.period || {})[props.dataset] || "";
  return (
    <PickerFrame label={props.label || "Period"}>
      <div className="moab-seg">
        {PERIODS.map(([id, text]) => <button key={id || "all"} type="button" className="moab-btn" aria-pressed={current === id} disabled={!change || pending} onClick={() => change({ period: { [props.dataset]: id } })}>{text}</button>)}
      </div>
    </PickerFrame>
  );
}

// Any stretch of days over a date field (#362, WS9): a `range` parameter of the saved view's bound query, applied on the server to the staged snapshot. Each input commits when it holds a whole date;
// clearing both removes the range. The inputs are keyed on the accepted value, so the server's answer, not the typing, is what they show once a change lands.
function DateRangeFilter({ props }) {
  const { params, change, pending } = useControls();
  const current = (params.range || {})[props.dataset] || {};
  const set = (end, value) => change({ range: { [props.dataset]: { ...current, [end]: value } } });
  const label = props.label || "Dates";
  return (
    <PickerFrame label={label}>
      <span className="moab-b-range">
        {[["from", "From"], ["to", "To"]].map(([end, text]) => (
          <label key={end} className="moab-b-range-end"><span className="moab-muted">{text}</span>
            <input key={current[end] || ""} type="date" className="moab-b-date" defaultValue={current[end] || ""} aria-label={`${label} ${text.toLowerCase()}`} disabled={!change || pending} onChange={(e) => set(end, e.target.value)} />
          </label>
        ))}
        {current.from || current.to ? <button type="button" className="moab-btn" disabled={!change || pending} onClick={() => change({ range: { [props.dataset]: {} } })}>Clear</button> : null}
      </span>
    </PickerFrame>
  );
}

// One dimension of a query (a client, a status): an equality `filters` parameter of the saved view's bound query, the same channel a TableFilter uses, so every widget over the query narrows on the
// server. The values are the ones the server read from the same snapshot with this filter left off (so choosing one never hides the rest); a board that came with none lists what its rows hold.
function SelectFilter({ props }) {
  const { params, change, pending, options } = useControls();
  const { dataset } = useDataset(props.dataset);
  const current = ((params.filters || {})[props.dataset] || {})[props.field] || "";
  const listed = options?.[props.dataset]?.[props.field] ?? choices(dataset, props.field);
  const values = current && !listed.includes(current) ? [current, ...listed] : listed;
  const label = props.label || words(props.field);
  return (
    <PickerFrame label={label}>
      <abos-dropdown variant="filter" data-variant="filter">
        <select className="moab-b-select" aria-label={label} value={current} disabled={!change || pending} onChange={(e) => change({ filters: { [props.dataset]: { [props.field]: e.target.value } } })}>
          <option value="">All</option>
          {values.map((v) => <option key={v} value={v}>{displayDate(v)}</option>)}
        </select>
      </abos-dropdown>
    </PickerFrame>
  );
}

// What is narrowing the board right now: a chip for each value picked in a widget (click one to put it back) and a way to clear every choice. Nothing is drawn while nothing is chosen.
function ActiveChoices() {
  const { params, change, pending } = useControls();
  const chosen = picks(params);
  if (!change || activeCount(params) === 0) return null;
  return (
    <div className="moab-b-active" role="status" aria-label="Active filters" aria-busy={pending || undefined}>
      <span className="moab-muted">{activeCount(params)} {activeCount(params) === 1 ? "filter" : "filters"} on</span>
      {chosen.map(({ alias, field, value }) => (
        <button key={`${alias}.${field}`} type="button" className="moab-b-chip" disabled={pending} title="Remove this filter" onClick={() => change({ select: { [alias]: { [field]: "" } } })}>{words(field)}: {displayDate(value)} <span aria-hidden="true">×</span></button>
      ))}
      <button type="button" className="moab-btn" disabled={pending} onClick={() => change(clearPatch(params))}>Clear all</button>
    </div>
  );
}

// A value picked in a widget filters the rest of the board (#362, WS9): the same equality condition a SelectFilter adds, on the widget's own category field. The widget that was picked in reads the
// query with its own pick left off (the server sends it beside the narrowed one), so it keeps every choice on show, the picked one marked, and a second click puts it back. Only a category whose
// label IS its value can be picked (text, enum, date); a missing value ("none") and a folded one ("other") are not values.
const PICKABLE = new Set(["string", "enum", "date"]);
function usePick(props) {
  const { params, change, pending } = useControls();
  const chosen = ((params.select || {})[props.dataset] || {})[props.category] || "";
  const whole = useDataset(`${props.dataset}|${props.category}`);
  const narrowed = useDataset(props.dataset);
  const shown = chosen && whole.dataset ? whole : narrowed;
  const spec = fieldOf(narrowed.dataset, props.category);
  const can = Boolean(change) && !pending && Boolean(spec) && PICKABLE.has(spec.type);
  const pick = can ? (label) => (label === "none" || label === "other" ? null : change({ select: { [props.dataset]: { [props.category]: label === chosen ? "" : label } } })) : null;
  const cls = (label) => (chosen ? (label === chosen ? "moab-b-picked" : "moab-b-dim") : "");
  return { ...shown, chosen, pick, cls, pickable: (label) => Boolean(pick) && label !== "none" && label !== "other" };
}


// A category's name in a widget: a button when a viewer can pick it, plain text when not.
function Name({ label, shown, className, title }) {
  const text = displayDate(label);
  if (!shown.pickable(label)) return <span className={className} title={title && displayDate(title)}>{text}</span>;
  return <button type="button" className={`moab-b-pick ${className}`} aria-pressed={shown.chosen === label} title={shown.chosen === label ? `Show all again` : `Filter the board to ${text}`} onClick={() => shown.pick(label)}>{text}</button>;
}

// --- metrics ------------------------------------------------------------------------------------------------------------------------------------

function Kpis({ props }) {
  const renderNode = useRenderNode();
  const items = props.items || [];
  return <div className="moab-b-kpis" data-count={items.length}>{items.map((c, i) => <React.Fragment key={i}>{renderNode(c)}</React.Fragment>)}</div>;
}

function Kpi({ props }) {
  const { dataset, f } = useDataset(props.dataset);
  const field = fieldOf(dataset, props.field);
  const figures = dataset && f.fact ? aggregate(dataset, props.aggregate, props.field) : [];
  const by = props.chart?.props?.by;
  const runs = dataset && f.fact && by ? trend(dataset, props.aggregate, props.field, by) : [];
  const verb = { count: "rows", sum: "total", max: "largest", min: "smallest" }[props.aggregate];
  return (
    <section className="moab-card moab-b-kpi">
      <div className="moab-b-kpi-label"><strong>{props.label}</strong><span className="moab-muted">{verb}{props.field ? ` of ${words(props.field)}` : ""}</span></div>
      {!dataset || !f.fact ? noData : figures.length === 0 ? (props.aggregate === "count" ? <span className="moab-muted">0</span> : noRows) : (
        <div className="moab-b-kpi-figures">{figures.map((g) => {
          const run = runs.find((r) => r.currency === g.currency);
          const text = props.format === "compact" ? figure(field, props.aggregate, g.scaled ?? BigInt(g.rows) * 1000000n, "compact") : g.value;
          return (
            <div key={g.currency} className="moab-figure">
              <span className="moab-big">{text}</span>{g.currency ? <span className="moab-muted"> {g.currency}</span> : null}
              {run ? <div className="moab-b-kpi-trend"><Spark values={run.values} label={`${props.label} by ${words(by)}`} width={120} height={28} className="moab-spark-tile" /><span className="moab-muted">by {words(by)}</span></div> : null}
            </div>
          );
        })}</div>
      )}
      {props.hint ? <div className="moab-muted moab-b-hint">{props.hint}</div> : null}
      <Footer dataset={dataset} f={f} />
    </section>
  );
}

// --- tables -------------------------------------------------------------------------------------------------------------------------------------

function Table({ props }) {
  const { dataset, f } = useDataset(props.dataset);
  const [sort, setSort] = useState({ name: "", direction: "asc" });
  const [page, setPage] = useState(0);
  const columns = propsOf(props.columns).map((c) => ({ ...c, spec: fieldOf(dataset, c.field) })).filter((c) => c.spec);
  const rows = dataset?.rows || [];
  const ordered = sortRows(rows, columns.find((c) => c.field === sort.name)?.spec, sort.direction);
  const pages = Math.max(1, Math.ceil(ordered.length / TABLE_PAGE));
  const at = Math.min(page, pages - 1);
  const shown = ordered.slice(at * TABLE_PAGE, (at + 1) * TABLE_PAGE);
  const sums = dataset ? totals(dataset, columns) : {};
  const maxes = {};
  for (const c of columns) if (c.kind === "bar" && numeric(c.spec)) maxes[c.field] = rows.reduce((m, r) => { const v = Number(r[c.field]); return Number.isFinite(v) && v > m ? v : m; }, 0);
  const sortBy = (name) => { setSort((s) => (s.name === name ? { name, direction: s.direction === "asc" ? "desc" : "asc" } : { name, direction: "asc" })); setPage(0); };
  const kindOf = (c) => c.kind || (numeric(c.spec) ? "number" : "text");
  const gap = !dataset || !f.fact ? noData : !columns.length || !rows.length
    ? <EmptyState icon="table" heading="No matching rows" body="No records match the current selection." />
    : null;
  return (
    <div className="moab-b-widget moab-b-table">
      {columns.length ? (
        <div className="moab-table-wrap">
          <table className="moab-table">
            <thead><tr>{columns.map((c) => (
              <th key={c.field} scope="col" title={c.spec.description} className={kindOf(c) === "number" || kindOf(c) === "bar" ? "moab-num" : ""} aria-sort={sort.name === c.field ? (sort.direction === "asc" ? "ascending" : "descending") : "none"}>
                <button type="button" className="moab-b-sort" onClick={() => sortBy(c.field)}>{c.label || words(c.field)}<span aria-hidden="true">{sort.name === c.field ? (sort.direction === "asc" ? " ▲" : " ▼") : ""}</span></button>
              </th>
            ))}</tr></thead>
            <tbody>{gap ? <tr><td className="empty-state-cell" colSpan={columns.length}>{gap}</td></tr> : shown.map((row, i) => (
              <tr key={i}>{columns.map((c) => {
                const kind = kindOf(c);
                const text = cellText(row[c.field], c.spec, row, dataset.currency_field, c.format);
                return (
                  <td key={c.field} className={kind === "number" || kind === "bar" ? "moab-num" : ""}>
                    {kind === "primary" ? <strong>{text}</strong>
                      : kind === "badge" ? (text === "—" ? text : <span className="moab-b-badge">{text}</span>)
                      : kind === "bar" ? <span className="moab-b-cellbar"><span className="moab-dbar-track" aria-hidden="true"><span className="moab-dbar-fill" style={{ width: `${maxes[c.field] > 0 ? Math.max(0, Math.min(100, (Number(row[c.field]) / maxes[c.field]) * 100)) : 0}%` }} /></span>{text}</span>
                      : text}
                  </td>
                );
              })}</tr>
            ))}</tbody>
            {Object.keys(sums).length ? (
              <tfoot><tr>{columns.map((c, i) => (
                <td key={c.field} className={kindOf(c) === "number" || kindOf(c) === "bar" ? "moab-num" : ""}>
                  {sums[c.field] ? sums[c.field].map((p) => <div key={p.currency}>{c.total === "average" ? "avg " : ""}{p.value}{p.currency ? ` ${p.currency}` : ""}</div>) : i === 0 ? "Total" : null}
                </td>
              ))}</tr></tfoot>
            ) : null}
          </table>
        </div>
      ) : gap}
      {pages > 1 ? (
        <nav className="moab-b-pager" aria-label="Table pages">
          <button type="button" className="moab-btn" disabled={at === 0} onClick={() => setPage(at - 1)}>Previous</button>
          <span className="moab-muted">page {at + 1} of {pages}</span>
          <button type="button" className="moab-btn" disabled={at >= pages - 1} onClick={() => setPage(at + 1)}>Next</button>
        </nav>
      ) : null}
      <Footer dataset={dataset} f={f} />
    </div>
  );
}

// --- trends -------------------------------------------------------------------------------------------------------------------------------------

const TS = { w: 420, h: 220, left: 44, right: 12, top: 12, bottom: 30 };

// Pure geometry for a TimeSeries panel, exported for tests: every series of the panel on one set of axes (zero up to a round ceiling, or down to a round floor when a value is negative). A line or an area
// is placed by the TIME of its date; bars by the date's place in the order. A missing value breaks the line (null), never a zero.
export function timeGeometry(panel, type = "line") {
  const { w, h, left, right, top, bottom } = TS;
  const all = panel.series.flatMap((s) => s.values).filter((v) => v !== null);
  const hi = Math.max(0, ...all);
  const lo = Math.min(0, ...all);
  const yMax = hi > 0 ? niceCeil(hi) : lo < 0 ? 0 : 1;
  const yMin = lo < 0 ? -niceCeil(-lo) : 0;
  const stamps = panel.dates.map((d) => Date.parse(d));
  const timed = type !== "bar" && stamps.every((t) => Number.isFinite(t)) && stamps.length > 1;
  const t0 = Math.min(...stamps), t1 = Math.max(...stamps);
  const n = panel.dates.length;
  const x = (i) => (timed ? left + ((stamps[i] - t0) / Math.max(1, t1 - t0)) * (w - left - right) : left + ((i + 0.5) / n) * (w - left - right));
  const y = (v) => top + ((yMax - v) / (yMax - yMin)) * (h - top - bottom);
  const lines = panel.series.map((s) => {
    const runs = [];
    let open = false;
    s.values.forEach((v, i) => {
      if (v === null) { open = false; return; }
      const dot = { x: x(i), y: y(v), i };
      if (open) runs[runs.length - 1].push(dot); else runs.push([dot]);
      open = true;
    });
    return runs;
  });
  const ticks = yMin < 0 && yMax > 0 ? [yMin, 0, yMax] : [yMin, (yMin + yMax) / 2, yMax];
  return { lines, x, y, yMin, yMax, baseline: y(0), ticks: ticks.map((v) => ({ v, y: y(v) })), band: n ? (w - left - right) / n : 0 };
}

// A run of points as a path: joined straight (linear, the default), in steps, or smoothly (a curve with level tangents at each point, so it never overshoots the data).
export function runPath(run, curve = "linear") {
  const at = (d) => `${d.x.toFixed(1)},${d.y.toFixed(1)}`;
  if (curve === "step") return `M${at(run[0])}${run.slice(1).map((d, i) => ` H${d.x.toFixed(1)} V${d.y.toFixed(1)}`).join("")}`;
  if (curve === "smooth") return `M${at(run[0])}${run.slice(1).map((d, i) => { const p = run[i], mid = (p.x + d.x) / 2; return ` C${mid.toFixed(1)},${p.y.toFixed(1)} ${mid.toFixed(1)},${d.y.toFixed(1)} ${at(d)}`; }).join("")}`;
  return `M${run.map(at).join(" L")}`;
}

function TimeSeries({ props }) {
  const { dataset, f } = useDataset(props.dataset);
  const specs = propsOf(props.series).map((s) => ({ name: s.name, aggregate: s.aggregate, field: s.field }));
  const panels = dataset && f.fact ? timeSeries(dataset, props.by, specs) : [];
  const type = props.type || "line";
  const several = specs.length > 1;
  return (
    <Widget dataset={dataset} f={f} empty={panels.length === 0} className="moab-b-timeseries">
      {panels.map((panel) => {
        const g = timeGeometry(panel, type);
        const tone = (i) => (several ? `moab-chart-line moab-multi-line ${swatch(i)}` : "moab-chart-line");
        const label = `${specs.map((s) => s.name).join(", ")} by ${words(props.by)}: ${panel.dates.length} ${panel.dates.length === 1 ? "date" : "dates"}`;
        return (
          <div key={panel.currency} className="moab-b-panel">
            {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
            {several ? <ul className="moab-legend moab-b-legend">{specs.map((s, i) => <li key={s.name} className="moab-legend-item"><span className={`moab-swatch ${swatch(i)}`} aria-hidden="true" /><span className="moab-legend-name">{s.name}</span></li>)}</ul> : null}
            {panel.dates.length < 2 ? (
              <ul className="moab-legend">{panel.series.map((s) => <li key={s.name} className="moab-legend-item"><span className="moab-legend-name">{s.name}</span><span className="moab-legend-latest">{s.texts[0] ?? "—"}</span><span className="moab-muted">{displayDate(panel.dates[0])}</span></li>)}</ul>
            ) : (
              <svg className="moab-chart-svg moab-b-ts-svg" viewBox={`0 0 ${TS.w} ${TS.h}`} role="img" aria-label={label}>
                {g.ticks.map((t) => (
                  <g key={t.v}><line className="moab-chart-grid" x1={TS.left} x2={TS.w - TS.right} y1={t.y} y2={t.y} /><text className="moab-chart-text" x={TS.left - 6} y={t.y + 4} textAnchor="end">{AXIS.format(t.v)}</text></g>
                ))}
                <text className="moab-chart-text" x={TS.left} y={TS.h - 8} textAnchor="start">{displayDate(panel.dates[0])}</text>
                <text className="moab-chart-text" x={TS.w - TS.right} y={TS.h - 8} textAnchor="end">{displayDate(panel.dates[panel.dates.length - 1])}</text>
                {type === "bar" ? panel.series.map((s, si) => s.values.map((v, i) => {
                  if (v === null) return null;
                  const bw = Math.max(2, (g.band * 0.7) / panel.series.length);
                  const bx = g.x(i) - (g.band * 0.35) + si * bw;
                  const top = Math.min(g.y(v), g.baseline), height = Math.abs(g.y(v) - g.baseline);
                  return <rect key={`${si}-${i}`} className={`moab-b-tsbar ${several ? swatch(si) : ""}`} x={bx} y={top} width={bw} height={Math.max(1, height)} {...chartDatum(s.name, `${s.texts[i]} · ${panel.dates[i]}`)} />;
                })) : g.lines.map((runs, si) => (
                  <g key={si}>
                    {type === "area" ? runs.filter((r) => r.length > 1).map((r, i) => <path key={`a${i}`} className={`moab-b-tsfill ${several ? swatch(si) : "moab-b-tsfill-one"}`} d={`${runPath(r, props.curve)} L${r[r.length - 1].x.toFixed(1)},${g.baseline} L${r[0].x.toFixed(1)},${g.baseline} Z`} />) : null}
                    {runs.map((r, i) => (r.length > 1 ? <path key={i} className={tone(si)} d={runPath(r, props.curve)} /> : null))}
                    {runs.flat().map((d) => <circle key={d.i} className={several ? `moab-multi-dot ${swatch(si)}` : "moab-chart-dot"} cx={d.x} cy={d.y} r={panel.dates.length > 40 ? 1.5 : 3.5} {...chartDatum(panel.series[si].name, `${panel.series[si].texts[d.i]} · ${panel.dates[d.i]}`)} />)}
                  </g>
                ))}
              </svg>
            )}
            {panel.dates.length >= 2 ? (
              <details className="moab-chart-table"><summary>figures</summary>
                <table><thead><tr><th>{words(props.by)}</th>{panel.series.map((s) => <th key={s.name}>{s.name}</th>)}</tr></thead>
                  <tbody>{panel.dates.map((d, i) => <tr key={d}><td>{displayDate(d)}</td>{panel.series.map((s) => <td key={s.name}>{s.texts[i] ?? "—"}</td>)}</tr>)}</tbody></table>
              </details>
            ) : null}
          </div>
        );
      })}
    </Widget>
  );
}

// --- comparison ---------------------------------------------------------------------------------------------------------------------------------

function Bars({ props }) {
  const shown = usePick(props);
  const { dataset, f } = shown;
  const specs = propsOf(props.series).map((s) => ({ name: s.name, aggregate: s.aggregate, field: s.field }));
  const panels = dataset && f.fact ? grouped(dataset, props.category, specs) : [];
  const several = specs.length > 1;
  const vertical = props.orientation === "vertical";
  const compact = (bar, spec) => (props.format === "compact" && bar.scaled !== null ? figure(fieldOf(dataset, spec.field), spec.aggregate, bar.scaled, "compact") : bar.value);
  return (
    <Widget dataset={dataset} f={f} empty={panels.length === 0} className={`moab-b-bars ${several ? "moab-b-multi" : ""}`}>
      {panels.map((panel) => (
        <div key={panel.currency} className="moab-dbar-panel">
          {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
          {several ? <ul className="moab-legend moab-b-legend">{specs.map((s, i) => <li key={s.name} className="moab-legend-item"><span className={`moab-swatch ${swatch(i)}`} aria-hidden="true" /><span className="moab-legend-name">{s.name}</span></li>)}</ul> : null}
          {vertical ? (
            <div className="moab-b-cols" role="img" aria-label={`${specs.map((s) => s.name).join(", ")} by ${words(props.category)}: ${panel.groups.map((g) => `${g.label} ${g.bars.map((b) => b.value).join(" / ")}`).join(", ")}`}>
              {panel.groups.map((g) => (
                <div key={g.label} className={`moab-b-col ${shown.cls(g.label)}`}>
                  <div className="moab-b-colbars">{g.bars.map((b, i) => (
                    <span key={b.name} className={`moab-b-colbar ${several ? swatch(i) : ""}`} style={{ height: `${Math.max(b.share * 100, b.scaled !== null && b.scaled > 0n ? 1.5 : 0)}%` }} {...chartDatum(b.name, b.value)}><span className="moab-b-colvalue">{compact(b, specs[i])}</span></span>
                  ))}</div>
                  <Name label={g.label} shown={shown} className="moab-b-collabel" title={g.label} />
                </div>
              ))}
            </div>
          ) : (
            <ul className="moab-dbar-list">
              {panel.groups.map((g) => (
                <li key={g.label} className={`moab-dbar-row ${shown.cls(g.label)}`}>
                  <Name label={g.label} shown={shown} className="moab-dbar-label" />
                  <span className="moab-b-tracks">{g.bars.map((b, i) => <span key={b.name} className="moab-dbar-track" aria-hidden="true" {...chartDatum(b.name, b.value)}><span className={`moab-dbar-fill ${several ? swatch(i) : ""}`} style={{ width: `${Math.max(b.share * 100, b.scaled !== null && b.scaled > 0n ? 1.5 : 0)}%` }} /></span>)}</span>
                  <span className="moab-dbar-value">{g.bars.map((b, i) => <span key={b.name} className="moab-b-val">{compact(b, specs[i])}</span>)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      ))}
    </Widget>
  );
}

function Leaderboard({ props }) {
  const shown = usePick(props);
  const { dataset, f } = shown;
  const panels = dataset && f.fact ? ranking(dataset, props.category, props.aggregate, props.field) : [];
  return (
    <Widget dataset={dataset} f={f} empty={panels.length === 0} className="moab-b-leaderboard">
      {panels.map((panel) => (
        <div key={panel.currency} className="moab-dbar-panel">
          {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
          <ol className="moab-b-rank">
            {panel.rows.map((r) => (
              <li key={r.label} className={`moab-b-rank-row ${shown.cls(r.label)}`}>
                <span className="moab-b-rank-n" aria-hidden="true">{r.rank}</span>
                <Name label={r.label} shown={shown} className="moab-dbar-label" />
                <span className="moab-dbar-track" aria-hidden="true"><span className="moab-dbar-fill" style={{ width: `${Math.max(r.share * 100, 1.5)}%` }} /></span>
                <span className="moab-dbar-value">{r.value}</span>
              </li>
            ))}
          </ol>
          {panel.omitted ? <div className="moab-muted">{panel.omitted} more {panel.omitted === 1 ? "group" : "groups"} not shown</div> : null}
        </div>
      ))}
    </Widget>
  );
}

// --- composition --------------------------------------------------------------------------------------------------------------------------------

function Donut({ props }) {
  const shown = usePick(props);
  const { dataset, f } = shown;
  const panels = dataset && f.fact ? slices(dataset, props.category, props.aggregate, props.field) : [];
  const field = fieldOf(dataset, props.field);
  const text = (x) => (props.format === "compact" ? figure(field, props.aggregate, x.scaled, "compact") : x.value);
  return (
    <Widget dataset={dataset} f={f} empty={panels.length === 0} className="moab-b-donut">
      {panels.map((panel) => {
        const geo = pieGeometry(panel.slices.map((x) => x.share), { inner: 44 });
        const whole = panel.slices.reduce((sum, x) => sum + x.scaled, 0n);
        return (
          <div key={panel.currency} className="moab-dbar-panel moab-pie-panel">
            {panel.currency ? <div className="moab-muted moab-dbar-currency">{panel.currency}</div> : null}
            <div className="moab-pie-body">
              <svg className="moab-chart-svg moab-pie-svg" viewBox="0 0 160 160" role="img" aria-label={`${panel.slices.map((x) => `${x.label} ${(x.share * 100).toFixed(1)}%`).join(", ")}`}>
                {panel.slices.map((x, i) => (
                  geo[i].full ? <circle key={x.label} className={`moab-slice ${swatch(i)}`} cx="80" cy="80" r="58" style={{ fill: "none", strokeWidth: 28 }} {...chartDatum(x.label, x.value)} />
                    : <path key={x.label} className={`moab-slice ${swatch(i)} ${shown.cls(x.label)}`} d={geo[i].d} onClick={shown.pickable(x.label) ? () => shown.pick(x.label) : undefined} style={shown.pickable(x.label) ? { cursor: "pointer" } : undefined} {...chartDatum(x.label, `${x.value} (${(x.share * 100).toFixed(1)}%)`)} />
                ))}
                <text className="moab-b-donut-total" x="80" y={props.centerLabel ? 78 : 86} textAnchor="middle">{text({ scaled: whole, value: panel.total })}</text>
                {props.centerLabel ? <text className="moab-chart-text" x="80" y="96" textAnchor="middle">{props.centerLabel}</text> : null}
              </svg>
              <ul className="moab-legend moab-pie-legend">
                {panel.slices.map((x, i) => (
                  <li key={x.label} className={`moab-legend-item ${shown.cls(x.label)}`}><span className={`moab-swatch ${swatch(i)}`} aria-hidden="true" /><Name label={x.label} shown={shown} className="moab-legend-name" /><span className="moab-legend-latest">{text(x)}</span><span className="moab-muted">{(x.share * 100).toFixed(1)}%</span></li>
                ))}
              </ul>
            </div>
            {panel.omitted ? <div className="moab-muted">{panel.omitted} {panel.omitted === 1 ? "category" : "categories"} with nothing above zero left out: they are not part of a whole</div> : null}
          </div>
        );
      })}
    </Widget>
  );
}

// Parts (Column, Series, Trend) draw nothing of their own: the component that holds one reads its arguments.
const part = () => null;

export const boardRenderers = { Dashboard, Section, Row, Card, FilterBar, PeriodPicker, DateRangeFilter, SelectFilter, Kpis, Kpi, Trend: part, Table, Column: part, TimeSeries, Series: part, Bars, Leaderboard, Donut };

// The one renderer map the canvas builds its library from: the answer vocabulary and the board library.
export const renderers = { ...base, ...boardRenderers };
