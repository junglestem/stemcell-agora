// Solitaire: from he-is-talha/html-css-javascript-games, 05-Solitaire-Game (MIT, Copyright (c) 2024 Talha Bin Yousaf). Changed for the Mental Break monitor (#352):
//  - the page is the monitor's 4:3 screen: everything is laid out on a stage of 100 x 75 units (layout() below sets --u from the window) and the tableau's overlap is worked out from the
//    height it has, so a long column squeezes instead of scrolling;
//  - bugs fixed: a card taken from a tableau column to a foundation left the card under it face down for good; only the waste's top card can be moved (the fanned cards under it used to be
//    clickable and moved the wrong card); undo turns a card the move had revealed face down again; Medium's "5 undos" were spent by every move, not by undoing; the waste's top card is
//    never hidden after the fan is played down in draw-3; a click on a foundation's top card is a move to that foundation; an empty stock and waste no longer record a recycle;
//    the drag handlers were registered again every time a level was chosen; hints name a move that exists and are not offered for pointless ones; the dead moveCards() is gone;
//  - suits carry a text-presentation selector so they never draw as emoji; the selected stack and a hint's target are lit;
//  - keys: 1 2 3 pick a level, Space or D draws, U undoes, H hints, N deals again, L is the level screen (Escape, as in every cartridge, turns the monitor off);
//  - no score (a game of patience has none to keep), nothing kept in the browser, and no network: the Google font, remote favicon and the demo-gif link are not shipped.
(function () {
  "use strict";

  const SUITS = ["\u2660\uFE0E", "\u2665\uFE0E", "\u2666\uFE0E", "\u2663\uFE0E"];  // spades, hearts, diamonds, clubs; U+FE0E forces the text glyph, not the emoji
  const RANKS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13]; // A=1, J=11, Q=12, K=13
  const RANK_DISPLAY = { 1: "A", 11: "J", 12: "Q", 13: "K" };

  const DIFFICULTY = {
    easy: { drawCount: 1, undos: -1, hints: true },
    medium: { drawCount: 1, undos: 5, hints: true },
    hard: { drawCount: 3, undos: 0, hints: false },
  };
  const UNLIMITED = 999;

  // The stage, in units of --u (1% of the screen's width): the same numbers as style.css.
  const STAGE_W = 100, STAGE_H = 75, CARD_H = 16.2, CARD_W = 11.6, TABLEAU_H = 47.5;
  const FACE_UP_STEP = 0.26, FACE_DOWN_STEP = 0.1, WASTE_FAN = 0.26;  // overlaps, as a part of a card's height (or width, for the fan)
  let unit = 8;

  const state = {
    level: "easy",
    tableau: [[], [], [], [], [], [], []],
    foundations: [[], [], [], []],
    stock: [],
    waste: [],
    drawCount: 1,
    undosLeft: UNLIMITED,
    undoStack: [],
    selectedCard: null,
    selectedFrom: null,
    wasteRevealIndex: 0,
    hint: null,
    won: false,
  };

  const $ = (sel, el = document) => el.querySelector(sel);
  const $$ = (sel, el = document) => el.querySelectorAll(sel);
  const clone = (o) => JSON.parse(JSON.stringify(o));

  function isRed(suitIndex) {
    return suitIndex === 1 || suitIndex === 2;
  }

  function layout() {
    unit = Math.max(1, Math.min(window.innerWidth / STAGE_W, window.innerHeight / STAGE_H));
    document.documentElement.style.setProperty("--u", unit + "px");
  }

  function createDeck() {
    const deck = [];
    for (let s = 0; s < 4; s++) {
      for (let r of RANKS) {
        deck.push({ suit: s, rank: r, faceUp: false });
      }
    }
    return shuffle(deck);
  }

  function shuffle(arr) {
    const a = arr.slice();
    for (let i = a.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [a[i], a[j]] = [a[j], a[i]];
    }
    return a;
  }

  function deal() {
    const deck = createDeck();
    state.tableau = [[], [], [], [], [], [], []];
    state.foundations = [[], [], [], []];
    state.stock = [];
    state.waste = [];
    state.undoStack = [];
    state.wasteRevealIndex = 0;
    state.won = false;
    clearSelection();
    state.hint = null;

    const cfg = DIFFICULTY[state.level];
    state.drawCount = cfg.drawCount;
    state.undosLeft = cfg.undos === -1 ? UNLIMITED : cfg.undos;

    let idx = 0;
    for (let col = 0; col < 7; col++) {
      for (let i = 0; i <= col; i++) {
        const card = deck[idx++];
        card.faceUp = i === col;
        state.tableau[col].push(card);
      }
    }
    while (idx < 52) state.stock.push(deck[idx++]);
  }

  function clearSelection() {
    state.selectedCard = null;
    state.selectedFrom = null;
  }

  function wasteTop() {
    return state.waste.length > 0 ? state.waste[state.waste.length - 1] : null;
  }

  // the waste shows the last cards drawn, fanned; the top one is always shown, however far the fan has been played down
  function visibleWaste() {
    return state.waste.slice(Math.min(state.wasteRevealIndex, Math.max(0, state.waste.length - 1)));
  }

  function selectedStack() {
    return state.selectedCard ? getCardsToMove(state.selectedFrom, state.selectedCard) : [];
  }

  // ----- drawing -----

  function cardEl(card, opts = {}) {
    const inner = document.createElement("div");
    inner.className = "card " + (card.faceUp ? "face-up" : "face-down") + " " + (isRed(card.suit) ? "red" : "black");
    if (card.faceUp) {
      inner.dataset.glyph = SUITS[card.suit];
      const rank = RANK_DISPLAY[card.rank] || String(card.rank);
      const corner = document.createElement("span");
      corner.className = "card-corner card-corner-tl";
      corner.innerHTML = `<span class="card-rank">${rank}</span><span class="card-suit">${SUITS[card.suit]}</span>`;
      inner.appendChild(corner);
      inner.setAttribute("aria-label", rank + " of " + ["spades", "hearts", "diamonds", "clubs"][card.suit]);
    }
    if (opts.from) {
      if (opts.draggable) {
        inner.draggable = true;
        inner.addEventListener("dragstart", (e) => handleDragStart(e, card, opts.from));
        inner.addEventListener("dragend", handleDragEnd);
      }
      inner.addEventListener("click", (e) => handleCardClick(e, card, opts.from));
    }
    if (opts.top !== undefined) inner.style.top = opts.top + "px";
    if (opts.left !== undefined) inner.style.left = opts.left + "px";
    if (state.selectedCard && selectedStack().includes(card)) inner.classList.add("selected");
    if (state.hint && state.hint.card === card) inner.classList.add("hint");
    return inner;
  }

  // Each column's cards overlap by a step per card (a smaller one for the face-down); a column too tall for the tableau squeezes its steps to fit.
  function columnTops(col) {
    const h = CARD_H * unit, room = TABLEAU_H * unit;
    const down = FACE_DOWN_STEP * h, up = FACE_UP_STEP * h;
    let natural = h;
    for (let i = 0; i < col.length - 1; i++) natural += col[i].faceUp ? up : down;
    const k = natural > room ? Math.max(0.3, (room - h) / (natural - h)) : 1;
    const tops = [];
    let y = 0;
    col.forEach((card) => { tops.push(y); y += (card.faceUp ? up : down) * k; });
    return tops;
  }

  function render() {
    const foundationsEl = $("#foundations");
    const tableauEl = $("#tableau");
    const stockEl = $("#stock");
    const wasteEl = $("#waste");
    const hintTo = state.hint && state.hint.to;

    foundationsEl.innerHTML = "";
    for (let i = 0; i < 4; i++) {
      const slot = document.createElement("div");
      slot.className = "foundation-slot";
      slot.dataset.index = i;
      if (hintTo && hintTo.type === "foundation" && hintTo.index === i) slot.classList.add("hint-target");
      slot.addEventListener("click", () => handleFoundationClick(i));
      const pile = state.foundations[i];
      if (pile.length > 0) {
        slot.appendChild(cardEl(pile[pile.length - 1], { from: { type: "foundation", index: i }, draggable: true }));
      }
      foundationsEl.appendChild(slot);
    }

    tableauEl.innerHTML = "";
    for (let c = 0; c < 7; c++) {
      const colEl = document.createElement("div");
      colEl.className = "tableau-column";
      colEl.dataset.column = c;
      if (hintTo && hintTo.type === "tableau" && hintTo.column === c) colEl.classList.add("hint-target");
      colEl.addEventListener("click", () => {
        if (state.selectedCard) attempt({ type: "tableau", column: c });
      });
      const col = state.tableau[c];
      const tops = columnTops(col);
      col.forEach((card, i) => {
        colEl.appendChild(cardEl(card, { from: { type: "tableau", column: c, index: i }, draggable: card.faceUp, top: tops[i] }));
      });
      tableauEl.appendChild(colEl);
    }

    stockEl.innerHTML = "";
    if (state.stock.length > 0) {
      const back = document.createElement("div");
      back.className = "card face-down";
      stockEl.appendChild(back);
    }
    stockEl.onclick = drawFromStock;  // an empty stock is clicked to turn the waste over again

    wasteEl.innerHTML = "";
    const shown = visibleWaste();
    shown.forEach((card, i) => {
      const isTop = i === shown.length - 1;  // only the top card can be played
      wasteEl.appendChild(cardEl(card, {
        from: isTop ? { type: "waste" } : null,
        draggable: isTop,
        left: i * WASTE_FAN * CARD_W * unit,
      }));
    });
    updateButtons();
  }

  // ----- the stock, undo -----

  function drawFromStock() {
    if (state.won) return;
    clearSelection();
    state.hint = null;
    if (state.stock.length === 0) {
      if (state.waste.length === 0) return;
      state.stock = state.waste.reverse();
      state.waste = [];
      state.wasteRevealIndex = 0;
      pushUndo({ type: "recycle" });
    } else {
      const count = Math.min(state.drawCount, state.stock.length);
      // the stock's top is its last card; Klondike turns the cards over one at a time, so the packet lands reversed: the card that was on top of the stock goes under the other two
      const drawn = state.stock.splice(-count).reverse();
      drawn.forEach((c) => (c.faceUp = true));
      state.waste.push(...drawn);
      state.wasteRevealIndex = Math.max(0, state.waste.length - state.drawCount);
      pushUndo({ type: "draw", cards: drawn });
    }
    render();
  }

  function pushUndo(entry) {
    state.undoStack.push(entry);
  }

  function canUndo() {
    const cfg = DIFFICULTY[state.level];
    return cfg.undos !== 0 && state.undoStack.length > 0 && state.undosLeft > 0 && !state.won;
  }

  function undo() {
    if (!canUndo()) return;
    const entry = state.undoStack.pop();
    if (state.undosLeft !== UNLIMITED) state.undosLeft--;
    clearSelection();
    state.hint = null;
    if (entry.type === "draw") {
      const cards = entry.cards;
      state.waste.splice(state.waste.length - cards.length, cards.length);
      cards.forEach((c) => (c.faceUp = false));
      state.stock.push(...cards.slice().reverse());  // back onto the stock in its own order, the first card drawn on top again
      state.wasteRevealIndex = Math.max(0, state.waste.length - state.drawCount);
    } else if (entry.type === "recycle") {
      const cards = state.stock.splice(0);
      cards.forEach((c) => (c.faceUp = true));
      state.waste = cards.reverse();
      state.wasteRevealIndex = Math.max(0, state.waste.length - state.drawCount);
    } else if (entry.type === "move") {
      const { from, to, cards: cardCount, flipped } = entry;
      const moved = to.type === "foundation" ? state.foundations[to.index].splice(-1) : state.tableau[to.column].splice(-cardCount);
      if (from.type === "foundation") {
        state.foundations[from.index].push(...moved);
      } else if (from.type === "waste") {
        state.waste.push(...moved);
      } else {
        const col = state.tableau[from.column];
        if (flipped && col.length > 0) col[col.length - 1].faceUp = false;  // the move had turned this card up: turn it back
        col.push(...moved);
      }
    }
    render();
  }

  // ----- the rules -----

  function canPlaceOnFoundation(card, foundIndex) {
    const pile = state.foundations[foundIndex];
    if (pile.length === 0) return card.rank === 1;
    const top = pile[pile.length - 1];
    return top.suit === card.suit && top.rank === card.rank - 1;
  }

  function canPlaceOnTableau(card, colIndex) {
    const col = state.tableau[colIndex];
    if (col.length === 0) return card.rank === 13;
    const top = col[col.length - 1];
    return top.faceUp && isRed(card.suit) !== isRed(top.suit) && top.rank === card.rank + 1;
  }

  function getCardsToMove(from, card) {
    if (!from) return [];
    if (from.type === "foundation" || from.type === "waste") return [card];
    const col = state.tableau[from.column];
    const idx = col.indexOf(card);
    return idx === -1 ? [] : col.slice(idx);
  }

  // takes the cards off where they were; true if that turned a face-down card up
  function takeFrom(from, cards) {
    if (from.type === "foundation") {
      state.foundations[from.index].pop();
    } else if (from.type === "waste") {
      state.waste.pop();
    } else {
      const col = state.tableau[from.column];
      col.splice(col.indexOf(cards[0]));
      if (col.length > 0 && !col[col.length - 1].faceUp) {
        col[col.length - 1].faceUp = true;
        return true;
      }
    }
    return false;
  }

  function doMove(from, card, to) {
    const cards = getCardsToMove(from, card);
    if (cards.length === 0) return false;
    if (to.type === "foundation") {
      if (cards.length > 1 || !canPlaceOnFoundation(card, to.index)) return false;
    } else {
      if (from.type === "tableau" && from.column === to.column) return false;
      if (!canPlaceOnTableau(card, to.column)) return false;
    }
    const flipped = takeFrom(from, cards);
    if (to.type === "foundation") state.foundations[to.index].push(card);
    else state.tableau[to.column].push(...cards);
    pushUndo({ type: "move", from: clone(from), to: clone(to), cards: cards.length, flipped });
    return true;
  }

  // ----- clicks -----

  function attempt(to) {
    const moved = doMove(state.selectedFrom, state.selectedCard, to);
    clearSelection();
    state.hint = null;
    render();
    if (moved) checkWin();
    return moved;
  }

  function handleCardClick(e, card, from) {
    if (!card.faceUp) return;  // a face-down card is part of its column: the click goes on to the column, as a place to move to
    e.stopPropagation();
    if (state.won) return;
    if (state.selectedCard) {
      const same = state.selectedCard === card;  // read before attempt() clears the selection: a second click on the selected card puts it down
      const to = from.type === "tableau" ? { type: "tableau", column: from.column } : from.type === "foundation" ? { type: "foundation", index: from.index } : null;
      if (to && attempt(to)) return;
      clearSelection();
      if (!same) { state.selectedCard = card; state.selectedFrom = from; }  // another card: pick that one instead
      state.hint = null;
      render();
      return;
    }
    state.selectedCard = card;
    state.selectedFrom = from;
    state.hint = null;
    render();
  }

  function handleFoundationClick(foundIndex) {
    if (state.selectedCard) attempt({ type: "foundation", index: foundIndex });
  }

  // ----- hints -----

  // A move that exists and is worth making: to a foundation, from the waste or the end of a column; a stack that uncovers a face-down card or empties its column; the waste's card onto a column.
  function findHint() {
    const top = wasteTop();
    for (let f = 0; f < 4; f++) {
      if (top && canPlaceOnFoundation(top, f)) return { from: { type: "waste" }, card: top, to: { type: "foundation", index: f } };
    }
    for (let c = 0; c < 7; c++) {
      const col = state.tableau[c];
      if (col.length === 0) continue;
      const last = col[col.length - 1];
      for (let f = 0; f < 4; f++) {
        if (canPlaceOnFoundation(last, f)) return { from: { type: "tableau", column: c, index: col.length - 1 }, card: last, to: { type: "foundation", index: f } };
      }
    }
    for (let c = 0; c < 7; c++) {
      const col = state.tableau[c];
      for (let i = 0; i < col.length; i++) {
        const card = col[i];
        if (!card.faceUp) continue;
        const useful = i > 0 ? !col[i - 1].faceUp : card.rank !== 13;
        if (!useful) continue;
        for (let c2 = 0; c2 < 7; c2++) {
          if (c2 !== c && canPlaceOnTableau(card, c2)) return { from: { type: "tableau", column: c, index: i }, card, to: { type: "tableau", column: c2 } };
        }
      }
    }
    if (top) {
      for (let c = 0; c < 7; c++) {
        if (canPlaceOnTableau(top, c)) return { from: { type: "waste" }, card: top, to: { type: "tableau", column: c } };
      }
    }
    return null;
  }

  let statusTimer = 0;
  function say(text) {
    $("#status").textContent = text;
    clearTimeout(statusTimer);
    if (text) statusTimer = setTimeout(() => { $("#status").textContent = ""; }, 3000);
  }

  let hintTimer = 0;
  function showHint() {
    if (!DIFFICULTY[state.level].hints || state.won) return;
    const hint = findHint();
    if (!hint) {
      say(state.stock.length > 0 || state.waste.length > 1 ? "No move on the board: try the stock." : "No moves left. Undo, or deal again.");
      return;
    }
    state.selectedCard = hint.card;
    state.selectedFrom = hint.from;
    state.hint = hint;
    render();
    clearTimeout(hintTimer);
    hintTimer = setTimeout(() => { if (state.hint === hint) { state.hint = null; render(); } }, 1600);
  }

  // ----- drag and drop (the mouse way; clicking a card and then its place works too) -----

  let dragSrc = null;

  function handleDragStart(e, card, from) {
    if (!card.faceUp || state.won) { e.preventDefault(); return; }
    dragSrc = { card, from };
    e.dataTransfer.effectAllowed = "move";
    e.dataTransfer.setData("text/plain", "");
    e.target.closest(".card").classList.add("dragging");
  }

  function handleDragEnd(e) {
    e.target.closest(".card")?.classList.remove("dragging");
    dragSrc = null;
  }

  function dropOn(e, selector, makeTo) {
    e.preventDefault();
    if (!dragSrc) return;
    const target = e.target.closest(selector);
    const src = dragSrc;
    dragSrc = null;
    if (!target) return;
    clearSelection();
    state.hint = null;
    if (doMove(src.from, src.card, makeTo(target))) {
      render();
      checkWin();
    } else {
      render();
    }
  }

  function initDragDrop() {
    const over = (e) => { e.preventDefault(); e.dataTransfer.dropEffect = "move"; };
    $("#tableau").addEventListener("dragover", over);
    $("#tableau").addEventListener("drop", (e) => dropOn(e, ".tableau-column", (el) => ({ type: "tableau", column: parseInt(el.dataset.column, 10) })));
    $("#foundations").addEventListener("dragover", over);
    $("#foundations").addEventListener("drop", (e) => dropOn(e, ".foundation-slot", (el) => ({ type: "foundation", index: parseInt(el.dataset.index, 10) })));
  }

  // ----- screens and buttons -----

  function checkWin() {
    const total = state.foundations.reduce((s, p) => s + p.length, 0);
    if (total === 52) {
      state.won = true;
      $("#winOverlay").classList.remove("hidden");
      $("#playAgainBtn").focus();
    }
  }

  function updateButtons() {
    const btn = $("#undoBtn");
    const cfg = DIFFICULTY[state.level];
    if (cfg.undos === 0) {
      btn.style.display = "none";
      return;
    }
    btn.style.display = "";
    btn.disabled = !canUndo();
    $("#undoCount").textContent = cfg.undos === -1 ? "" : `(${state.undosLeft})`;
  }

  function startGame(level) {
    state.level = level;
    $("#levelScreen").classList.add("hidden");
    $("#gameScreen").classList.remove("hidden");
    $("#winOverlay").classList.add("hidden");
    $("#levelBadge").textContent = level.charAt(0).toUpperCase() + level.slice(1);
    $("#hintBtn").style.display = DIFFICULTY[level].hints ? "" : "none";
    say("");
    deal();
    render();
  }

  function newGame() {
    $("#winOverlay").classList.add("hidden");
    say("");
    deal();
    render();
  }

  function goToLevelScreen() {
    $("#gameScreen").classList.add("hidden");
    $("#winOverlay").classList.add("hidden");
    $("#levelScreen").classList.remove("hidden");
  }

  function inGame() {
    return !$("#gameScreen").classList.contains("hidden");
  }

  function keyDown(e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.target.closest && e.target.closest("button") && (e.key === " " || e.key === "Enter")) return;  // a focused button keeps its own key
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    if (!inGame()) {
      const level = { 1: "easy", 2: "medium", 3: "hard" }[key];
      if (level) { e.preventDefault(); startGame(level); }
      return;
    }
    if (state.won) {
      if (key === "n" || key === "Enter" || key === " ") { e.preventDefault(); newGame(); }
      else if (key === "l") { e.preventDefault(); goToLevelScreen(); }
      return;
    }
    if (key === " " || key === "d") drawFromStock();
    else if (key === "u") undo();
    else if (key === "h") showHint();
    else if (key === "n") newGame();
    else if (key === "l") goToLevelScreen();
    else return;
    e.preventDefault();
  }

  function init() {
    layout();
    window.addEventListener("resize", () => { layout(); if (inGame()) render(); });
    $$(".level-btn").forEach((btn) => btn.addEventListener("click", () => startGame(btn.dataset.level)));
    $("#newGameBtn").addEventListener("click", newGame);
    $("#changeLevelBtn").addEventListener("click", goToLevelScreen);
    $("#undoBtn").addEventListener("click", undo);
    $("#hintBtn").addEventListener("click", showHint);
    $("#playAgainBtn").addEventListener("click", newGame);
    $("#changeLevelFromWinBtn").addEventListener("click", goToLevelScreen);
    // a clicked button gives the keyboard back to the game, so Space draws instead of pressing the button again
    $$("button").forEach((btn) => btn.addEventListener("click", () => btn.blur()));
    document.addEventListener("keydown", keyDown);
    initDragDrop();
  }

  init();
})();
