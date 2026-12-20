// How a canonical board splits across the canvas it is shown on (#202).
// The composer plans pages of CANONICAL_PAGE_ROWS (composition.PAGE_ROWS). The screen then
// fits as many of those rows as the canvas can hold: a short pane pages sooner, and a larger
// one — fullscreen's 16:9 stage — may show several planned pages at once. The grid itself
// does not change between viewers.

export const CANONICAL_PAGE_ROWS = 3;
export const MIN_ROW_PX = 148;
// The E14 pager: a 32px chevron inside .list-footer (12px padding each side, 1px top border).
// Reserved only after a pager-free budget cannot hold every row. Subtracting it whenever the
// pager happens to be mounted flips a board that sits on the threshold.
export const BOARD_PAGER_PX = 32 + 12 + 12 + 1;

export function rowsThatFit(height, reserved = 0, minRow = MIN_ROW_PX) {
  if (!height || height <= 0) return CANONICAL_PAGE_ROWS;
  const room = height - reserved;
  if (room <= 0) return 1;
  return Math.max(1, Math.floor(room / minRow));
}

// How many rows this canvas shows. Fit every row against the pager-free budget first. Reserve
// the pager only when that budget is short, so mounting the pager cannot shrink the fit and
// unmounting it cannot grow the fit back.
export function rowsForStage(height, reserved, rowCount, pager = BOARD_PAGER_PX) {
  const open = rowsThatFit(height, reserved);
  if (!rowCount || rowCount <= open) return open;
  return rowsThatFit(height, reserved + Math.max(0, pager || 0));
}

export function boardUnits(children) {
  const units = [];
  for (const child of children || []) {
    if (child?.typeName !== "Section") continue;
    for (const row of child.props?.rows || []) units.push({ section: child, row });
  }
  return units;
}

export function pageUnits(units, rowsPerPage, page) {
  const size = Math.max(1, rowsPerPage || 1);
  const count = units?.length || 0;
  const pages = Math.max(1, Math.ceil(count / size));
  const index = Math.min(Math.max(0, page || 0), pages - 1);
  const start = index * size;
  return { pages, index, units: (units || []).slice(start, start + size) };
}

export function groupsFor(units) {
  const groups = [];
  for (const unit of units || []) {
    const last = groups[groups.length - 1];
    if (last && last.section === unit.section) last.rows.push(unit.row);
    else groups.push({ section: unit.section, rows: [unit.row] });
  }
  return groups;
}
