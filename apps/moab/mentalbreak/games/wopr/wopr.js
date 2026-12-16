// Global Thermonuclear War (#333 easter egg): a scripted terminal gag, not a game. It greets, asks, takes whatever is typed or picked, plays out a few fixed beats and ends on its own.
// No third-party code, no network, no saves. Keys come from the page (bridge.js keeps the focus here); Escape is the monitor's (bridge.js).
(function () {
  "use strict";
  var term = document.getElementById("term");
  var fast = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;
  var GAMES = ["Chess", "Checkers", "Poker", "Fighter combat", "Global thermonuclear war"];
  var line = null, cursor = document.createElement("span");
  cursor.className = "cur";
  var wait = function (ms) { return new Promise(function (go) { setTimeout(go, fast ? Math.min(ms, 120) : ms); }); };

  function newLine() {
    line = document.createElement("div");
    term.appendChild(line);
    while (term.children.length > 40) term.removeChild(term.firstChild);
    return line;
  }
  function put(text) { var node = document.createTextNode(text); line.insertBefore(node, cursor.parentNode === line ? cursor : null); }
  async function type(text, pace) {
    newLine(); line.appendChild(cursor);
    for (var i = 0; i < text.length; i++) { put(text[i]); await wait(pace === undefined ? 34 : pace); }
  }
  async function say(text, pause, pace) { await type(text, pace); await wait(pause === undefined ? 700 : pause); cursor.remove(); }
  function key() {
    return new Promise(function (go) {
      function on(event) { if (event.key === "Escape" || event.ctrlKey || event.metaKey || event.altKey) return; event.preventDefault(); window.removeEventListener("keydown", on); go(event); }
      window.addEventListener("keydown", on);
    });
  }

  // The prompt: type anything, or move through the list with the arrows; Enter takes it. Whatever it is, the script carries on.
  async function ask() {
    var typed = "", pick = -1;
    newLine();
    GAMES.forEach(function (name, i) { var row = document.createElement("div"); row.className = "dim"; row.textContent = (i + 1) + ". " + name; term.appendChild(row); });
    newLine();
    var rows = Array.prototype.slice.call(term.children, -GAMES.length - 1, -1);
    function draw() {
      rows.forEach(function (row, i) { row.className = i === pick && !typed ? "pick" : "dim"; });
      line.textContent = "> " + typed; line.appendChild(cursor);
    }
    draw();
    for (;;) {
      var event = await key();
      if (event.key === "Enter") break;
      if (event.key === "Backspace") typed = typed.slice(0, -1);
      else if (event.key === "ArrowDown") { pick = (pick + 1) % GAMES.length; typed = ""; }
      else if (event.key === "ArrowUp") { pick = (pick + GAMES.length - 1) % GAMES.length; typed = ""; }
      else if (event.key.length === 1 && typed.length < 48) typed += event.key;
      draw();
    }
    cursor.remove();
    await wait(500);
    return typed || (pick >= 0 ? GAMES[pick] : "");
  }

  async function bar(label, steps) {
    newLine(); line.appendChild(cursor);
    for (var i = 0; i <= steps; i++) {
      line.textContent = label + " [" + "#".repeat(i) + ".".repeat(steps - i) + "]"; line.appendChild(cursor);
      await wait(150);
    }
    cursor.remove(); await wait(450);
  }

  (async function run() {
    await wait(500);
    await say("Greetings.", 900);
    await say("Shall we play a game?", 700);
    await ask();
    await say("Acknowledged. Loading global thermonuclear war.", 800);
    await say("Sides: both.", 500);
    await bar("Targeting", 20);
    await bar("Launch sequence", 20);
    for (var round = 1; round <= 5; round++) { await say("Simulating game " + (round * 2000) + " of 10000. Winner: none.", 220, 12); }
    await wait(500);
    await say("A strange game.", 1300);
    await say("The only winning move is not to play.", 1900);
    await say("How about a nice game of chess?", 600);
    newLine(); line.appendChild(cursor);
    await key();
    cursor.remove();
    await say("Alas, the chess board is a prop. Escape turns the TV off.", 0);
    newLine(); line.appendChild(cursor);
  })();
})();
