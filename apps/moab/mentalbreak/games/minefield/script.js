// Mine Field: he-is-talha/html-css-javascript-games, 16-Minesweeper-Game (MIT, Copyright (c) 2024 Talha Bin Yousaf; see LICENSE).
// Changed for Mental Break (#352): the field is built by newGame() so a round can restart without a reload; flagged tiles are protected from a reveal and from the flood fill; the
// counter shows mines minus flags; the first reveal is never a mine; right-click and F flag, the arrows and Space play from the keyboard; the result is a message in the page
// (a blocking dialog would freeze the monitor's iframe); the flag and the mine are drawn shapes. The game is silent and stores nothing.
const ROWS = 8;
const COLUMNS = 8;
const MINES = 10;

const FLAG = '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 2v16" stroke="#222" stroke-width="2"/><path d="M5 3l11 4-11 4z" fill="#d9302c"/><path d="M2 18h9" stroke="#222" stroke-width="2"/></svg>';
const MINE = '<svg viewBox="0 0 20 20" aria-hidden="true"><g stroke="#111" stroke-width="2"><path d="M10 1v18M1 10h18M3.7 3.7l12.6 12.6M16.3 3.7L3.7 16.3"/></g><circle cx="10" cy="10" r="5.5" fill="#111"/><circle cx="8.3" cy="8.3" r="1.6" fill="#fff"/></svg>';

let board = []; // board[r][c] is the tile's div
let mines = []; // mines[r][c] is true where a mine lies; empty until the first reveal
let flags = 0;
let tilesClicked = 0; // goal: reveal every tile except the ones holding mines
let flagEnabled = false;
let placed = false;
let gameOver = false;
let cursor = { r: 0, c: 0 };

const boardEl = () => document.getElementById("board");

window.onload = function () {
  document.getElementById("flag-button").addEventListener("click", setFlag);
  document.getElementById("flag-button").addEventListener("mousedown", (e) => e.preventDefault()); // a click on the button never takes the keyboard from the field
  document.addEventListener("keydown", onKey);
  boardEl().addEventListener("contextmenu", (e) => e.preventDefault());
  boardEl().addEventListener("pointerdown", () => boardEl().classList.remove("kbd"));
  newGame();
};

function newGame() {
  board = [];
  mines = [];
  flags = 0;
  tilesClicked = 0;
  placed = false;
  gameOver = false;
  cursor = { r: 0, c: 0 };
  document.getElementById("message").hidden = true;
  const el = boardEl();
  el.textContent = "";
  for (let r = 0; r < ROWS; r++) {
    const row = [];
    mines.push(new Array(COLUMNS).fill(false));
    for (let c = 0; c < COLUMNS; c++) {
      const tile = document.createElement("div");
      tile.setAttribute("role", "gridcell");
      tile.addEventListener("click", () => reveal(r, c));
      tile.addEventListener("contextmenu", () => toggleFlag(r, c));
      el.append(tile);
      row.push(tile);
    }
    board.push(row);
  }
  showCounter();
  moveCursor(0, 0);
}

// the mines are laid on the first reveal, anywhere but under it, so a round never ends on its first move
function setMines(safeR, safeC) {
  let minesLeft = MINES;
  while (minesLeft > 0) {
    const r = Math.floor(Math.random() * ROWS);
    const c = Math.floor(Math.random() * COLUMNS);
    if (!mines[r][c] && !(r === safeR && c === safeC)) {
      mines[r][c] = true;
      minesLeft -= 1;
    }
  }
  placed = true;
}

function showCounter() {
  document.getElementById("mines-count").innerText = MINES - flags;
}

function setFlag() {
  flagEnabled = !flagEnabled;
  const button = document.getElementById("flag-button");
  button.setAttribute("aria-pressed", String(flagEnabled));
  button.innerText = flagEnabled ? "Flag: on" : "Flag: off";
}

function toggleFlag(r, c) {
  const tile = board[r][c];
  if (gameOver || tile.classList.contains("tile-clicked")) {
    return;
  }
  if (tile.dataset.flag) {
    delete tile.dataset.flag;
    tile.innerHTML = "";
    flags -= 1;
  } else {
    tile.dataset.flag = "1";
    tile.innerHTML = FLAG;
    flags += 1;
  }
  showCounter();
}

function reveal(r, c) {
  const tile = board[r][c];
  if (gameOver || tile.classList.contains("tile-clicked")) {
    return;
  }
  if (flagEnabled) {
    toggleFlag(r, c);
    return;
  }
  if (tile.dataset.flag) {
    return; // a flagged tile is left alone: take the flag off first
  }
  if (!placed) {
    setMines(r, c);
  }
  if (mines[r][c]) {
    revealMines(r, c);
    finish("Game over");
    return;
  }
  checkMine(r, c);
}

function revealMines(hitR, hitC) {
  for (let r = 0; r < ROWS; r++) {
    for (let c = 0; c < COLUMNS; c++) {
      if (mines[r][c]) {
        const tile = board[r][c];
        tile.innerHTML = MINE;
        if (r === hitR && c === hitC) {
          tile.classList.add("boom");
        }
      }
    }
  }
}

function checkMine(r, c) {
  if (r < 0 || r >= ROWS || c < 0 || c >= COLUMNS) {
    return;
  }
  const tile = board[r][c];
  if (tile.classList.contains("tile-clicked") || tile.dataset.flag) {
    return;
  }

  tile.classList.add("tile-clicked");
  tilesClicked += 1;

  let minesFound = 0;
  for (let dr = -1; dr <= 1; dr++) {
    for (let dc = -1; dc <= 1; dc++) {
      if (dr || dc) {
        minesFound += checkTile(r + dr, c + dc);
      }
    }
  }

  if (minesFound > 0) {
    tile.innerText = minesFound;
    tile.classList.add("x" + minesFound.toString());
  } else {
    tile.innerText = "";
    for (let dr = -1; dr <= 1; dr++) {
      for (let dc = -1; dc <= 1; dc++) {
        if (dr || dc) {
          checkMine(r + dr, c + dc);
        }
      }
    }
  }

  if (tilesClicked === ROWS * COLUMNS - MINES) {
    document.getElementById("mines-count").innerText = "Cleared";
    finish("Cleared!");
  }
}

function checkTile(r, c) {
  if (r < 0 || r >= ROWS || c < 0 || c >= COLUMNS) {
    return 0;
  }
  return mines[r][c] ? 1 : 0;
}

function finish(text) {
  gameOver = true;
  document.getElementById("message-title").innerText = text;
  document.getElementById("message").hidden = false;
}

function moveCursor(r, c) {
  board[cursor.r][cursor.c].classList.remove("cursor");
  cursor = { r: Math.max(0, Math.min(ROWS - 1, r)), c: Math.max(0, Math.min(COLUMNS - 1, c)) };
  board[cursor.r][cursor.c].classList.add("cursor");
}

function onKey(e) {
  if (e.ctrlKey || e.metaKey || e.altKey) {
    return;
  }
  const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
  const step = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[key];
  if (step) {
    e.preventDefault();
    boardEl().classList.add("kbd");
    moveCursor(cursor.r + step[0], cursor.c + step[1]);
  } else if (key === "n" || ((key === "Enter" || key === " ") && gameOver)) {
    e.preventDefault();
    newGame();
  } else if (key === " " || key === "Enter") {
    e.preventDefault();
    boardEl().classList.add("kbd");
    reveal(cursor.r, cursor.c);
  } else if (key === "f") {
    e.preventDefault();
    boardEl().classList.add("kbd");
    toggleFlag(cursor.r, cursor.c);
  }
}
