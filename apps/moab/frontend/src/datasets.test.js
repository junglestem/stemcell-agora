import assert from "node:assert/strict";
import { test } from "node:test";
import { aggregate, bars, grouped } from "./datasets.js";

test("the invoice aging charts count only the current invoice among 53 records", () => {
  const dataset = {
    fields: [
      { name: "aging_bucket", type: "string", omit_null_group: true },
      { name: "balance", type: "decimal" },
      { name: "customer", type: "string" },
    ],
    rows: [
      ...Array.from({ length: 52 }, () => ({ aging_bucket: null, balance: 0, customer: null })),
      { aging_bucket: "Current", balance: 125, customer: "Acme" },
    ],
  };
  const specs = [{ name: "Invoices", aggregate: "count" }];
  const [panel] = grouped(dataset, "aging_bucket", specs);
  assert.deepEqual(panel.groups.map((group) => [group.label, group.bars[0].value]), [["Current", "1"]]);
  const [chart] = bars(dataset, "aging_bucket", "count");
  assert.deepEqual(chart.bars.map((bar) => [bar.label, bar.value]), [["Current", "1"]]);

  assert.equal(aggregate(dataset, "count")[0].value, "53");
  assert.equal(dataset.rows.filter((row) => row.balance > 0).length, 1);
  assert.deepEqual(grouped(dataset, "customer", specs)[0].groups.map((group) => group.label), ["none", "Acme"]);
});
