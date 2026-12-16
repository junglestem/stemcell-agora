// Grid and shapes adapted from Saurabh Singh's Hex Puzzle (MIT).
const canvas = document.getElementById("game");
const ctx = canvas.getContext("2d");
const scoreEl = document.getElementById("score");
const timeEl = document.getElementById("time");
const overlay = document.getElementById("overlay");
const play = document.getElementById("play");
const title = document.getElementById("title");
const message = document.getElementById("message");

const HEX_SIZE = 23;
const BOARD_RADIUS = 4;
const BOARD_CENTER = { x: 320, y: 222 };
const TRAY_SCALE = 0.72;
const COLORS = ["#22c55e", "#38bdf8", "#f97316", "#e879f9", "#facc15", "#fb7185", "#a78bfa"];
const ORIGIN = { x: 0, y: 0 };
const coordinates = k => k.split(",").map(Number);

let mechanics;
let tray = [];
let active = null;
let score = 0;
let deadline = 0;
let timerId = null;

function hexToPixel(q, r, center = BOARD_CENTER) {
  const x = center.x + HEX_SIZE * (Math.sqrt(3) * q + (Math.sqrt(3) / 2) * r);
  const y = center.y + HEX_SIZE * (1.5 * r);
  return { x, y };
}

function pixelToHex(x, y, center = BOARD_CENTER) {
  const px = (x - center.x) / HEX_SIZE;
  const py = (y - center.y) / HEX_SIZE;

  const q = (Math.sqrt(3) / 3) * px - (1 / 3) * py;
  const r = (2 / 3) * py;
  return roundAxial(q, r);
}

function roundAxial(q, r) {
  let x = q;
  let z = r;
  let y = -x - z;

  let rx = Math.round(x);
  let ry = Math.round(y);
  let rz = Math.round(z);

  const dx = Math.abs(rx - x);
  const dy = Math.abs(ry - y);
  const dz = Math.abs(rz - z);

  if (dx > dy && dx > dz) rx = -ry - rz;
  else if (dy > dz) ry = -rx - rz;
  else rz = -rx - ry;

  return { q: rx, r: rz };
}

const key = (q, r) => `${q},${r}`;

const board = new Map(); // key -> color|null
let linesQ = new Map();
let linesR = new Map();
let linesS = new Map();

function buildBoard() {
  board.clear();
  linesQ = new Map();
  linesR = new Map();
  linesS = new Map();

  for (let q = -BOARD_RADIUS; q <= BOARD_RADIUS; q++) {
    for (let r = -BOARD_RADIUS; r <= BOARD_RADIUS; r++) {
      if (Math.abs(q + r) <= BOARD_RADIUS) {
        const k = key(q, r);
        board.set(k, null);

        if (!linesQ.has(q)) linesQ.set(q, []);
        if (!linesR.has(r)) linesR.set(r, []);
        const s = q + r;
        if (!linesS.has(s)) linesS.set(s, []);

        linesQ.get(q).push(k);
        linesR.get(r).push(k);
        linesS.get(s).push(k);
      }
    }
  }
}
const SHAPES = [
  [[0, 0]],

  [[0, 0], [1, 0]],
  [[0, 0], [0, 1]],
  [[0, 0], [-1, 1]],

  [[0, 0], [1, 0], [0, 1]],
  [[0, 0], [-1, 0], [1, 0]],
  [[0, 0], [0, -1], [0, 1]],

  [[0, 0], [1, 0], [2, 0]],
  [[0, 0], [0, 1], [0, 2]],
  [[0, 0], [-1, 1], [-2, 2]],

  [[0, 0], [1, 0], [0, 1], [-1, 1]],
  [[0, 0], [1, 0], [0, 1], [0, 2]],
  [[0, 0], [-1, 0], [0, 1], [1, 0]],
];

function randomShape() {
  const blocks = SHAPES[Math.floor(Math.random() * SHAPES.length)];
  const color = COLORS[Math.floor(Math.random() * COLORS.length)];
  return { blocks, color };
}
function drawHex(x, y, size, fill) {
  ctx.beginPath();
  for (let i = 0; i < 6; i++) {
    const a = Math.PI / 3 * i + Math.PI / 6;
    const px = x + size * Math.cos(a);
    const py = y + size * Math.sin(a);
    if (i === 0) ctx.moveTo(px, py); else ctx.lineTo(px, py);
  }
  ctx.closePath();
  ctx.fillStyle = fill;
  ctx.fill();
  ctx.strokeStyle = "#020617";
  ctx.lineWidth = 2;
  ctx.stroke();
}

function newTray() {
  tray = [150, 320, 490].map(x => ({ ...randomShape(), x, y: 401 }));
}

function drawShape(shape, origin, scale) {
  for (const [q, r] of shape.blocks) {
    const p = hexToPixel(q, r, ORIGIN);
    drawHex(origin.x + p.x * scale, origin.y + p.y * scale, HEX_SIZE * scale - 1, shape.color);
  }
}

