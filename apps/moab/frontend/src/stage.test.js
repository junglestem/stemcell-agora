import assert from "node:assert/strict";
import test from "node:test";
import { BOARD_PAGER_PX, CANONICAL_PAGE_ROWS, pageUnits, rowsForBoard, rowsForStage, rowsThatFit } from "./stage.js";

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

function titled(title) {
  return { props: { title } };
}

test("two titled sections at the header threshold stay on one row per page", () => {
  // 365px with a 16px chrome budget and two 30px headers. Reserving both headers
  // leaves 289px, one 148px row. Reserving only the header that is mounted leaves
  // 319px, so both rows fit and both headers come back. The candidate that mounts
  // both does not fit, and asking again with the same heights stays there.
  const alpha = titled("Alpha");
  const beta = titled("Beta");
  const units = [{ section: alpha, row: {} }, { section: beta, row: {} }];
  const heightOf = () => 30;
  const fit = rowsForBoard(365, 16, units, heightOf);
  assert.equal(fit, 1);
  assert.equal(rowsForBoard(365, 16, units, heightOf), fit);
  assert.equal(pageUnits(units, fit, 0).pages, 2);
  assert.equal(pageUnits(units, fit, 0).units.length, 1);
});

test("two titled sections that clear their own headers stay on one page", () => {
  const alpha = titled("Alpha");
  const beta = titled("Beta");
  const units = [{ section: alpha, row: {} }, { section: beta, row: {} }];
  const fit = rowsForBoard(16 + 60 + 148 * 2, 16, units, () => 30);
  assert.ok(fit >= 2);
  assert.equal(pageUnits(units, fit, 0).pages, 1);
});

test("a later page's taller header keeps the tighter candidate", () => {
  // At 430px, the first page of two rows (headers 30 + 30, plus the pager) fits,
  // and the last page (one 80px header, plus the pager) does not. Sizing from the
  // headers on screen would accept two rows and then shrink when that page mounts.
  const light = titled("Light");
  const other = titled("Other");
  const heavy = titled("Heavy");
  const units = [
    { section: light, row: {} },
    { section: other, row: {} },
    { section: heavy, row: {} },
  ];
  const heightOf = (section) => (section === heavy ? 80 : 30);
  const fit = rowsForBoard(430, 16, units, heightOf);
  assert.equal(fit, 1);
  assert.equal(pageUnits(units, fit, 0).pages, 3);
});
