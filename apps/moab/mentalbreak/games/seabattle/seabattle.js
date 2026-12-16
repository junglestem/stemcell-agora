// Sea Battle (#352): he-is-talha/html-css-javascript-games, 48-Battleship-Game (MIT, Copyright (c) 2024 Talha Bin Yousaf). Changes for the Mental Break monitor: the page is retitled, the
// boards are plain divs (a focused button would answer Enter a second time), a keyboard cursor and keys are added (the monitor gives the game the keyboard), a pending enemy shot is
// cancelled when the game restarts, and the Escape branch is gone (the bridge turns the monitor off on Escape before the game sees it).
(function () {
  "use strict";

  const SIZE = 10;
  const FLEET = [
    { id: "carrier", name: "Carrier", length: 5 },
    { id: "battleship", name: "Battleship", length: 4 },
    { id: "cruiser", name: "Cruiser", length: 3 },
    { id: "submarine", name: "Submarine", length: 3 },
    { id: "destroyer", name: "Destroyer", length: 2 },
  ];

  const LEVEL_LABELS = { easy: "Easy", medium: "Medium", hard: "Hard" };

  const levelScreen = document.getElementById("levelScreen");
  const gameScreen = document.getElementById("gameScreen");
  const levelBadge = document.getElementById("levelBadge");
  const hud = document.getElementById("hud");
  const placementBar = document.getElementById("placementBar");
  const shipTray = document.getElementById("shipTray");
  const rotateBtn = document.getElementById("rotateBtn");
  const readyBtn = document.getElementById("readyBtn");
  const playerBoardEl = document.getElementById("playerBoard");
  const enemyBoardEl = document.getElementById("enemyBoard");
  const resultOverlay = document.getElementById("resultOverlay");
  const resultTitle = document.getElementById("resultTitle");
  const resultMsg = document.getElementById("resultMsg");
  const helpOverlay = document.getElementById("helpOverlay");
  const newGameBtn = document.getElementById("newGameBtn");
  const changeLevelBtn = document.getElementById("changeLevelBtn");
  const playAgainBtn = document.getElementById("playAgainBtn");
  const changeLevelFromResultBtn = document.getElementById("changeLevelFromResultBtn");
  const helpBtnLevel = document.getElementById("helpBtnLevel");
  const helpBtnGame = document.getElementById("helpBtnGame");
  const helpClose = document.getElementById("helpClose");

  let level = "easy";
  let phase = "level"; // level | placement | combat | result
  let horizontal = true;
  let selectedShipId = null;
  let playerTurn = true;
  let aiThinking = false;
  let hoverCell = null; // the mouse's cell while placing
  let cursor = { r: 0, c: 0 }; // the keyboard's cell
  let cursorOn = false; // drawn only once a key has moved it; the mouse takes it back
  let aiTimer = null;

  let playerGrid = createEmptyGrid();
  let enemyGrid = createEmptyGrid();
  let playerShips = [];
  let enemyShips = [];
  let playerShots = createShotMap();
  let enemyShots = createShotMap();

  let aiHuntQueue = [];
  let aiHitCells = [];
  let aiParity = 0;

  function createEmptyGrid() {
    return Array.from({ length: SIZE }, () => Array(SIZE).fill(null));
  }

  function createShotMap() {
    return Array.from({ length: SIZE }, () => Array(SIZE).fill(null));
  }

  function key(r, c) {
    return r + "," + c;
  }

  function inBounds(r, c) {
    return r >= 0 && r < SIZE && c >= 0 && c < SIZE;
  }

  function shuffle(arr) {
    const a = arr.slice();
    for (let i = a.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      const t = a[i];
      a[i] = a[j];
      a[j] = t;
    }
    return a;
  }

  function shipCells(r, c, length, isHorizontal) {
    const cells = [];
    for (let i = 0; i < length; i++) {
      const rr = isHorizontal ? r : r + i;
      const cc = isHorizontal ? c + i : c;
      cells.push({ r: rr, c: cc });
    }
    return cells;
  }

  function canPlace(grid, r, c, length, isHorizontal) {
    const cells = shipCells(r, c, length, isHorizontal);
    for (const cell of cells) {
      if (!inBounds(cell.r, cell.c)) return false;
      if (grid[cell.r][cell.c] !== null) return false;
    }
    return true;
  }

  function placeShipOnGrid(grid, ships, def, r, c, isHorizontal) {
    if (!canPlace(grid, r, c, def.length, isHorizontal)) return false;
    const cells = shipCells(r, c, def.length, isHorizontal);
    const ship = {
      id: def.id,
      name: def.name,
      length: def.length,
      cells: cells.map(function (cell) {
        return { r: cell.r, c: cell.c };
      }),
      hits: 0,
      sunk: false,
    };
    cells.forEach(function (cell) {
      grid[cell.r][cell.c] = def.id;
    });
    ships.push(ship);
    return true;
  }

  function removeShip(grid, ships, shipId) {
    const idx = ships.findIndex(function (s) {
      return s.id === shipId;
    });
    if (idx === -1) return;
    const ship = ships[idx];
    ship.cells.forEach(function (cell) {
      grid[cell.r][cell.c] = null;
    });
    ships.splice(idx, 1);
  }

  function autoPlaceFleet(grid, ships) {
    for (let i = 0; i < SIZE; i++) {
      for (let j = 0; j < SIZE; j++) grid[i][j] = null;
    }
    ships.length = 0;
    for (const def of FLEET) {
      let placed = false;
      for (let attempt = 0; attempt < 400 && !placed; attempt++) {
        const isH = Math.random() < 0.5;
        const r = Math.floor(Math.random() * SIZE);
        const c = Math.floor(Math.random() * SIZE);
        placed = placeShipOnGrid(grid, ships, def, r, c, isH);
      }
      if (!placed) return false;
    }
    return true;
  }

  function findShip(ships, shipId) {
    return ships.find(function (s) {
      return s.id === shipId;
    });
  }

  function allPlaced() {
    return playerShips.length === FLEET.length;
  }

  function fleetSunk(ships) {
    return ships.length > 0 && ships.every(function (s) {
      return s.sunk;
    });
  }

  function applyShot(grid, ships, shots, r, c) {
    if (shots[r][c] !== null) return null;
    const shipId = grid[r][c];
    if (!shipId) {
      shots[r][c] = "miss";
      return { result: "miss", ship: null };
    }
    shots[r][c] = "hit";
    const ship = findShip(ships, shipId);
    ship.hits += 1;
    if (ship.hits >= ship.length) {
      ship.sunk = true;
      ship.cells.forEach(function (cell) {
        shots[cell.r][cell.c] = "sunk";
      });
      return { result: "sunk", ship: ship };
    }
    return { result: "hit", ship: ship };
  }

  function resetAiMemory() {
    aiHuntQueue = [];
    aiHitCells = [];
    aiParity = Math.random() < 0.5 ? 0 : 1;
  }

  function neighbors(r, c) {
    return [
      { r: r - 1, c: c },
      { r: r + 1, c: c },
      { r: r, c: c - 1 },
      { r: r, c: c + 1 },
    ].filter(function (n) {
      return inBounds(n.r, n.c);
    });
  }

  function unshotCells() {
    const cells = [];
    for (let r = 0; r < SIZE; r++) {
      for (let c = 0; c < SIZE; c++) {
        if (enemyShots[r][c] === null) cells.push({ r: r, c: c });
      }
    }
    return cells;
  }

  function enqueueHuntAround(r, c) {
    const around = shuffle(neighbors(r, c));
    around.forEach(function (n) {
      if (enemyShots[n.r][n.c] !== null) return;
      const exists = aiHuntQueue.some(function (q) {
        return q.r === n.r && q.c === n.c;
      });
      if (!exists) aiHuntQueue.push(n);
    });
  }

  function pruneHuntQueue() {
    aiHuntQueue = aiHuntQueue.filter(function (n) {
      return enemyShots[n.r][n.c] === null;
    });
  }

  function alignedContinuation() {
    if (aiHitCells.length < 2) return null;
    const rows = aiHitCells.map(function (h) {
      return h.r;
    });
    const cols = aiHitCells.map(function (h) {
      return h.c;
    });
    const sameRow = rows.every(function (r) {
      return r === rows[0];
    });
    const sameCol = cols.every(function (c) {
      return c === cols[0];
    });
    if (!sameRow && !sameCol) return null;

    const candidates = [];
    if (sameRow) {
      const row = rows[0];
      const sorted = cols.slice().sort(function (a, b) {
        return a - b;
      });
      const left = sorted[0] - 1;
      const right = sorted[sorted.length - 1] + 1;
      if (inBounds(row, left) && enemyShots[row][left] === null) {
        candidates.push({ r: row, c: left });
      }
      if (inBounds(row, right) && enemyShots[row][right] === null) {
        candidates.push({ r: row, c: right });
      }
    } else {
      const col = cols[0];
      const sorted = rows.slice().sort(function (a, b) {
        return a - b;
      });
      const up = sorted[0] - 1;
      const down = sorted[sorted.length - 1] + 1;
      if (inBounds(up, col) && enemyShots[up][col] === null) {
        candidates.push({ r: up, c: col });
      }
      if (inBounds(down, col) && enemyShots[down][col] === null) {
        candidates.push({ r: down, c: col });
      }
    }
    if (!candidates.length) return null;
    return candidates[Math.floor(Math.random() * candidates.length)];
  }

  function pickParityCell() {
    const open = unshotCells();
    const parity = open.filter(function (cell) {
      return (cell.r + cell.c) % 2 === aiParity;
    });
    const pool = parity.length ? parity : open;
    if (!pool.length) return null;
    return pool[Math.floor(Math.random() * pool.length)];
  }

  function pickRandomUnshot() {
    const open = unshotCells();
    if (!open.length) return null;
    return open[Math.floor(Math.random() * open.length)];
  }

  function chooseAiShot() {
    if (level === "easy") {
      return pickRandomUnshot();
    }

    pruneHuntQueue();

    if (level === "hard") {
      const cont = alignedContinuation();
      if (cont) return cont;
    }

    while (aiHuntQueue.length) {
      const next = aiHuntQueue.shift();
      if (enemyShots[next.r][next.c] === null) return next;
    }

    if (level === "hard") {
      return pickParityCell();
    }
    return pickRandomUnshot();
  }

  function onAiShotResult(r, c, outcome) {
    if (level === "easy") return;

    if (outcome.result === "hit") {
      aiHitCells.push({ r: r, c: c });
      enqueueHuntAround(r, c);
    } else if (outcome.result === "sunk") {
      aiHitCells = [];
      aiHuntQueue = [];
    } else if (outcome.result === "miss") {
      pruneHuntQueue();
    }
  }

  function buildBoards() {
    playerBoardEl.innerHTML = "";
    enemyBoardEl.innerHTML = "";
    for (let r = 0; r < SIZE; r++) {
      for (let c = 0; c < SIZE; c++) {
        const pCell = document.createElement("div");
        pCell.className = "cell";
        pCell.dataset.r = String(r);
        pCell.dataset.c = String(c);
        playerBoardEl.appendChild(pCell);

        const eCell = document.createElement("div");
        eCell.className = "cell fog";
        eCell.dataset.r = String(r);
        eCell.dataset.c = String(c);
        enemyBoardEl.appendChild(eCell);
      }
    }
  }

  function renderShipTray() {
    shipTray.innerHTML = "";
    FLEET.forEach(function (def) {
      const placed = !!findShip(playerShips, def.id);
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "ship-chip" + (placed ? " placed" : "") + (selectedShipId === def.id ? " selected" : "");
      btn.disabled = placed;
      btn.dataset.shipId = def.id;

      const name = document.createElement("span");
      name.className = "ship-chip-name";
      name.textContent = def.name + " (" + def.length + ")";
      btn.appendChild(name);

      const cells = document.createElement("span");
      cells.className = "ship-chip-cells";
      for (let i = 0; i < def.length; i++) {
        const dot = document.createElement("span");
        dot.className = "ship-chip-cell";
        cells.appendChild(dot);
      }
      btn.appendChild(cells);

      if (!placed) {
        btn.addEventListener("click", function () {
          selectedShipId = def.id;
          renderShipTray();
          renderBoards();
          setHud("Place " + def.name + " · Rotate or R to turn");
        });
      }
      shipTray.appendChild(btn);
    });
    readyBtn.disabled = !allPlaced();
  }

  function getPreviewCells() {
    const at = cursorOn ? cursor : hoverCell;
    if (phase !== "placement" || !selectedShipId || !at) return null;
    const def = FLEET.find(function (s) {
      return s.id === selectedShipId;
    });
    if (!def) return null;
    const cells = shipCells(at.r, at.c, def.length, horizontal);
    const valid = canPlace(playerGrid, at.r, at.c, def.length, horizontal);
    return { cells: cells, valid: valid };
  }

  function renderBoards() {
    const preview = getPreviewCells();
    const previewSet = new Set();
    if (preview) {
      preview.cells.forEach(function (cell) {
        if (inBounds(cell.r, cell.c)) previewSet.add(key(cell.r, cell.c));
      });
    }

    playerBoardEl.querySelectorAll(".cell").forEach(function (el) {
      const r = Number(el.dataset.r);
      const c = Number(el.dataset.c);
      el.className = "cell";
      const shot = enemyShots[r][c];
      const occupied = playerGrid[r][c];

      if (shot === "sunk") el.classList.add("sunk");
      else if (shot === "hit") el.classList.add("hit");
      else if (shot === "miss") el.classList.add("miss");
      else if (occupied) el.classList.add("ship");

      if (preview && previewSet.has(key(r, c))) {
        el.classList.add(preview.valid ? "preview-valid" : "preview-invalid");
      }
      if (cursorOn && phase === "placement" && cursor.r === r && cursor.c === c) el.classList.add("cursor");
    });

    enemyBoardEl.querySelectorAll(".cell").forEach(function (el) {
      const r = Number(el.dataset.r);
      const c = Number(el.dataset.c);
      el.className = "cell";
      const shot = playerShots[r][c];
      if (shot === "sunk") {
        el.classList.add("sunk");
      } else if (shot === "hit") {
        el.classList.add("hit");
      } else if (shot === "miss") {
        el.classList.add("miss");
      } else {
        el.classList.add("fog");
      }
      if (cursorOn && phase === "combat" && cursor.r === r && cursor.c === c) el.classList.add("cursor");
    });

    playerBoardEl.classList.toggle("placing", phase === "placement");
    enemyBoardEl.classList.toggle(
      "combat-target",
      phase === "combat" && playerTurn && !aiThinking
    );
  }

  function setHud(text) {
    hud.textContent = text;
  }

  function showHelp(show) {
    helpOverlay.classList.toggle("hidden", !show);
    helpOverlay.setAttribute("aria-hidden", show ? "false" : "true");
  }

  function showResult(won) {
    phase = "result";
    resultOverlay.classList.remove("hidden");
    if (won) {
      resultTitle.textContent = "Victory!";
      resultMsg.textContent = "You sank the enemy fleet. The seas are yours.";
    } else {
      resultTitle.textContent = "Defeat";
      resultMsg.textContent = "Your fleet has been destroyed. Better luck next time.";
    }
    playerTurn = false;
    aiThinking = false;
    renderBoards();
  }

  function cancelAiTurn() {
    clearTimeout(aiTimer);
    aiTimer = null;
    aiThinking = false;
  }

  function startPlacement() {
    cancelAiTurn();
    phase = "placement";
    horizontal = true;
    selectedShipId = FLEET[0].id;
    playerTurn = true;
    aiThinking = false;
    hoverCell = null;
    cursorOn = false;
    cursor = { r: 4, c: 4 };
    playerGrid = createEmptyGrid();
    enemyGrid = createEmptyGrid();
    playerShips = [];
    enemyShips = [];
    playerShots = createShotMap();
    enemyShots = createShotMap();
    resetAiMemory();
    resultOverlay.classList.add("hidden");
    placementBar.classList.remove("hidden-bar");
    levelBadge.textContent = LEVEL_LABELS[level];
    setHud("Select a ship and place it on your board");
    renderShipTray();
    renderBoards();
  }

  function startCombat() {
    let ok = false;
    for (let i = 0; i < 50 && !ok; i++) {
      ok = autoPlaceFleet(enemyGrid, enemyShips);
    }
    if (!ok) {
      setHud("Could not place enemy fleet — try Ready again");
      return;
    }
    phase = "combat";
    playerTurn = true;
    aiThinking = false;
    selectedShipId = null;
    hoverCell = null;
    cursorOn = false;
    placementBar.classList.add("hidden-bar");
    setHud("Your turn — fire on enemy waters");
    renderBoards();
  }

  function endIfOver() {
    if (fleetSunk(enemyShips)) {
      showResult(true);
      return true;
    }
    if (fleetSunk(playerShips)) {
      showResult(false);
      return true;
    }
    return false;
  }

  function handlePlayerFire(r, c) {
    if (phase !== "combat" || !playerTurn || aiThinking) return;
    if (playerShots[r][c] !== null) return;

    const outcome = applyShot(enemyGrid, enemyShips, playerShots, r, c);
    if (!outcome) return;

    if (outcome.result === "miss") {
      setHud("Miss");
    } else if (outcome.result === "hit") {
      setHud("Hit!");
    } else {
      setHud("You sank the enemy " + outcome.ship.name + "!");
    }
    renderBoards();

    if (endIfOver()) return;

    playerTurn = false;
    scheduleAiTurn();
  }

  function scheduleAiTurn() {
    aiThinking = true;
    setHud("Enemy targeting…");
    renderBoards();
    const delay = 400 + Math.floor(Math.random() * 201);
    aiTimer = setTimeout(function () {
      aiTimer = null;
      if (phase !== "combat") return;
      const target = chooseAiShot();
      if (!target) {
        aiThinking = false;
        playerTurn = true;
        setHud("Your turn — fire on enemy waters");
        renderBoards();
        return;
      }
      const outcome = applyShot(playerGrid, playerShips, enemyShots, target.r, target.c);
      onAiShotResult(target.r, target.c, outcome);
      if (outcome.result === "miss") {
        setHud("Enemy missed");
      } else if (outcome.result === "hit") {
        setHud("Enemy hit your " + outcome.ship.name + "!");
      } else {
        setHud("Enemy sank your " + outcome.ship.name + "!");
      }
      renderBoards();
      aiThinking = false;
      if (endIfOver()) return;
      playerTurn = true;
      setHud("Your turn — fire on enemy waters");
      renderBoards();
    }, delay);
  }

  function tryPlaceAt(r, c) {
    if (phase !== "placement" || !selectedShipId) return;
    const def = FLEET.find(function (s) {
      return s.id === selectedShipId;
    });
    if (!def) return;
    if (findShip(playerShips, def.id)) return;

    if (!canPlace(playerGrid, r, c, def.length, horizontal)) {
      setHud("Invalid placement — try another cell or rotate");
      return;
    }

    placeShipOnGrid(playerGrid, playerShips, def, r, c, horizontal);
    const next = FLEET.find(function (s) {
      return !findShip(playerShips, s.id);
    });
    selectedShipId = next ? next.id : null;
    hoverCell = null;
    renderShipTray();
    renderBoards();
    if (allPlaced()) {
      setHud("Fleet ready — press Ready to battle");
    } else if (selectedShipId) {
      const n = FLEET.find(function (s) {
        return s.id === selectedShipId;
      });
      setHud("Place " + n.name);
    }
  }

  function openLevelScreen() {
    cancelAiTurn();
    phase = "level";
    gameScreen.classList.add("hidden");
    levelScreen.classList.remove("hidden");
    resultOverlay.classList.add("hidden");
    showHelp(false);
  }

  function beginLevel(selected) {
    level = selected;
    levelScreen.classList.add("hidden");
    gameScreen.classList.remove("hidden");
    startPlacement();
  }

  function onPlayerBoardClick(e) {
    const cell = e.target.closest(".cell");
    if (!cell || !playerBoardEl.contains(cell)) return;
    const r = Number(cell.dataset.r);
    const c = Number(cell.dataset.c);
    tryPlaceAt(r, c);
  }

  function onPlayerBoardMove(e) {
    if (phase !== "placement" || !selectedShipId) return;
    const cell = e.target.closest(".cell");
    if (!cell || !playerBoardEl.contains(cell)) return;
    const r = Number(cell.dataset.r);
    const c = Number(cell.dataset.c);
    if (cursorOn || !hoverCell || hoverCell.r !== r || hoverCell.c !== c) {
      cursorOn = false; // the mouse has the board back
      hoverCell = { r: r, c: c };
      renderBoards();
    }
  }

  function onPlayerBoardLeave() {
    if (phase !== "placement") return;
    if (hoverCell) {
      hoverCell = null;
      renderBoards();
    }
  }

  function onEnemyBoardClick(e) {
    const cell = e.target.closest(".cell");
    if (!cell || !enemyBoardEl.contains(cell)) return;
    const r = Number(cell.dataset.r);
    const c = Number(cell.dataset.c);
    handlePlayerFire(r, c);
  }

  document.querySelectorAll(".level-btn").forEach(function (btn) {
    btn.addEventListener("click", function () {
      beginLevel(btn.dataset.level);
    });
  });

  rotateBtn.addEventListener("click", function () {
    if (phase !== "placement") return;
    rotate();
  });

  readyBtn.addEventListener("click", function () {
    if (!allPlaced()) return;
    startCombat();
  });

  newGameBtn.addEventListener("click", function () {
    startPlacement();
  });

  changeLevelBtn.addEventListener("click", openLevelScreen);
  playAgainBtn.addEventListener("click", function () {
    startPlacement();
  });
  changeLevelFromResultBtn.addEventListener("click", openLevelScreen);

  helpBtnLevel.addEventListener("click", function () {
    showHelp(true);
  });
  helpBtnGame.addEventListener("click", function () {
    showHelp(true);
  });
  helpClose.addEventListener("click", function () {
    showHelp(false);
  });
  helpOverlay.addEventListener("click", function (e) {
    if (e.target === helpOverlay) showHelp(false);
  });

  playerBoardEl.addEventListener("click", onPlayerBoardClick);
  playerBoardEl.addEventListener("mousemove", onPlayerBoardMove);
  playerBoardEl.addEventListener("mouseleave", onPlayerBoardLeave);
  enemyBoardEl.addEventListener("click", onEnemyBoardClick);

  // The keyboard (the monitor gives this page the keys): 1/2/3 pick a level; arrows move a cursor on your board while placing and on the enemy's while fighting; R turns the ship, Enter or
  // Space places it (or, with the fleet down, starts the battle) and fires; Backspace picks a ship back up; Enter replays from the result; H or ? is the help.
  function isHelpOpen() {
    return !helpOverlay.classList.contains("hidden");
  }

  function pickUpShip(r, c) {
    const shipId = playerGrid[r][c];
    if (!shipId) return;
    removeShip(playerGrid, playerShips, shipId);
    selectedShipId = shipId;
    renderShipTray();
    renderBoards();
    const def = FLEET.find(function (s) {
      return s.id === shipId;
    });
    setHud("Reposition " + def.name);
  }

  function rotate() {
    horizontal = !horizontal;
    renderBoards();
    setHud(horizontal ? "Orientation: horizontal" : "Orientation: vertical");
  }

  document.addEventListener("keydown", function (e) {
    if (e.ctrlKey || e.altKey || e.metaKey) return;
    const k = e.key;
    if (k === "h" || k === "H" || k === "?") {
      e.preventDefault();
      showHelp(!isHelpOpen());
      return;
    }
    if (isHelpOpen()) return;
    const onButton = e.target && e.target.tagName === "BUTTON"; // Enter and Space already click a focused button
    const press = (k === "Enter" || k === " ") && !onButton;

    if (phase === "level") {
      const chosen = { "1": "easy", "2": "medium", "3": "hard" }[k];
      if (chosen) beginLevel(chosen);
      return;
    }
    if (phase === "result") {
      if (press) {
        e.preventDefault();
        startPlacement();
      }
      return;
    }

    const step = { ArrowUp: [-1, 0], ArrowDown: [1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] }[k];
    if (step) {
      e.preventDefault();
      cursorOn = true;
      cursor = {
        r: Math.min(SIZE - 1, Math.max(0, cursor.r + step[0])),
        c: Math.min(SIZE - 1, Math.max(0, cursor.c + step[1])),
      };
      renderBoards();
      return;
    }
    if (phase === "placement") {
      if (k === "r" || k === "R") {
        e.preventDefault();
        rotate();
      } else if (press) {
        e.preventDefault();
        if (selectedShipId) tryPlaceAt(cursor.r, cursor.c);
        else if (allPlaced()) startCombat();
      } else if (k === "Backspace" || k === "Delete") {
        e.preventDefault();
        pickUpShip(cursor.r, cursor.c);
      }
    } else if (phase === "combat" && press) {
      e.preventDefault();
      cursorOn = true;
      handlePlayerFire(cursor.r, cursor.c);
    }
  });

  // a click with the mouse hands the keys back to the board: a button left focused would take the next Enter
  document.addEventListener("click", function (e) {
    const button = e.target.closest && e.target.closest("button");
    if (button && e.detail > 0) button.blur();
  });

  // A placed ship's chip is disabled, so a double-click on the ship on the board picks it back up.
  playerBoardEl.addEventListener("dblclick", function (e) {
    if (phase !== "placement") return;
    const cell = e.target.closest(".cell");
    if (!cell) return;
    pickUpShip(Number(cell.dataset.r), Number(cell.dataset.c));
  });

  // the mouse over the enemy's board takes the cursor back
  enemyBoardEl.addEventListener("mousemove", function () {
    if (cursorOn && phase === "combat") {
      cursorOn = false;
      renderBoards();
    }
  });

  buildBoards();
  openLevelScreen();
})();
