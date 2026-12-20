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

// Pixel height of one section's title block. Untitled sections contribute nothing.
function headerPixels(slice, headerHeight) {
  let total = 0;
  for (const group of groupsFor(slice)) {
    if (!group.section?.props?.title) continue;
    total += Math.max(0, Number(headerHeight(group.section)) || 0);
  }
  return total;
}

// How many rows this canvas shows once each candidate page reserves the section
// headers that page would mount. Measuring only the headers on screen makes two
// titled sections flip: both headers leave room for one row, one header leaves
// room for both, and the page count never settles. A size is kept only when
// every page of that size still holds that many rows, including the pager when
// a later page exists. Header heights come from the caller, so a section that
// is not mounted still counts.
export function rowsForBoard(height, reserved, units, headerHeight, pager = BOARD_PAGER_PX) {
  const list = units || [];
  const count = list.length;
  const heightOf = typeof headerHeight === "function" ? headerHeight : () => headerHeight;
  if (!count) return rowsThatFit(height, reserved);
  for (let size = count; size >= 1; size -= 1) {
    const pages = Math.ceil(count / size);
    let worst = 0;
    for (let index = 0; index < pages; index += 1) {
      worst = Math.max(worst, headerPixels(list.slice(index * size, index * size + size), heightOf));
    }
    const pagerCost = pages > 1 ? Math.max(0, pager || 0) : 0;
    const room = rowsThatFit(height, reserved + worst + pagerCost);
    if (room >= size) return size === count ? room : size;
  }
  return 1;
}

// Titled sections in first-seen order. The fit probe and the page budget share this order.
export function titledSections(units) {
  const list = [];
  const seen = new Set();
  for (const unit of units || []) {
    const section = unit.section;
    if (!section || seen.has(section) || !section.props?.title) continue;
    seen.add(section);
    list.push(section);
  }
  return list;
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