function render() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  for (const [k, color] of board) {
    const p = hexToPixel(...coordinates(k));
    drawHex(p.x, p.y, HEX_SIZE - 1, color || "#29394b");
  }
  for (const shape of tray) {
    if (shape !== active?.shape) drawShape(shape, shape, TRAY_SCALE);
  }
  if (active) drawShape(active.shape, active, 1);
}

function targetsFor(shape, q, r) {
  const targets = shape.blocks.map(([dq, dr]) => key(q + dq, r + dr));
  return targets.every(k => board.get(k) === null) ? targets : null;
}

function clearFullLines() {
  // Find every completed line before clearing their intersections.
  const full = [...linesQ.values(), ...linesR.values(), ...linesS.values()]
    .filter(line => line.every(k => board.get(k)));
  for (const line of full) {
    for (const k of line) board.set(k, null);
  }
  return full.length;
}

function anyMoveAvailable() {
  for (const k of board.keys()) {
    if (board.get(k) === null && tray.some(shape => targetsFor(shape, ...coordinates(k)))) return true;
  }
  return false;
}

function tryPlace(shape, x, y) {
  const { q, r } = pixelToHex(x, y);
  const targets = targetsFor(shape, q, r);
  if (!targets) return;

  for (const k of targets) board.set(k, shape.color);
  tray.splice(tray.indexOf(shape), 1);
  score += targets.length * mechanics.scorePerBlock + clearFullLines() * mechanics.scorePerLine;
  scoreEl.textContent = score;
  window.MentalBreak.score(score);
  if (!tray.length) newTray();

  if (score >= mechanics.target) endGame("win", "Target reached.");
  else if (!anyMoveAvailable()) endGame("loss", "No moves left.");
}

function canvasPoint(event) {
  const rect = canvas.getBoundingClientRect();
  return {
    x: (event.clientX - rect.left) * canvas.width / rect.width,
    y: (event.clientY - rect.top) * canvas.height / rect.height
  };
}

canvas.addEventListener("pointerdown", event => {
  if (!deadline || active || event.button !== 0) return;
  const point = canvasPoint(event);
  for (const shape of tray) {
    const cell = pixelToHex(
      shape.x + (point.x - shape.x) / TRAY_SCALE,
      shape.y + (point.y - shape.y) / TRAY_SCALE,
      shape
    );
    if (!shape.blocks.some(([q, r]) => q === cell.q && r === cell.r)) continue;
    const offset = hexToPixel(cell.q, cell.r, ORIGIN);
    active = { id: event.pointerId, shape, offset, x: point.x - offset.x, y: point.y - offset.y };
    canvas.setPointerCapture(event.pointerId);
    render();
    break;
  }
});

canvas.addEventListener("pointermove", event => {
  if (active?.id !== event.pointerId) return;
  const point = canvasPoint(event);
  active.x = point.x - active.offset.x;
  active.y = point.y - active.offset.y;
  render();
});

canvas.addEventListener("pointerup", event => {
  if (active?.id !== event.pointerId) return;
  const point = canvasPoint(event);
  const { shape, offset } = active;
  active = null;
  // A drop after the deadline cannot score even when the timer callback is late.
  if (updateTime()) tryPlace(shape, point.x - offset.x, point.y - offset.y);
  render();
});

function cancelDrag(event) {
  if (active?.id !== event.pointerId) return;
  active = null;
  render();
}

canvas.addEventListener("pointercancel", cancelDrag);
canvas.addEventListener("lostpointercapture", cancelDrag);

function updateTime() {
  const remaining = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
  timeEl.textContent = remaining;
  if (!remaining) endGame("loss", "Time is up.");
  return remaining > 0;
}

function endGame(result, reason) {
  if (!deadline) return;
  deadline = 0;
  clearInterval(timerId);
  active = null;
  title.textContent = result === "win" ? "You win!" : "Round over";
  message.textContent = `${reason} Final score: ${score}.`;
  play.textContent = "Play again";
  overlay.hidden = false;
  play.focus();
  window.MentalBreak.over(score, result);
  render();
}

play.addEventListener("click", () => {
  score = 0;
  scoreEl.textContent = score;
  buildBoard();
  newTray();
  overlay.hidden = true;
  deadline = performance.now() + mechanics.timeLimit * 1000;
  updateTime();
  timerId = setInterval(updateTime, 200);
  render();
});

fetch("config.json").then(response => {
  if (!response.ok) throw new Error("Config unavailable");
  return response.json();
}).then(config => {
  mechanics = config.mechanics;
  timeEl.textContent = mechanics.timeLimit;
  document.getElementById("target").textContent = mechanics.target;
  play.disabled = false;
  play.focus();
}).catch(() => {
  message.textContent = "Hex Puzzle could not load. Reopen the cartridge to try again.";
});
