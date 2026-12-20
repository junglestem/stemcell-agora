import assert from "node:assert/strict";
import test from "node:test";
import { BOARD_PAGER_PX, CANONICAL_PAGE_ROWS, pageUnits, rowsForStage, rowsThatFit } from "./stage.js";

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

test("a two-row board that fits without the pager does not reserve one", () => {
  // 300px after chrome holds two 148px rows. Reserving the 32px pager would leave one row,
  // the pager would mount, and the next measure would drop back — a layout loop.
  assert.equal(rowsThatFit(300, 0), 2);
  assert.equal(rowsThatFit(300, 32), 1);
  assert.equal(rowsForStage(300, 0, 2, 32), 2);
  assert.equal(rowsForStage(300, 0, 2, BOARD_PAGER_PX), 2);
  assert.equal(pageUnits([0, 1], rowsForStage(300, 0, 2, 32), 0).pages, 1);
});

test("a board that overflows reserves the pager and keeps that fit", () => {
  const fit = rowsForStage(300, 0, 3, 32);
  assert.equal(fit, 1);
  assert.equal(rowsForStage(300, 0, 3, 32), fit);
  assert.ok(pageUnits([0, 1, 2], fit, 0).pages > 1);
});
