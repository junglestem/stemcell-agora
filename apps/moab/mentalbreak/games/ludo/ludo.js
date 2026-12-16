// Ludo, adapted from sausi-7/games board/ludo (MIT, Copyright (c) 2026 Saurabh Singh).
// The upstream page never ended a game, its route was not a 52-cell loop and its home columns did not
// sit on the coloured yards. The track, the homes, the win and the score below are written for this board.
// The unrelated Rise Up page that shared that folder is not this game and is not shipped.
// You are red, bottom-left, against three opponents. A six leaves the yard and is rolled again.
// Landing on another colour outside a starred square sends it back to its yard. Home needs an exact roll.
// The game is silent and keeps nothing in the browser. A finished game reports one score: 1000 for your win,
// 100 for each of your tokens home, one point per step of a token still out, and 2 per capture (twenty count).
// A loss is that total without the 1000, so a win always ranks above a loss. The cap is 1440.
(function () {
  const TRACK = [
    [13, 6], [12, 6], [11, 6], [10, 6], [9, 6],
    [8, 5], [8, 4], [8, 3], [8, 2], [8, 1], [8, 0],
    [7, 0], [6, 0],
    [6, 1], [6, 2], [6, 3], [6, 4], [6, 5],
    [5, 6], [4, 6], [3, 6], [2, 6], [1, 6], [0, 6],
    [0, 7], [0, 8],
    [1, 8], [2, 8], [3, 8], [4, 8], [5, 8],
    [6, 9], [6, 10], [6, 11], [6, 12], [6, 13], [6, 14],
    [7, 14], [8, 14],
    [8, 13], [8, 12], [8, 11], [8, 10], [8, 9],
    [9, 8], [10, 8], [11, 8], [12, 8], [13, 8], [14, 8],
    [14, 7], [14, 6],
  ];
  const START = [0, 13, 26, 39];
  const HOME = [
    [[13, 7], [12, 7], [11, 7], [10, 7], [9, 7]],
    [[7, 1], [7, 2], [7, 3], [7, 4], [7, 5]],
    [[1, 7], [2, 7], [3, 7], [4, 7], [5, 7]],
    [[7, 13], [7, 12], [7, 11], [7, 10], [7, 9]],
  ];
  const FINISH = [[8, 7], [7, 6], [6, 7], [7, 8]];
  const YARD = [
    [[11, 1], [11, 3], [13, 1], [13, 3]],
    [[1, 1], [1, 3], [3, 1], [3, 3]],
    [[1, 11], [1, 13], [3, 11], [3, 13]],
    [[11, 11], [11, 13], [13, 11], [13, 13]],
  ];
  const QUAD = [
    { r0: 9, r1: 14, c0: 0, c1: 5 },
    { r0: 0, r1: 5, c0: 0, c1: 5 },
    { r0: 0, r1: 5, c0: 9, c1: 14 },
    { r0: 9, r1: 14, c0: 9, c1: 14 },
  ];
  const SAFE = new Set([0, 8, 13, 21, 26, 34, 39, 47]);
  const PLAYERS = [
    { name: "You", ai: false },
    { name: "Green", ai: true },
    { name: "Yellow", ai: true },
    { name: "Blue", ai: true },
  ];
  const FINAL = 57;
  const WIN_BONUS = 1000;
  const HOME_POINTS = 100;
  const CAPTURE_POINTS = 2;
  const CAPTURES_COUNTED = 20;
  const SCORE_CAP = WIN_BONUS + HOME_POINTS * 4 + CAPTURE_POINTS * CAPTURES_COUNTED;

  const board = document.getElementById("board");
  const statusEl = document.getElementById("status");
  const scoreEl = document.getElementById("scoreline");
  const diceEl = document.getElementById("dice");
  const rollBtn = document.getElementById("rollBtn");
  const resultEl = document.getElementById("result");
  const resultTitle = document.getElementById("resultTitle");
  const resultText = document.getElementById("resultText");

  const queue = [];
  const events = [];
  let moveMs = 70;
  const state = {
    tokens: fresh(),
    captures: [0, 0, 0, 0],
    turn: 0,
    phase: "roll",
    dice: 0,
    selectable: [],
    gen: 1,
    winner: -1,
    sent: false,
    score: 0,
  };

  function fresh() {
    return [0, 1, 2, 3].map(function () { return [-1, -1, -1, -1]; });
  }

  function king(a, b) {
    return Math.max(Math.abs(a[0] - b[0]), Math.abs(a[1] - b[1]));
  }

  function absIndex(p, steps) {
    if (steps < 0 || steps > 51) return null;
    return (START[p] + steps) % 52;
  }

  function coord(p, steps, token) {
    if (steps < 0) return YARD[p][token];
    if (steps <= 51) return TRACK[absIndex(p, steps)];
    if (steps <= 56) return HOME[p][steps - 52];
    return FINISH[p];
  }

  function destination(steps, dice) {
    if (steps < 0) return dice === 6 ? 0 : null;
    const next = steps + dice;
    return next > FINAL ? null : next;
  }

  function legal(p, dice) {
    const out = [];
    for (let t = 0; t < 4; t++) {
      const to = destination(state.tokens[p][t], dice);
      if (to !== null) out.push({ t: t, to: to });
    }
    return out;
  }

  function wouldCapture(p, to) {
    if (to > 51) return false;
    const abs = absIndex(p, to);
    if (SAFE.has(abs)) return false;
    for (let op = 0; op < 4; op++) {
      if (op === p) continue;
      for (let ot = 0; ot < 4; ot++) {
        const steps = state.tokens[op][ot];
        if (steps >= 0 && steps <= 51 && absIndex(op, steps) === abs) return true;
      }
    }
    return false;
  }

  function rank(p, move) {
    const from = state.tokens[p][move.t];
    return [
      move.to === FINAL ? 1 : 0,
      wouldCapture(p, move.to) ? 1 : 0,
      from < 0 ? 1 : 0,
      move.to,
      -move.t,
    ];
  }

  function better(p, a, b) {
    const ra = rank(p, a), rb = rank(p, b);
    for (let i = 0; i < ra.length; i++) if (ra[i] !== rb[i]) return rb[i] - ra[i];
    return 0;
  }

  function scoreOf(p, won) {
    let s = 0;
    for (let t = 0; t < 4; t++) {
      const steps = state.tokens[p][t];
      if (steps >= FINAL) s += HOME_POINTS;
      else if (steps >= 0) s += steps + 1;
    }
    s += Math.min(state.captures[p], CAPTURES_COUNTED) * CAPTURE_POINTS;
    if (won) s += WIN_BONUS;
    return s;
  }

  function emit(name, detail) {
    events.push({ name: name, detail: detail });
    document.dispatchEvent(new CustomEvent(name, { detail: detail }));
  }

  function reportScore(won) {
    state.score = scoreOf(0, won);
    scoreEl.textContent = "Score: " + state.score;
    emit("ludo-score", state.score);
  }

  function takeDice() {
    if (queue.length) return queue.shift();
    return 1 + Math.floor(Math.random() * 6);
  }

  function delay(ms, gen) {
    if (!ms) return Promise.resolve(state.gen === gen);
    return new Promise(function (resolve) {
      setTimeout(function () { resolve(state.gen === gen); }, ms);
    });
  }

  function cellAt(r, c) {
    return document.querySelector('.cell[data-r="' + r + '"][data-c="' + c + '"]');
  }

  function render() {
    document.querySelectorAll(".token").forEach(function (el) { el.remove(); });
    const piles = {};
    const spots = [];
    for (let p = 0; p < 4; p++) {
      for (let t = 0; t < 4; t++) {
        const pos = coord(p, state.tokens[p][t], t);
        const key = pos[0] + "," + pos[1];
        if (!piles[key]) piles[key] = [];
        piles[key].push({ p: p, t: t });
        spots.push({ p: p, t: t, pos: pos, key: key });
      }
    }
    const hot = {};
    state.selectable.forEach(function (move) { hot[move.t] = true; });
    spots.forEach(function (spot) {
      const pile = piles[spot.key];
      const index = pile.findIndex(function (item) { return item.p === spot.p && item.t === spot.t; });
      const el = document.createElement("div");
      el.className = "token p" + spot.p + (spot.p === 0 && hot[spot.t] ? " hot" : "");
      el.dataset.p = String(spot.p);
      el.dataset.t = String(spot.t);
      const n = pile.length;
      const col = n === 1 ? 0 : index % 2;
      const row = n === 1 ? 0 : Math.floor(index / 2);
      el.style.left = (n === 1 ? 27 : 8 + col * 42) + "%";
      el.style.top = (n === 1 ? 27 : 8 + row * 42) + "%";
      if (spot.p === 0 && hot[spot.t]) el.addEventListener("click", function () { humanPick(spot.t); });
      const cell = cellAt(spot.pos[0], spot.pos[1]);
      if (cell) cell.appendChild(el);
    });
    const yours = state.turn === 0;
    if (state.phase === "over") statusEl.textContent = state.winner === 0 ? "You win" : PLAYERS[state.winner].name + " wins";
    else if (yours && state.phase === "pick") statusEl.textContent = "Pick a token — click, or 1 to 4";
    else if (yours && state.phase === "roll") statusEl.textContent = "Your turn — Space or Roll";
    else statusEl.textContent = PLAYERS[state.turn].name + "'s turn";
    diceEl.textContent = state.dice ? String(state.dice) : "–";
    rollBtn.disabled = !(yours && state.phase === "roll");
    scoreEl.textContent = "Score: " + state.score;
  }

  function capture(p, t) {
    const landed = state.tokens[p][t];
    if (landed > 51) return;
    const abs = absIndex(p, landed);
    if (SAFE.has(abs)) return;
    for (let op = 0; op < 4; op++) {
      if (op === p) continue;
      for (let ot = 0; ot < 4; ot++) {
        const other = state.tokens[op][ot];
        if (other >= 0 && other <= 51 && absIndex(op, other) === abs) {
          state.tokens[op][ot] = -1;
          state.captures[p] += 1;
        }
      }
    }
  }

  async function animate(p, t, dice, gen) {
    const from = state.tokens[p][t];
    const hops = from < 0 ? 1 : dice;
    for (let i = 1; i <= hops; i++) {
      if (state.gen !== gen) return false;
      state.tokens[p][t] = from < 0 ? 0 : from + i;
      render();
      if (!await delay(moveMs, gen)) return false;
    }
    if (state.gen !== gen) return false;
    capture(p, t);
    render();
    reportScore(false);
    return true;
  }

  function winner() {
    for (let p = 0; p < 4; p++) {
      if (state.tokens[p].every(function (steps) { return steps >= FINAL; })) return p;
    }
    return -1;
  }

  function finish(p) {
    state.phase = "over";
    state.winner = p;
    state.selectable = [];
    const won = p === 0;
    reportScore(won);
    if (!state.sent) {
      state.sent = true;
      emit("ludo-over", { score: state.score, result: won ? "win" : "loss" });
    }
    resultTitle.textContent = won ? "You win" : PLAYERS[p].name + " wins";
    resultText.textContent = "Score " + state.score + ".";
    resultEl.classList.remove("hidden");
    render();
  }

  async function advance(dice, gen) {
    if (state.gen !== gen || state.phase === "over") return;
    if (dice !== 6) state.turn = (state.turn + 1) % 4;
    await begin(gen);
  }

  async function begin(gen) {
    if (state.gen !== gen || state.phase === "over") return;
    const p = state.turn;
    if (!PLAYERS[p].ai) {
      state.phase = "roll";
      state.selectable = [];
      render();
      return;
    }
    state.phase = "busy";
    state.selectable = [];
    render();
    if (!await delay(moveMs, gen)) return;
    if (state.gen !== gen) return;
    const dice = takeDice();
    state.dice = dice;
    const options = legal(p, dice);
    render();
    if (!options.length) {
      if (!await delay(moveMs, gen)) return;
      if (state.gen !== gen) return;
      state.turn = (state.turn + 1) % 4;
      await begin(gen);
      return;
    }
    const choice = options.slice().sort(function (a, b) { return better(p, a, b); })[0];
    if (!await animate(p, choice.t, dice, gen)) return;
    const who = winner();
    if (who >= 0) { finish(who); return; }
    await advance(dice, gen);
  }

  async function humanRoll() {
    if (state.phase !== "roll" || state.turn !== 0) return;
    const gen = state.gen;
    state.phase = "busy";
    const dice = takeDice();
    state.dice = dice;
    const options = legal(0, dice);
    render();
    if (!options.length) {
      if (!await delay(moveMs, gen)) return;
      if (state.gen !== gen) return;
      state.turn = (state.turn + 1) % 4;
      await begin(gen);
      return;
    }
    if (state.gen !== gen) return;
    state.phase = "pick";
    state.selectable = options;
    render();
  }

  async function humanPick(t) {
    if (state.phase !== "pick" || state.turn !== 0) return;
    const move = state.selectable.find(function (item) { return item.t === t; });
    if (!move) return;
    const gen = state.gen;
    const dice = state.dice;
    state.phase = "busy";
    state.selectable = [];
    render();
    if (!await animate(0, t, dice, gen)) return;
    const who = winner();
    if (who >= 0) { finish(who); return; }
    await advance(dice, gen);
  }

  function newGame() {
    state.gen += 1;
    state.tokens = fresh();
    state.captures = [0, 0, 0, 0];
    state.turn = 0;
    state.phase = "roll";
    state.dice = 0;
    state.selectable = [];
    state.winner = -1;
    state.sent = false;
    state.score = 0;
    queue.length = 0;
    events.length = 0;
    resultEl.classList.add("hidden");
    begin(state.gen);
    // New Game and Play again leave that button focused, so the next Space would press it again.
    board.focus({ preventScroll: true });
  }

  function onKey(event) {
    const onButton = event.target && event.target.closest && event.target.closest("button");
    // Space and Enter stay with a focused button. A number still chooses a token.
    if (onButton && (event.key === " " || event.key === "Enter")) return;
    if (state.phase === "over" && (event.key === "Enter" || event.key === " ")) {
      event.preventDefault();
      newGame();
      return;
    }
    if (event.key === " " || event.key === "Enter") {
      if (state.phase === "roll") { event.preventDefault(); humanRoll(); }
      return;
    }
    if (state.phase === "pick" && event.key >= "1" && event.key <= "4") {
      const ordered = state.selectable.slice().sort(function (a, b) { return a.t - b.t; });
      const move = ordered[Number(event.key) - 1];
      if (move) { event.preventDefault(); humanPick(move.t); }
    }
  }

  function buildBoard() {
    const trackAt = {};
    TRACK.forEach(function (pos, index) { trackAt[pos[0] + "," + pos[1]] = index; });
    const homeAt = {};
    HOME.forEach(function (lane, p) { lane.forEach(function (pos) { homeAt[pos[0] + "," + pos[1]] = p; }); });
    for (let r = 0; r < 15; r++) {
      for (let c = 0; c < 15; c++) {
        const cell = document.createElement("div");
        cell.className = "cell";
        cell.dataset.r = String(r);
        cell.dataset.c = String(c);
        const key = r + "," + c;
        const yard = QUAD.findIndex(function (q) { return r >= q.r0 && r <= q.r1 && c >= q.c0 && c <= q.c1; });
        if (yard >= 0) {
          const rr = r - QUAD[yard].r0, cc = c - QUAD[yard].c0;
          const frame = rr === 0 || cc === 0 || rr === 5 || cc === 5;
          const block = rr >= 2 && rr <= 3 && cc >= 2 && cc <= 3;
          cell.classList.add(frame || block ? "yard-" + yard : "pocket");
        }
        else if (homeAt[key] !== undefined) cell.classList.add("home-" + homeAt[key]);
        else if (trackAt[key] !== undefined) {
          cell.classList.add("route");
          if (SAFE.has(trackAt[key])) cell.classList.add("safe");
        } else if (r >= 6 && r <= 8 && c >= 6 && c <= 8) {
          const finish = FINISH.findIndex(function (pos) { return pos[0] === r && pos[1] === c; });
          cell.classList.add(finish >= 0 ? "center-" + finish : "center");
        }
        board.appendChild(cell);
      }
    }
  }

  buildBoard();
  board.tabIndex = -1;
  rollBtn.addEventListener("click", function () { humanRoll(); });
  document.getElementById("newGameBtn").addEventListener("click", newGame);
  document.getElementById("againBtn").addEventListener("click", newGame);
  window.addEventListener("keydown", onKey);
  begin(state.gen);

  window.Ludo = {
    TRACK: TRACK,
    HOME: HOME,
    START: START,
    FINISH: FINISH,
    YARD: YARD,
    QUAD: QUAD,
    SAFE: SAFE,
    FINAL: FINAL,
    SCORE_CAP: SCORE_CAP,
    WIN_BONUS: WIN_BONUS,
    events: events,
    queue: function (nums) { nums.forEach(function (n) { queue.push(n); }); },
    place: function (p, t, steps) { state.tokens[p][t] = steps; render(); },
    setCaptures: function (n) { state.captures[0] = n; },
    setTurn: function (p) {
      state.turn = p;
      state.phase = PLAYERS[p].ai ? "busy" : "roll";
      state.selectable = [];
      render();
    },
    setDelay: function (ms) { moveMs = ms; },
    score: function (won) { return scoreOf(0, Boolean(won)); },
    roll: function () { return humanRoll(); },
    pick: function (t) { return humanPick(t); },
    runAI: function () { return begin(state.gen); },
    newGame: newGame,
    snapshot: function () {
      return {
        tokens: state.tokens.map(function (row) { return row.slice(); }),
        turn: state.turn,
        phase: state.phase,
        dice: state.dice,
        captures: state.captures.slice(),
        winner: state.winner,
        score: state.score,
        sent: state.sent,
      };
    },
  };
})();
