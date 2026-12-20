import assert from "node:assert/strict";
import test from "node:test";
import { CANONICAL_PAGE_ROWS, pageUnits, rowsThatFit } from "./stage.js";

test("an unmeasured stage keeps the canonical row budget", () => {
  assert.equal(rowsThatFit(0), CANONICAL_PAGE_ROWS);
});

test("rows that fit one page are not paginated", () => {
  const layout = pageUnits([0, 1], 4, 0);
  assert.equal(layout.pages, 1);
  assert.deepEqual(layout.units, [0, 1]);
});

test("a taller canvas fits more rows, so a two-page board can collapse to one", () => {
  const units = [0, 1, 2, 3, 4, 5];
  const pane = rowsThatFit(500, 40);
  const fullscreen = rowsThatFit(1200, 40);
  assert.ok(fullscreen > pane);
  assert.ok(pageUnits(units, pane, 0).pages > 1);
  assert.equal(pageUnits(units, fullscreen, 0).pages, 1);
});
