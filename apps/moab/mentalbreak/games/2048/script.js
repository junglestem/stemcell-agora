// Mental Break (#352): he-is-talha/html-css-javascript-games, 10-2048-Game (MIT, Copyright (c) 2024 Talha Bin Yousaf). The board, the slide-then-merge-then-slide idea, the scoring (a merge
// adds the new tile) and the win/lose messages are the author's. Changed for this board: the move logic is rewritten over a 4x4 array (the original merged across row ends, spawned a
// tile on a move that moved nothing, called a full board "lost" while merges remained, and recursed without end on a full board); the game ends properly (2048 wins, no move left loses)
// and shows it in the page (no alert); the keys are taken on keydown with preventDefault so the arrows never scroll anything; a New game button and the N key start over;
// the stage is scaled to fit the monitor; the score is reported to the shelf through the bridge. Nothing is stored and nothing is fetched.
(function () {
  "use strict";
  var SIZE = 4, WIN = 2048;
  var grid = document.getElementById("grid"), scoreEl = document.getElementById("score"), resultEl = document.getElementById("result"), stage = document.getElementById("stage");
  var cells = [], board, score, over, won;

  for (var i = 0; i < SIZE * SIZE; i++) { var cell = document.createElement("div"); grid.appendChild(cell); cells.push(cell); }

  function empty() { var out = []; for (var r = 0; r < SIZE; r++) for (var c = 0; c < SIZE; c++) if (!board[r][c]) out.push([r, c]); return out; }
  function spawn() {
    var free = empty();
    if (!free.length) return;
    var at = free[Math.floor(Math.random() * free.length)];
    board[at[0]][at[1]] = Math.random() < 0.9 ? 2 : 4;
  }
  // Slide one line toward index 0 and merge equal neighbours once each: the original's "move, combine, move" in one pass.
  function slide(line) {
    var tiles = line.filter(Boolean), out = [], gained = 0;
    for (var k = 0; k < tiles.length; k++) {
      if (tiles[k] === tiles[k + 1]) { out.push(tiles[k] * 2); gained += tiles[k] * 2; k++; } else out.push(tiles[k]);
    }
    while (out.length < SIZE) out.push(0);
    return { line: out, gained: gained };
  }
  function move(dir) {  // dir: 0 left, 1 up, 2 right, 3 down. Returns whether anything changed.
    var changed = false, gained = 0;
    for (var n = 0; n < SIZE; n++) {
      var line = [];
      for (var m = 0; m < SIZE; m++) line.push(dir === 0 ? board[n][m] : dir === 2 ? board[n][SIZE - 1 - m] : dir === 1 ? board[m][n] : board[SIZE - 1 - m][n]);
      var result = slide(line);
      gained += result.gained;
      for (m = 0; m < SIZE; m++) {
        var r = dir === 0 || dir === 2 ? n : dir === 1 ? m : SIZE - 1 - m, c = dir === 1 || dir === 3 ? n : dir === 0 ? m : SIZE - 1 - m;
        if (board[r][c] !== result.line[m]) { board[r][c] = result.line[m]; changed = true; }
      }
    }
    score += gained;
    return changed;
  }
  function canMove() {
    if (empty().length) return true;
    for (var r = 0; r < SIZE; r++) for (var c = 0; c < SIZE; c++) {
      if (c + 1 < SIZE && board[r][c] === board[r][c + 1]) return true;
      if (r + 1 < SIZE && board[r][c] === board[r + 1][c]) return true;
    }
    return false;
  }
  function draw() {
    for (var r = 0; r < SIZE; r++) for (var c = 0; c < SIZE; c++) {
      var v = board[r][c], el = cells[r * SIZE + c];
      el.textContent = v || "";
      el.setAttribute("data-v", v > WIN ? "big" : v);
      if (v > WIN) el.setAttribute("data-big", ""); else el.removeAttribute("data-big");
    }
    scoreEl.textContent = score;
    if (window.MentalBreak) window.MentalBreak.score(score);
  }
  function say(html) { resultEl.innerHTML = html; }
  function start() {
    board = []; for (var r = 0; r < SIZE; r++) board.push([0, 0, 0, 0]);
    score = 0; over = false; won = false;
    spawn(); spawn(); draw();
    say("Join the numbers and get to the <b>2048</b> tile!");
  }
  function press(dir) {
    if (over || !move(dir)) return;
    spawn();
    draw();
    if (!won && board.some(function (row) { return row.indexOf(WIN) >= 0; })) { won = true; say("You <b>WIN</b>! Keep going for a higher score."); }
    if (!canMove()) { over = true; say(won ? "No moves left. Final score " + score + "." : "You <b>LOSE</b>: no moves left."); }
    if (over && window.MentalBreak) window.MentalBreak.over(score, won ? "win" : "loss");  // Mental Break (#363): the finished game, once
  }

  var KEYS = { ArrowLeft: 0, ArrowUp: 1, ArrowRight: 2, ArrowDown: 3 };
  window.addEventListener("keydown", function (event) {
    if (event.ctrlKey || event.metaKey || event.altKey) return;
    if (event.key in KEYS) { event.preventDefault(); press(KEYS[event.key]); }
    else if (event.key === "n" || event.key === "N") start();
  });
  document.getElementById("again").addEventListener("click", function () { start(); this.blur(); });

  // Fit the stage to the monitor's screen, keeping its proportions (the page is the iframe's whole viewport).
  function fit() {
    stage.style.transform = "none";
    var scale = Math.min(window.innerWidth / (stage.offsetWidth + 24), window.innerHeight / (stage.offsetHeight + 24));
    stage.style.transform = "scale(" + Math.max(0.2, scale) + ")";
  }
  window.addEventListener("resize", fit);
  start(); fit();
  window.addEventListener("load", fit);
})();
