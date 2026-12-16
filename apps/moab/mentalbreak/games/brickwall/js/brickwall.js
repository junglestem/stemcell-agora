// Brick Wall: from he-is-talha/html-css-javascript-games, 18-Breakout-Game (MIT, Copyright (c) 2024 Talha Bin Yousaf). Changed for the Mental Break monitor (#352):
// the page chrome, rules panel, Google Fonts and remote favicon are gone (the monitor's plate carries the controls); the colours are set here, not in a stylesheet; the ball waits
// for the first key or mouse move; the mouse steers the paddle too; the wall refills when it is cleared (upstream refilled on a score of 81 against 45 bricks, so a cleared wall stayed
// empty); every score change is announced to the page as a "brickwall:score" event.
const canvas = document.getElementById("canvas");
const ctx = canvas.getContext("2d");
const W = 800, H = 600;
canvas.width = W;
canvas.height = H;
const BACKDROP = "#0d1224", PADDLE = "#86a8e7", BALL = "#fdf3d6", TEXT = "#fdf3d6";
const BAND = ["#d9403a", "#e8812a", "#f2c94c", "#4fb25a", "#4a8fd8"];  // one colour per row, top to bottom
let score = 0;
let waiting = true;  // the ball holds until the player moves
const brickColumnCount = 9;
const brickRowCount = 5;

const ball = { x: W / 2, y: H / 2, size: 10, speed: 4, dx: 4, dy: -4 };
const paddle = { x: W / 2 - 40, y: H - 20, w: 80, h: 10, speed: 8, dx: 0 };
const brickInfo = { w: 70, h: 20, padding: 10, offsetX: 45, offsetY: 60, visible: true };

const bricks = [];
for (let i = 0; i < brickColumnCount; i++) {
  bricks[i] = [];
  for (let j = 0; j < brickRowCount; j++) {
    const x = i * (brickInfo.w + brickInfo.padding) + brickInfo.offsetX;
    const y = j * (brickInfo.h + brickInfo.padding) + brickInfo.offsetY;
    bricks[i][j] = { x, y, ...brickInfo };
  }
}

function announce() {
  document.dispatchEvent(new CustomEvent("brickwall:score", { detail: score }));
}

function drawBall() {
  ctx.beginPath();
  ctx.arc(ball.x, ball.y, ball.size, 0, Math.PI * 2);
  ctx.fillStyle = BALL;
  ctx.fill();
  ctx.closePath();
}

function drawPaddle() {
  ctx.fillStyle = PADDLE;
  ctx.fillRect(paddle.x, paddle.y, paddle.w, paddle.h);
}

function drawText() {
  ctx.fillStyle = TEXT;
  ctx.font = '20px "Courier New", ui-monospace, monospace';
  ctx.textAlign = "right";
  ctx.fillText(`Score: ${score}`, W - 20, 30);
  if (waiting) {
    ctx.textAlign = "center";
    ctx.fillText("Move the paddle (arrows or mouse) to serve", W / 2, H / 2 + 60);
  }
}

function drawBricks() {
  bricks.forEach((column) => {
    column.forEach((brick, row) => {
      if (!brick.visible) return;
      ctx.fillStyle = BAND[row % BAND.length];
      ctx.fillRect(brick.x, brick.y, brick.w, brick.h);
    });
  });
}

function draw() {
  ctx.fillStyle = BACKDROP;
  ctx.fillRect(0, 0, W, H);
  drawBall();
  drawPaddle();
  drawText();
  drawBricks();
}

function movePaddle() {
  paddle.x += paddle.dx;
  clampPaddle();
}

function clampPaddle() {
  if (paddle.x + paddle.w > W) paddle.x = W - paddle.w;
  if (paddle.x < 0) paddle.x = 0;
}

function moveBall() {
  if (waiting) return;
  ball.x += ball.dx;
  ball.y += ball.dy;
  // walls: right and left, top and bottom
  if (ball.x + ball.size > W || ball.x - ball.size < 0) ball.dx *= -1;
  if (ball.y + ball.size > H || ball.y - ball.size < 0) ball.dy *= -1;
  // paddle
  if (ball.x - ball.size > paddle.x && ball.x + ball.size < paddle.x + paddle.w && ball.y + ball.size > paddle.y) {
    ball.dy = -ball.speed;
  }
  // bricks
  bricks.forEach((column) => {
    column.forEach((brick) => {
      if (
        brick.visible &&
        ball.x - ball.size > brick.x &&
        ball.x + ball.size < brick.x + brick.w &&
        ball.y + ball.size > brick.y &&
        ball.y - ball.size < brick.y + brick.h
      ) {
        ball.dy *= -1;
        brick.visible = false;
        increaseScore();
      }
    });
  });
  // a miss: the score and the wall start over
  if (ball.y + ball.size > H) {
    document.dispatchEvent(new CustomEvent("brickwall:over", { detail: score }));  // Mental Break (#363): a miss ends the game
    showAllBricks();
    score = 0;
    announce();
  }
}

function increaseScore() {
  score++;
  announce();
  if (bricks.every((column) => column.every((brick) => !brick.visible))) showAllBricks();  // the wall is cleared: build it again
}

function showAllBricks() {
  bricks.forEach((column) => column.forEach((brick) => (brick.visible = true)));
}

const LEFT = ["Left", "ArrowLeft"], RIGHT = ["Right", "ArrowRight"];

function keyDown(e) {
  if (RIGHT.includes(e.key)) paddle.dx = paddle.speed;
  else if (LEFT.includes(e.key)) paddle.dx = -paddle.speed;
  else return;
  e.preventDefault();
  waiting = false;
}

function keyUp(e) {
  if (RIGHT.includes(e.key) || LEFT.includes(e.key)) paddle.dx = 0;
}

// The canvas is drawn to fit its box with its own proportions (object-fit: contain): map the pointer through the same fit.
function mouseMove(e) {
  const box = canvas.getBoundingClientRect();
  const scale = Math.min(box.width / W, box.height / H);
  if (!(scale > 0)) return;
  const x = (e.clientX - box.left - (box.width - W * scale) / 2) / scale;
  paddle.x = x - paddle.w / 2;
  clampPaddle();
  waiting = false;
}

function update() {
  movePaddle();
  moveBall();
  draw();
  requestAnimationFrame(update);
}

document.addEventListener("keydown", keyDown);
document.addEventListener("keyup", keyUp);
document.addEventListener("mousemove", mouseMove);

update();
