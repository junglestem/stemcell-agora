// Chess: vendored from he-is-talha/html-css-javascript-games (03-Chess-Game), MIT, Copyright (c) 2024 Talha Bin Yousaf (see LICENSE beside this file).
// Changes for Mental Break (#352): every piece glyph carries U+FE0E (text presentation, so the black pawn U+265F is never drawn as an emoji); the board's click handler is
// bound once (it was bound again on every "Vs ..." choice, so a second game ran each click twice); "New Game" and "Change Mode" cancel a pending AI reply and an open
// promotion prompt. The rules are the upstream's: castling, promotion (the AI always queens), check, checkmate, stalemate, a depth-2 minimax AI. The upstream's move
// generator offered the en passant square but its capture never removed the pawn (it compared the move to itself), so that square, its legality simulation and its capture block are removed: this build
// does NOT offer en passant. There is also no draw by repetition, fifty-move or insufficient material.
// Save/resume (#369): the game in progress is kept in this browser's localStorage under a namespaced key (the page is same-origin with the board, which shares its storage; Snake's high score is
// keyed the same way) and written after every move; opening Chess with a saved game resumes it instead of showing the mode screen. Checkmate, stalemate, New Game and Change Mode clear it.
// A saved Vs AI game with the AI to move is resumed by running the same step that schedules the AI's reply, so a resumed game never waits on a move nobody will make. Nothing leaves the browser.
// Networked play (#370): a third mode, "net", played against another signed-in user of the deployment. This file only plays a recorded move list and reports the player's own move
// (globalThis.MoabChess, below); net.js owns the server conversation. The server checks every move itself (apps/shell/chessrules.py), so nothing this file decides is trusted for a result.
(function () {
  "use strict";

  const PIECES = {
    K: { w: "♔\uFE0E", b: "♚\uFE0E" },
    Q: { w: "♕\uFE0E", b: "♛\uFE0E" },
    R: { w: "♖\uFE0E", b: "♜\uFE0E" },
    B: { w: "♗\uFE0E", b: "♝\uFE0E" },
    N: { w: "♘\uFE0E", b: "♞\uFE0E" },
    P: { w: "♙\uFE0E", b: "♟\uFE0E" },
  };

  const PIECE_VALUES = { P: 1, N: 3, B: 3, R: 5, Q: 9, K: 0 };

  let board = [];
  let turn = "w";
  let selected = null;
  let validMoves = [];
  let mode = "friend";
  let kingMoved = { w: false, b: false };
  let rookMoved = { w: [false, false], b: [false, false] };
  let lastMove = null;
  let lastMoveFrom = null;
  let pendingPromotion = null;
  let gameOver = false;
  let aiTimer = null;
  let played = [];  // every move of the game so far, as text ("e2e4", "e7e8q"): what a networked game is made of
  let flipped = false;  // networked, playing black: the board is seen from black's side
  let replaying = false;  // applying moves the server recorded: not the player's own, so not reported
  let arriving = false;  // the next render is of a move that just arrived from the opponent: it is drawn with a short flash
  let net = null;  // net.js's hooks: { canMove(), onMove(text) }

  const SAVE_KEY = "moab-mb-chess-game";
  const SAVE_VERSION = 1;

  const boardEl = document.getElementById("board");
  const modeScreen = document.getElementById("modeScreen");
  const gameScreen = document.getElementById("gameScreen");
  const turnLabel = document.getElementById("turnLabel");
  const modeBadge = document.getElementById("modeBadge");
  const promotionOverlay = document.getElementById("promotionOverlay");
  const promotionPiecesEl = document.getElementById("promotionPieces");
  const gameOverOverlay = document.getElementById("gameOverOverlay");
  const gameOverTitle = document.getElementById("gameOverTitle");
  const gameOverMessage = document.getElementById("gameOverMessage");

  function initBoard() {
    board = [
      [
        { type: "R", color: "b" },
        { type: "N", color: "b" },
        { type: "B", color: "b" },
        { type: "Q", color: "b" },
        { type: "K", color: "b" },
        { type: "B", color: "b" },
        { type: "N", color: "b" },
        { type: "R", color: "b" },
      ],
      Array(8)
        .fill(null)
        .map(() => ({ type: "P", color: "b" })),
      ...Array(4)
        .fill(null)
        .map(() => Array(8).fill(null)),
      Array(8)
        .fill(null)
        .map(() => ({ type: "P", color: "w" })),
      [
        { type: "R", color: "w" },
        { type: "N", color: "w" },
        { type: "B", color: "w" },
        { type: "Q", color: "w" },
        { type: "K", color: "w" },
        { type: "B", color: "w" },
        { type: "N", color: "w" },
        { type: "R", color: "w" },
      ],
    ];
    turn = "w";
    selected = null;
    validMoves = [];
    kingMoved = { w: false, b: false };
    rookMoved = { w: [false, false], b: [false, false] };
    lastMove = null;
    lastMoveFrom = null;
    pendingPromotion = null;
    gameOver = false;
    played = [];
  }

  function squareName(r, c) {
    return "abcdefgh"[c] + (8 - r);
  }

  function clearSave() {
    try { localStorage.removeItem(SAVE_KEY); } catch (e) { /* no storage */ }
  }

  function saveGame() {
    try {
      localStorage.setItem(SAVE_KEY, JSON.stringify({ v: SAVE_VERSION, mode, board, turn, kingMoved, rookMoved, lastMove, lastMoveFrom }));
    } catch (e) { /* no storage */ }
  }

  function isFlagPair(v) {
    return Array.isArray(v) && v.length === 2 && v.every((x) => typeof x === "boolean");
  }

  function isSquare(v) {
    return Array.isArray(v) && v.length === 2 && v.every((x) => Number.isInteger(x) && x >= 0 && x < 8);
  }

  // The saved game, or null when there is none or it is not one this build wrote (a stale or hand-edited value is dropped, never trusted).
  function readSave() {
    let data;
    try { data = JSON.parse(localStorage.getItem(SAVE_KEY)); } catch (e) { return null; }
    if (!data || data.v !== SAVE_VERSION) return null;
    if (data.mode !== "friend" && data.mode !== "ai") return null;
    if (data.turn !== "w" && data.turn !== "b") return null;
    if (!Array.isArray(data.board) || data.board.length !== 8) return null;
    const kings = { w: 0, b: 0 };
    for (const row of data.board) {
      if (!Array.isArray(row) || row.length !== 8) return null;
      for (const cell of row) {
        if (cell === null) continue;
        if (!cell || !PIECES[cell.type] || (cell.color !== "w" && cell.color !== "b")) return null;
        if (cell.type === "K") kings[cell.color]++;
      }
    }
    if (kings.w !== 1 || kings.b !== 1) return null;
    const km = data.kingMoved, rm = data.rookMoved;
    if (!km || typeof km.w !== "boolean" || typeof km.b !== "boolean" || !rm || !isFlagPair(rm.w) || !isFlagPair(rm.b)) return null;
    const lm = data.lastMove;
    if (lm !== null && !(lm && PIECES[lm.piece] && isSquare([lm.fromR, lm.fromC]) && isSquare([lm.toR, lm.toC]))) return null;
    if (data.lastMoveFrom !== null && !isSquare(data.lastMoveFrom)) return null;
    return data;
  }

  function inBounds(r, c) {
    return r >= 0 && r < 8 && c >= 0 && c < 8;
  }

  function getPiece(r, c) {
    return inBounds(r, c) ? board[r][c] : null;
  }

  function isSquareAttacked(r, c, byColor) {
    const enemy = byColor === "w" ? "b" : "w";
    for (let ri = 0; ri < 8; ri++) {
      for (let ci = 0; ci < 8; ci++) {
        const p = getPiece(ri, ci);
        if (!p || p.color !== byColor) continue;
        const moves = getRawMoves(ri, ci, true);
        if (moves.some((m) => m[0] === r && m[1] === c)) return true;
      }
    }
    return false;
  }

  function getKingPos(color) {
    for (let r = 0; r < 8; r++)
      for (let c = 0; c < 8; c++) {
        const p = getPiece(r, c);
        if (p && p.type === "K" && p.color === color) return [r, c];
      }
    return null;
  }

  function getRawMoves(r, c, forAttackOnly) {
    const piece = getPiece(r, c);
    if (!piece) return [];
    const { type, color } = piece;
    const moves = [];
    const dirs = [
      [-1, 0],
      [1, 0],
      [0, -1],
      [0, 1],
      [-1, -1],
      [-1, 1],
      [1, -1],
      [1, 1],
    ];
    const knightDirs = [
      [-2, -1],
      [-2, 1],
      [-1, -2],
      [-1, 2],
      [1, -2],
      [1, 2],
      [2, -1],
      [2, 1],
    ];

    function add(r1, c1) {
      if (!inBounds(r1, c1)) return;
      const target = getPiece(r1, c1);
      if (!target) moves.push([r1, c1]);
      else if (target.color !== color) moves.push([r1, c1]);
    }

    function slide(dr, dc) {
      let r1 = r + dr,
        c1 = c + dc;
      while (inBounds(r1, c1)) {
        const target = getPiece(r1, c1);
        if (!target) {
          moves.push([r1, c1]);
          r1 += dr;
          c1 += dc;
          continue;
        }
        if (target.color !== color) moves.push([r1, c1]);
        break;
      }
    }

    if (type === "R") {
      slide(-1, 0);
      slide(1, 0);
      slide(0, -1);
      slide(0, 1);
    } else if (type === "B") {
      slide(-1, -1);
      slide(-1, 1);
      slide(1, -1);
      slide(1, 1);
    } else if (type === "Q") {
      dirs.forEach(([dr, dc]) => slide(dr, dc));
    } else if (type === "N") {
      knightDirs.forEach(([dr, dc]) => add(r + dr, c + dc));
    } else if (type === "K") {
      dirs.forEach(([dr, dc]) => add(r + dr, c + dc));
      if (!forAttackOnly) {
        if (color === "w" && !kingMoved.w && !rookMoved.w[0] && !getPiece(7, 1) && !getPiece(7, 2) && !getPiece(7, 3) && !isSquareAttacked(7, 4, "b") && !isSquareAttacked(7, 3, "b") && !isSquareAttacked(7, 2, "b"))
          moves.push([7, 2]);
        if (color === "w" && !kingMoved.w && !rookMoved.w[1] && !getPiece(7, 5) && !getPiece(7, 6) && !isSquareAttacked(7, 4, "b") && !isSquareAttacked(7, 5, "b") && !isSquareAttacked(7, 6, "b"))
          moves.push([7, 6]);
        if (color === "b" && !kingMoved.b && !rookMoved.b[0] && !getPiece(0, 1) && !getPiece(0, 2) && !getPiece(0, 3) && !isSquareAttacked(0, 4, "w") && !isSquareAttacked(0, 3, "w") && !isSquareAttacked(0, 2, "w"))
          moves.push([0, 2]);
        if (color === "b" && !kingMoved.b && !rookMoved.b[1] && !getPiece(0, 5) && !getPiece(0, 6) && !isSquareAttacked(0, 4, "w") && !isSquareAttacked(0, 5, "w") && !isSquareAttacked(0, 6, "w"))
          moves.push([0, 6]);
      }
    } else if (type === "P") {
      const forward = color === "w" ? -1 : 1;
      const startRow = color === "w" ? 6 : 1;
      if (!forAttackOnly) {
        if (!getPiece(r + forward, c)) {
          moves.push([r + forward, c]);
          if (r === startRow && !getPiece(r + 2 * forward, c)) moves.push([r + 2 * forward, c]);
        }
      }
      [[r + forward, c - 1], [r + forward, c + 1]].forEach(([r1, c1]) => {
        if (!inBounds(r1, c1)) return;
        const target = getPiece(r1, c1);
        if (target && target.color !== color) moves.push([r1, c1]);
      });
    }

    return moves;
  }

  function getLegalMoves(r, c) {
    const piece = getPiece(r, c);
    if (!piece || piece.color !== turn) return [];
    const raw = getRawMoves(r, c, false);
    const legal = [];
    const kr = piece.type === "K" ? r : getKingPos(turn)[0];
    const kc = piece.type === "K" ? r : getKingPos(turn)[1];

    for (const [toR, toC] of raw) {
      const captured = board[toR][toC];
      const fromPiece = board[r][c];
      board[toR][toC] = fromPiece;
      board[r][c] = null;

      let castlingRook = null;
      if (piece.type === "K" && Math.abs(toC - c) === 2) {
        const rookCol = toC === 2 ? 0 : 7;
        const newRookCol = toC === 2 ? 3 : 5;
        castlingRook = { from: [r, rookCol], to: [r, newRookCol], piece: board[r][rookCol] };
        board[r][newRookCol] = board[r][rookCol];
        board[r][rookCol] = null;
      }

      const kingR = piece.type === "K" ? toR : kr;
      const kingC = piece.type === "K" ? toC : kc;
      const inCheck = isSquareAttacked(kingR, kingC, turn === "w" ? "b" : "w");

      board[r][c] = fromPiece;
      board[toR][toC] = captured;
      if (castlingRook) {
        board[castlingRook.from[0]][castlingRook.from[1]] = castlingRook.piece;
        board[castlingRook.to[0]][castlingRook.to[1]] = null;
      }

      if (!inCheck) legal.push([toR, toC]);
    }
    return legal;
  }

  function getAllMoves(color) {
    const moves = [];
    for (let r = 0; r < 8; r++)
      for (let c = 0; c < 8; c++) {
        const piece = getPiece(r, c);
        if (piece && piece.color === color) {
          getLegalMoves(r, c).forEach(([toR, toC]) => moves.push({ from: [r, c], to: [toR, toC] }));
        }
      }
    return moves;
  }

  function isCheck(color) {
    const k = getKingPos(color);
    return k && isSquareAttacked(k[0], k[1], color === "w" ? "b" : "w");
  }

  function isCheckmate(color) {
    return isCheck(color) && getAllMoves(color).length === 0;
  }

  function isStalemate(color) {
    return !isCheck(color) && getAllMoves(color).length === 0;
  }

  function makeMove(fromR, fromC, toR, toC, promotionType, recorded) {
    const piece = board[fromR][fromC];
    if (!piece) return false;
    if (!recorded) {  // a move the server recorded is applied as it was (it was checked there), whatever this generator thinks of it
      const legal = getLegalMoves(fromR, fromC);
      if (!legal.some(([r, c]) => r === toR && c === toC)) return false;
    }

    const captured = board[toR][toC];
    lastMoveFrom = [fromR, fromC];
    lastMove = { piece: piece.type, fromR, fromC, toR, toC };

    if (piece.type === "K") {
      if (piece.color === "w") kingMoved.w = true;
      else kingMoved.b = true;
      if (Math.abs(toC - fromC) === 2) {
        const rookCol = toC === 2 ? 0 : 7;
        const newRookCol = toC === 2 ? 3 : 5;
        board[fromR][newRookCol] = board[fromR][rookCol];
        board[fromR][rookCol] = null;
      }
    }
    if (piece.type === "R") {
      if (piece.color === "w") {
        if (fromC === 0) rookMoved.w[0] = true;
        if (fromC === 7) rookMoved.w[1] = true;
      } else {
        if (fromC === 0) rookMoved.b[0] = true;
        if (fromC === 7) rookMoved.b[1] = true;
      }
    }

    let promo = promotionType;
    if (piece.type === "P" && (toR === 0 || toR === 7)) promo = promo || "Q";
    board[toR][toC] = promo ? { type: promo, color: piece.color } : piece;
    board[fromR][fromC] = null;

    turn = turn === "w" ? "b" : "w";
    const text = squareName(fromR, fromC) + squareName(toR, toC) + (piece.type === "P" && promo ? promo.toLowerCase() : "");
    played.push(text);
    if (mode === "net" && !replaying && net) net.onMove(text);
    return true;
  }

  function copyBoard() {
    return board.map((row) => row.map((cell) => (cell ? { ...cell } : null)));
  }

  function copyFlags() {
    return {
      kingMoved: { ...kingMoved },
      rookMoved: { w: [...rookMoved.w], b: [...rookMoved.b] },
    };
  }

  function restoreBoard(b, flags, t, lm) {
    board = b.map((row) => row.map((c) => (c ? { ...c } : null)));
    kingMoved = flags.kingMoved;
    rookMoved = { w: [...flags.rookMoved.w], b: [...flags.rookMoved.b] };
    turn = t;
    lastMove = lm;
  }

  function evaluate() {
    let score = 0;
    for (let r = 0; r < 8; r++) {
      for (let c = 0; c < 8; c++) {
        const p = getPiece(r, c);
        if (!p) continue;
        const v = PIECE_VALUES[p.type];
        score += p.color === "w" ? v : -v;
      }
    }
    return score;
  }

  function getBestMove(depth) {
    const moves = getAllMoves("b");
    if (moves.length === 0) return null;
    const b0 = copyBoard();
    const f0 = copyFlags();
    const t0 = turn;
    const lm0 = lastMove ? { ...lastMove } : null;

    let bestScore = -Infinity;
    let bestMove = moves[0];

    for (const move of moves) {
      makeMove(move.from[0], move.from[1], move.to[0], move.to[1]);
      const score = -minimax(depth - 1, -Infinity, Infinity, false);
      restoreBoard(b0, f0, t0, lm0);
      if (score > bestScore) {
        bestScore = score;
        bestMove = move;
      }
    }
    return bestMove;
  }

  function minimax(depth, alpha, beta, isMax) {
    if (depth === 0) return evaluate();
    const color = isMax ? "b" : "w";
    const moves = getAllMoves(color);
    if (moves.length === 0) {
      if (isCheck(color)) return isMax ? -10000 : 10000;
      return 0;
    }

    const b0 = copyBoard();
    const f0 = copyFlags();
    const t0 = turn;
    const lm0 = lastMove ? { ...lastMove } : null;

    if (isMax) {
      let maxEval = -Infinity;
      for (const move of moves) {
        makeMove(move.from[0], move.from[1], move.to[0], move.to[1]);
        const eval_ = minimax(depth - 1, alpha, beta, false);
        restoreBoard(b0, f0, t0, lm0);
        maxEval = Math.max(maxEval, eval_);
        alpha = Math.max(alpha, eval_);
        if (beta <= alpha) break;
      }
      return maxEval;
    } else {
      let minEval = Infinity;
      for (const move of moves) {
        makeMove(move.from[0], move.from[1], move.to[0], move.to[1]);
        const eval_ = minimax(depth - 1, alpha, beta, true);
        restoreBoard(b0, f0, t0, lm0);
        minEval = Math.min(minEval, eval_);
        beta = Math.min(beta, eval_);
        if (beta <= alpha) break;
      }
      return minEval;
    }
  }

  function render() {
    boardEl.innerHTML = "";
    const kingPos = getKingPos(turn);
    const inCheckKing = kingPos && isSquareAttacked(kingPos[0], kingPos[1], turn === "w" ? "b" : "w");

    for (let i = 0; i < 64; i++) {
      const r = flipped ? 7 - Math.floor(i / 8) : Math.floor(i / 8);
      const c = flipped ? 7 - (i % 8) : i % 8;
      const sq = document.createElement("div");
      sq.className = "square";
      if ((r + c) % 2 === 0) sq.classList.add("light");
      else sq.classList.add("dark");
      sq.dataset.row = r;
      sq.dataset.col = c;
      const piece = getPiece(r, c);
      if (piece) {
        sq.textContent = PIECES[piece.type][piece.color];
        sq.classList.add(piece.color === "w" ? "white" : "black");
      }
      if (selected && selected[0] === r && selected[1] === c) sq.classList.add("highlight");
      if (validMoves.some(([a, b]) => a === r && b === c)) sq.classList.add("move-target");
      if (kingPos && r === kingPos[0] && c === kingPos[1] && inCheckKing) sq.classList.add("check");
      if ((lastMoveFrom && r === lastMoveFrom[0] && c === lastMoveFrom[1]) || (lastMove && r === lastMove.toR && c === lastMove.toC)) sq.classList.add("last-move");
      if (arriving && lastMove && r === lastMove.toR && c === lastMove.toC) sq.classList.add("arrived");
      boardEl.appendChild(sq);
    }
    arriving = false;
  }

  function updateTurnLabel() {
    if (gameOver || mode === "net") return;  // a networked game's label is net.js's: it knows whose move it is and whose side you are
    if (turn === "w") turnLabel.textContent = "White to move";
    else turnLabel.textContent = "Black to move";
  }

  function showPromotion(fromR, fromC, toR, toC) {
    pendingPromotion = { fromR, fromC, toR, toC };
    promotionOverlay.classList.remove("hidden");
    const color = board[fromR][fromC].color;
    const options = ["Q", "R", "B", "N"];
    promotionPiecesEl.innerHTML = "";
    options.forEach((type) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "promotion-piece-btn";
      btn.textContent = PIECES[type][color];
      btn.dataset.type = type;
      btn.addEventListener("click", () => {
        makeMove(fromR, fromC, toR, toC, type);
        promotionOverlay.classList.add("hidden");
        pendingPromotion = null;
        render();
        updateTurnLabel();
        afterMove();
      });
      promotionPiecesEl.appendChild(btn);
    });
  }

  function afterMove() {
    if (mode === "net") return;  // the server decides a networked game's end and its result; net.js draws it
    if (isCheckmate("w")) {
      gameOver = true;
      clearSave();
      gameOverTitle.textContent = "Checkmate!";
      gameOverMessage.textContent = "Black wins.";
      gameOverOverlay.classList.remove("hidden");
      return;
    }
    if (isCheckmate("b")) {
      gameOver = true;
      clearSave();
      gameOverTitle.textContent = "Checkmate!";
      gameOverMessage.textContent = "White wins.";
      gameOverOverlay.classList.remove("hidden");
      return;
    }
    if (isStalemate(turn)) {
      gameOver = true;
      clearSave();
      gameOverTitle.textContent = "Stalemate";
      gameOverMessage.textContent = "Draw.";
      gameOverOverlay.classList.remove("hidden");
      return;
    }
    if (isCheck(turn)) {
      // just highlight king, label can say "Check"
      turnLabel.textContent = (turn === "w" ? "White" : "Black") + " is in check!";
    }

    saveGame();

    if (mode === "ai" && turn === "b") {
      clearTimeout(aiTimer);
      aiTimer = setTimeout(() => {
        const move = getBestMove(2);
        if (move) {
          const piece = board[move.from[0]][move.from[1]];
          const isPromo = piece.type === "P" && (move.to[0] === 0 || move.to[0] === 7);
          if (isPromo) {
            makeMove(move.from[0], move.from[1], move.to[0], move.to[1], "Q");
          } else {
            makeMove(move.from[0], move.from[1], move.to[0], move.to[1]);
          }
          render();
          updateTurnLabel();
          afterMove();
        }
      }, 300);
    }
  }

  function onSquareClick(r, c) {
    if (gameOver || pendingPromotion) return;
    if (mode === "ai" && turn === "b") return;
    if (mode === "net" && !(net && net.canMove() && turn === net.color())) return;  // networked: only your own pieces, on your own turn, while the game is on

    const piece = getPiece(r, c);
    if (selected) {
      const [sr, sc] = selected;
      if (validMoves.some(([tr, tc]) => tr === r && tc === c)) {
        const movingPiece = board[sr][sc];
        const isPromo = movingPiece.type === "P" && (r === 0 || r === 7);
        if (isPromo) {
          showPromotion(sr, sc, r, c);
          return;
        }
        makeMove(sr, sc, r, c);
        selected = null;
        validMoves = [];
        render();
        updateTurnLabel();
        afterMove();
        return;
      }
      selected = null;
      validMoves = [];
    }
    if (piece && piece.color === turn) {
      selected = [r, c];
      validMoves = getLegalMoves(r, c);
    }
    render();
  }

  function bindBoard() {
    boardEl.addEventListener("click", (e) => {
      const sq = e.target.closest(".square");
      if (!sq) return;
      const r = parseInt(sq.dataset.row, 10);
      const c = parseInt(sq.dataset.col, 10);
      onSquareClick(r, c);
    });
  }

  function showGame(m) {
    mode = m;
    modeScreen.classList.add("hidden");
    gameScreen.classList.remove("hidden");
    modeBadge.textContent = m === "ai" ? "Vs AI" : "Vs Friend";
    clearSave();
    initBoard();
    render();
    updateTurnLabel();
  }

  // Launch: a saved game in progress comes back as it was (same position, turn, mode, castling rights, last move); afterMove() then re-runs the end-of-move step, which
  // schedules the AI's reply when it is the AI's turn and puts the "in check" label back.
  function resumeSaved() {
    const saved = readSave();
    if (!saved) return;
    mode = saved.mode;
    board = saved.board;
    turn = saved.turn;
    kingMoved = saved.kingMoved;
    rookMoved = saved.rookMoved;
    lastMove = saved.lastMove;
    lastMoveFrom = saved.lastMoveFrom;
    selected = null;
    validMoves = [];
    pendingPromotion = null;
    gameOver = false;
    if (isCheckmate("w") || isCheckmate("b") || isStalemate(turn)) {
      clearSave();
      initBoard();
      return;
    }
    modeScreen.classList.add("hidden");
    gameScreen.classList.remove("hidden");
    modeBadge.textContent = mode === "ai" ? "Vs AI" : "Vs Friend";
    render();
    updateTurnLabel();
    afterMove();
  }

  bindBoard();

  document.getElementById("vsFriendBtn").addEventListener("click", () => showGame("friend"));
  document.getElementById("vsAiBtn").addEventListener("click", () => showGame("ai"));

  function abandonPending() {
    clearTimeout(aiTimer);
    pendingPromotion = null;
    promotionOverlay.classList.add("hidden");
  }

  document.getElementById("newGameBtn").addEventListener("click", () => {
    abandonPending();
    clearSave();
    initBoard();
    render();
    updateTurnLabel();
    gameOverOverlay.classList.add("hidden");
  });

  document.getElementById("changeModeBtn").addEventListener("click", () => {
    abandonPending();
    clearSave();
    modeScreen.classList.remove("hidden");
    gameScreen.classList.add("hidden");
    gameOverOverlay.classList.add("hidden");
  });

  document.getElementById("playAgainBtn").addEventListener("click", () => {
    abandonPending();
    modeScreen.classList.remove("hidden");
    gameScreen.classList.add("hidden");
    gameOverOverlay.classList.add("hidden");
  });

  // ---- networked play (#370): what net.js uses ---------------------------------------------------------------------------------------------------------------------
  function applyText(text) {
    const col = (ch) => "abcdefgh".indexOf(ch);
    const promo = text.length > 4 ? text[4].toUpperCase() : undefined;
    return makeMove(8 - Number(text[1]), col(text[0]), 8 - Number(text[3]), col(text[2]), promo, true);
  }

  function load(moves) {  // the whole game from its move list
    abandonPending();
    initBoard();
    replaying = true;
    for (const text of moves) applyText(text);
    replaying = false;
    render();
  }

  globalThis.MoabChess = {
    hook(hooks) { net = hooks; },
    open(moves, color) {  // show a networked game, seen from `color`'s side
      mode = "net";
      flipped = color === "b";
      modeScreen.classList.add("hidden");
      gameScreen.classList.remove("hidden");
      gameOverOverlay.classList.add("hidden");
      load(moves);
    },
    close() {  // leave the board (to the lobby)
      abandonPending();
      mode = "friend";
      flipped = false;
      gameScreen.classList.add("hidden");
    },
    sync(moves) {  // bring the board to the server's list: true if anything changed. New moves at the end are played (the last one flashes); anything else is a full reload
      const same = played.length <= moves.length && played.every((text, i) => text === moves[i]);
      if (same && played.length === moves.length) return false;
      selected = null;
      validMoves = [];
      if (!same) { load(moves); return true; }
      replaying = true;
      for (const text of moves.slice(played.length)) applyText(text);
      replaying = false;
      arriving = true;
      render();
      return true;
    },
    reload: load,
    state() { return { turn, check: Boolean(isCheck(turn)), moves: played.slice() }; },
  };

  resumeSaved();
})();
