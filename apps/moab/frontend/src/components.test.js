import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";
import { fileURLToPath } from "node:url";
import { runInThisContext } from "node:vm";
import { build } from "esbuild";
import React from "react";
import { bars, grouped, totals } from "./datasets.js";
import { renderToStaticMarkup } from "react-dom/server";

const { outputFiles: [bundle] } = await build({
  entryPoints: [fileURLToPath(new URL("./components.jsx", import.meta.url))],
  bundle: true,
  write: false,
  platform: "node",
  jsx: "automatic",
  external: ["react", "react-dom"],
  plugins: [{
    name: "empty-state-template",
    setup(build) {
      // Django supplies this DOM template in the browser. Render its body directly for this test.
      build.onResolve({ filter: /^\.\/empty-state\.jsx$/ }, () => ({ path: "empty-state", namespace: "test" }));
      build.onLoad({ filter: /.*/, namespace: "test" }, () => ({
        contents: 'export const EmptyState = ({ body }) => <p>{body}</p>; export const noData = null, noRows = null;',
        loader: "jsx",
      }));
    },
  }],
});
const components = { exports: {} };
runInThisContext(`(function(require, module, exports) { ${bundle.text}\n})`)(
  createRequire(import.meta.url), components, components.exports,
);
const { FactsContext, Provenance, renderers } = components.exports;

test("provenance shows the observation age and mode without a badge", () => {
  const html = renderToStaticMarkup(React.createElement(Provenance, {
    f: { fact: { mode: "polled" }, age: 3420, stale: true },
  }));
  assert.match(html, />observed 57m ago · polled</);
  assert.doesNotMatch(html, /stale|moab-badge/);
});

const windowFrom = "2026-12-01T00:00:00Z";
const coveredFrom = "2026-12-01T01:00:00Z";
const coverage = {
  collected: true,
  observed_at: "2026-12-01T02:00:00Z",
  age_seconds: 120,
  cadence_seconds: 60,
  covered_from: windowFrom,
  window_from: windowFrom,
  disposition: "stale",
};
const problem = {
  id: "one", section: "problem", state: "down", aid: "Test aid", airport: "Test airport",
  levels: [], ongoing: true, since: coveredFrom, episodes: 1, downtime_seconds: 120,
};

function renderProblems(context, entries = []) {
  const fact = "prism.estate.problems.rollup";
  const log = { collected: true, mode: "polled", age_seconds: 3420, cadence_seconds: 60, entries, context };
  const value = { logs: { [`${fact}@today|recorded||recent`]: log } };
  return renderToStaticMarkup(React.createElement(FactsContext.Provider, { value },
    React.createElement(renderers.ProblemsRollup, { props: { fact, label: "Problems" } }),
  ));
}

test("problem coverage wording follows the payload facts in precedence order", () => {
  const cases = [
    [{ collected: false, age_seconds: 121, covered_from: null }, "no problem history collected yet", null],
    [{ age_seconds: 121, covered_from: null },
      "nothing is recorded in this window, but the collector last reported 2m ago, so a quiet window cannot be confirmed",
      "the collector last reported 2m ago"],
    [{ covered_from: null },
      "nothing is recorded in this window, but the record does not say where it begins, so a quiet window cannot be confirmed",
      "the record does not say where it begins"],
    [{ covered_from: coveredFrom },
      `nothing is recorded in this window, but the record begins ${new Date(coveredFrom).toLocaleString()}, so earlier problems cannot be ruled out`,
      `the record begins ${new Date(coveredFrom).toLocaleString()}`],
    [{}, "no problems recorded in this window", null],
  ];
  for (const [facts, empty, note] of cases) {
    const context = { coverage: { ...coverage, ...facts } };
    assert.ok(renderProblems(context).includes(`>${empty}<`), empty);
    const html = renderProblems(context, [problem]);
    if (note) assert.ok(html.includes(`>${note}<`), note);
    else assert.doesNotMatch(html, /the collector last reported|the record begins|the record does not say/);
    assert.doesNotMatch(html, /not confirmed recently|>stale</);
  }
  assert.ok(renderProblems({ coverage: { disposition: "observed" } }).includes(">no problem history collected yet<"));
});

test("charts and table totals use prepared values alongside a page of detail", () => {
  const dataset = {
    fields: [{ name: "state", type: "string" }, { name: "amount", type: "integer" }],
    rows: [{ state: "open", amount: 1 }],
    groups: {
      "group|state|count:": [{ state: "open", _values: ["250000000"] }],
      "group|state|sum:amount|max:amount": [{ state: "open", _values: ["7000000", "5000000"] }],
    },
    column_totals: { "sum|amount": [{ currency: "", scaled: "7000000", value: "7" }] },
  };
  assert.equal(bars(dataset, "state", "count")[0].bars[0].value, "250");
  const [panel] = grouped(dataset, "state", [
    { name: "Total", aggregate: "sum", field: "amount" },
    { name: "Largest", aggregate: "max", field: "amount" },
  ]);
  assert.deepEqual(panel.groups[0].bars.map((bar) => bar.value), ["7", "5"]);
  assert.deepEqual(totals(dataset, [{ field: "amount", total: "sum" }]), {
    amount: [{ currency: "", value: "7" }],
  });
});
