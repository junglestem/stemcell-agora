// Chess, "Vs Player" (#370): the networked mode's screens and its conversation with the server. Written for this repository (the rest of the cartridge is vendored; see chess.js).
//
// The server (apps/shell/chessnet.py) holds every networked game as a move list and decides everything: whose turn it is, whether a move is legal, when the game ends and who won.
// This page shows what the server says and sends the player's own moves. There is no push channel: an open lobby or board asks again every POLL_MS (the kiosk's idiom) and draws
// what is new; an opponent's move arrives on the board with a short flash. Players are shown as tags (initials today), never names: the server only ever sends tags.
// The calls are the monitor page's own origin, with the visitor's own session; without a signed-in account (the public board) the server answers 403 and this page says so.
(function () {
  "use strict";

  const POLL_MS = 5000;
  const BASE = "/mentalbreak/chess/";
  const $ = (id) => document.getElementById(id);
  const modeScreen = $("modeScreen"), gameScreen = $("gameScreen"), netScreen = $("netScreen"), overlay = $("netOver");
  const chess = globalThis.MoabChess;
  if (!chess || !netScreen) return;

  let where = "none";  // "lobby" | "game"
  let current = null;  // the game on the board, as the server last said
  let busy = false;  // a move of ours is on its way to the server
  let timer = null;
  let resignArmed = null;

  // ---- the server ------------------------------------------------------------------------------------------------------------------------------------------------------------
  function csrf() {
    try {
      const meta = window.parent.document.querySelector('meta[name="csrf-token"]');  // the monitor's page, the same origin
      if (meta && meta.content) return meta.content;
    } catch (e) { /* standing alone */ }
    const found = document.cookie.match(/(?:^|;\s*)csrftoken=([^;]+)/);
    return found ? decodeURIComponent(found[1]) : "";
  }

  async function call(path, body) {
    const post = body !== undefined;
    let response;
    try {
      response = await fetch(BASE + path, {
        method: post ? "POST" : "GET", credentials: "same-origin", cache: "no-store",
        headers: post ? { "Content-Type": "application/json", "X-CSRFToken": csrf() } : {}, body: post ? JSON.stringify(body) : undefined,
      });
    } catch (e) { return { ok: false, status: 0, data: { error: "The server could not be reached." } }; }
    const data = await response.json().catch(() => ({}));
    return { ok: response.ok, status: response.status, data };
  }

  // ---- small helpers -------------------------------------------------------------------------------------------------------------------------------------------------------
  function el(tag, text, className) {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  }
  function button(text, onClick, className) {
    const node = el("button", text, className || "btn btn-ghost");
    node.type = "button";
    node.addEventListener("click", onClick);
    return node;
  }
  const sideName = (c) => (c === "w" ? "White" : "Black");
  function fill(list, box, items, build) {
    list.textContent = "";
    items.forEach((item) => list.appendChild(build(item)));
    box.classList.toggle("hidden", items.length === 0);
  }
  function row(label, ...actions) {
    const li = el("li", undefined, "net-row");
    li.appendChild(el("span", label, "net-row-text"));
    actions.forEach((a) => li.appendChild(a));
    return li;
  }

  function stop() { clearInterval(timer); timer = null; }
  function start() {
    stop();
    timer = setInterval(() => { if (document.visibilityState !== "hidden") tick(); }, POLL_MS);
  }
  document.addEventListener("visibilitychange", () => { if (document.visibilityState !== "hidden") tick(); });
  function tick() {
    if (where === "lobby") refreshLobby();
    else if (where === "game" && current && !busy) refreshGame();
  }

  // ---- the lobby -------------------------------------------------------------------------------------------------------------------------------------------------------------
  function showLobby() {
    where = "lobby";
    current = null;
    chess.close();
    modeScreen.classList.add("hidden");
    gameScreen.classList.add("hidden");
    gameScreen.classList.remove("is-net");
    overlay.classList.add("hidden");
    netScreen.classList.remove("hidden");
    $("netNote").textContent = "";
    refreshLobby();
    start();
  }
  function leaveToModes() {
    stop();
    where = "none";
    netScreen.classList.add("hidden");
    modeScreen.classList.remove("hidden");
  }

  async function refreshLobby() {
    const result = await call("lobby");
    if (where !== "lobby") return;
    if (result.status === 403) {
      $("netBody").classList.add("hidden");
      $("netNote").textContent = "Sign in with your own account to play other people. The public board cannot play networked games.";
      stop();
      return;
    }
    if (!result.ok) { $("netNote").textContent = result.data.error || "The lobby could not be loaded."; return; }
    drawLobby(result.data);
  }

  let playerKey = "";
  function drawLobby(lobby) {
    $("netNote").textContent = "";
    $("netBody").classList.remove("hidden");
    const r = lobby.you.record;
    $("netYou").textContent = `You are ${lobby.you.tag}. Won ${r.win}, lost ${r.loss}, drawn ${r.draw}.`;
    fill($("netIncoming"), $("netIncomingBox"), lobby.incoming, (g) => row(`${g.opponent} challenges you (you play ${sideName(g.you)})`,
      button("Accept", () => answer(g.id, "accept"), "btn"), button("Decline", () => answer(g.id, "decline"))));
    fill($("netGames"), $("netGamesBox"), lobby.games, (g) => row(`${g.opponent}: you are ${sideName(g.you)}, ${g.draw_offer === "them" ? "draw offered" : g.your_turn ? "your move" : "their move"}`,
      button("Play", () => openGame(g.id), g.your_turn ? "btn" : "btn btn-ghost")));
    fill($("netOutgoing"), $("netOutgoingBox"), lobby.outgoing, (g) => row(`${g.opponent} (you play ${sideName(g.you)})`, button("Withdraw", () => answer(g.id, "decline"))));
    fill($("netFinished"), $("netFinishedBox"), lobby.finished, (g) => row(`${{ win: "Won", loss: "Lost", draw: "Drew" }[g.outcome]} against ${g.opponent}`, button("View", () => openGame(g.id))));
    const key = lobby.players.map((p) => p.id + p.tag).join("|");
    if (key !== playerKey) {  // the form is only redrawn when the people change, so a half-made choice survives a refresh
      playerKey = key;
      const select = $("netPlayer"), chosen = select.value;
      select.textContent = "";
      if (!lobby.players.length) select.appendChild(el("option", "No one else is here yet"));
      lobby.players.forEach((p) => { const o = el("option", p.tag); o.value = p.id; select.appendChild(o); });
      if (chosen) select.value = chosen;
    }
    $("netSendBtn").disabled = !lobby.players.length;
  }

  async function answer(id, what) {
    const result = await call(`games/${id}/${what}`, {});
    if (!result.ok) $("netNote").textContent = result.data.error || "That did not work.";
    if (result.ok && what === "accept") { openGame(id); return; }
    refreshLobby();
  }

  async function challenge() {
    const result = await call("challenge", { opponent: $("netPlayer").value, color: $("netColor").value });
    $("netNote").textContent = result.ok ? "Challenge sent." : result.data.error || "That did not work.";
    refreshLobby();
  }

  // ---- a game ---------------------------------------------------------------------------------------------------------------------------------------------------------------
  async function openGame(id) {
    const result = await call(`games/${id}`);
    if (!result.ok) { $("netNote").textContent = result.data.error || "That game could not be opened."; return; }
    where = "game";
    current = result.data;
    busy = false;
    netScreen.classList.add("hidden");
    gameScreen.classList.add("is-net");
    $("netMsg").textContent = "";
    chess.open(current.moves, current.you);
    drawGame();
    start();
  }

  async function refreshGame() {
    const result = await call(`games/${current.id}`);
    if (where !== "game" || busy || !current) return;
    if (!result.ok) { $("netMsg").textContent = result.data.error || ""; return; }
    if (result.data.id !== current.id) return;
    apply(result.data);
  }

  function apply(game) {
    current = game;
    chess.sync(game.moves);
    drawGame();
  }

  function overText(game) {
    if (game.state === "abandoned") return ["Abandoned", "Nobody moved for seven days. The game is closed with no result."];
    const how = { checkmate: "Checkmate.", stalemate: "Stalemate.", agreement: "Draw by agreement.", resignation: game.outcome === "win" ? `${game.opponent} resigned.` : "You resigned." }[game.reason] || "";
    return [{ win: "You won", loss: "You lost", draw: "Drawn game" }[game.outcome] || "Game over", how];
  }

  function drawGame() {
    const g = current, mine = g.you;
    $("netWho").textContent = `You (${sideName(mine)}) against ${g.opponent}`;
    const over = g.state !== "active";
    const label = $("turnLabel");
    if (over) label.textContent = overText(g)[0];
    else if (g.your_turn) label.textContent = chess.state().check ? "Your move: you are in check!" : "Your move";
    else label.textContent = `${g.opponent} to move`;
    $("netDrawPrompt").classList.toggle("hidden", over || g.draw_offer !== "them");
    const offer = $("netDrawBtn");
    offer.classList.toggle("hidden", g.draw_offer === "them");
    offer.disabled = over || g.draw_offer === "you";
    offer.textContent = g.draw_offer === "you" ? "Draw offered" : "Offer draw";
    $("netResignBtn").disabled = over;
    if (over) {
      const [title, message] = overText(g);
      $("netOverTitle").textContent = title;
      $("netOverMessage").textContent = message;
      overlay.classList.remove("hidden");
    } else overlay.classList.add("hidden");
  }

  async function submit(text) {
    busy = true;
    const ply = current.moves.length;
    const result = await call(`games/${current.id}/move`, { move: text, ply });
    if (where !== "game" || !current) { busy = false; return; }
    if (result.ok) {
      busy = false;
      apply(result.data);
      return;
    }
    $("netMsg").textContent = result.data.error || "That move was not accepted.";  // out of turn, out of sequence or illegal: the server's game is the one that counts
    const again = await call(`games/${current.id}`);
    busy = false;
    if (again.ok) { current = again.data; chess.reload(again.data.moves); drawGame(); }
  }

  async function post(what, body) {
    const result = await call(`games/${current.id}/${what}`, body || {});
    $("netMsg").textContent = result.ok ? "" : result.data.error || "That did not work.";
    if (result.ok) apply(result.data); else refreshGame();
  }

  chess.hook({ canMove: () => Boolean(current && where === "game" && current.state === "active" && current.your_turn && !busy), color: () => current.you, onMove: submit });

  $("vsPlayerBtn").addEventListener("click", showLobby);
  $("netBackBtn").addEventListener("click", leaveToModes);
  $("netSendBtn").addEventListener("click", challenge);
  $("netGamesBtn").addEventListener("click", showLobby);
  $("netOverBtn").addEventListener("click", showLobby);
  $("netDrawBtn").addEventListener("click", () => post("draw", { action: "offer" }));
  $("netDrawYes").addEventListener("click", () => post("draw", { action: "accept" }));
  $("netDrawNo").addEventListener("click", () => post("draw", { action: "decline" }));
  $("netResignBtn").addEventListener("click", () => {  // a browser dialog is not used on the monitor: the button asks once more
    const button = $("netResignBtn");
    if (!resignArmed) {
      button.textContent = "Really resign?";
      resignArmed = setTimeout(() => { resignArmed = null; button.textContent = "Resign"; }, 4000);
      return;
    }
    clearTimeout(resignArmed);
    resignArmed = null;
    button.textContent = "Resign";
    post("resign");
  });
})();
