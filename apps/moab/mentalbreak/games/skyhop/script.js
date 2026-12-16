// Sky Hop, from he-is-talha/html-css-javascript-games (04-Doodle-Jump-Game, MIT, Copyright (c) 2024 Talha Bin Yousaf). Changed for the Mental Break monitor (see ../../NOTICE.md):
//   - the best score's localStorage key is namespaced ("moab-mb-skyhop-high-score"; the page is same-origin with the board, which shares its storage) and storage is optional;
//   - Space or Enter starts and replays (no mouse needed), P pauses, and the held keys are let go when the window loses focus;
//   - the physics run on a fixed 60 Hz step, so the game plays the same on a 144 Hz screen (upstream stepped once per animation frame);
//   - the canvas is drawn at whole multiples of 480 x 600 for the size it is shown at, and the on-screen arrow buttons are gone;
//   - platforms are placed within the sideways reach of the one below (the upstream drew each at a random spot across the field, which could leave a climb that cannot be made);
//   - every new score goes to the monitor through a page event (index.html).
(function () {
  "use strict";

  const canvas = document.getElementById("gameCanvas");
  const ctx = canvas.getContext("2d");
  if (!ctx.roundRect) {
    ctx.roundRect = function (x, y, w, h, r) {
      r = Math.min(r, w / 2, h / 2);
      this.beginPath();
      this.moveTo(x + r, y);
      this.lineTo(x + w - r, y);
      this.quadraticCurveTo(x + w, y, x + w, y + r);
      this.lineTo(x + w, y + h - r);
      this.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
      this.lineTo(x + r, y + h);
      this.quadraticCurveTo(x, y + h, x, y + h - r);
      this.lineTo(x, y + r);
      this.quadraticCurveTo(x, y, x + r, y);
    };
  }
  const scoreEl = document.getElementById("scoreEl");
  const highScoreEl = document.getElementById("highScoreEl");
  const startOverlay = document.getElementById("startOverlay");
  const pauseOverlay = document.getElementById("pauseOverlay");
  const gameOverOverlay = document.getElementById("gameOverOverlay");
  const startBtn = document.getElementById("startBtn");
  const restartBtn = document.getElementById("restartBtn");
  const finalScoreEl = document.getElementById("finalScoreEl");

  const CANVAS_WIDTH = 480;
  const CANVAS_HEIGHT = 600;
  const GRAVITY = 0.45;
  const JUMP_FORCE = -12;
  const MOVE_SPEED = 5;
  const PLATFORM_MIN_WIDTH = 60;
  const PLATFORM_MAX_WIDTH = 120;
  const PLATFORM_HEIGHT = 14;
  const PLATFORM_GAP_MIN = 50;
  const PLATFORM_GAP_MAX = 120;
  const PLAYER_WIDTH = 36;
  const PLAYER_HEIGHT = 40;
  const CAMERA_LEAD = 0.4;
  const REACH_SHARE = 0.65;  // of the sideways travel a jump allows, what a new platform may ask for
  const STEP_MS = 1000 / 60;
  const HIGH_SCORE_KEY = "moab-mb-skyhop-high-score";

  let animationId = null;
  let player = null;
  let platforms = [];
  let frontier = null;  // the highest platform made so far, whether or not it is still on the field
  let cameraY = 0;
  let startCameraY = 0;
  let score = 0;
  let highScore = 0;
  try { highScore = parseInt(localStorage.getItem(HIGH_SCORE_KEY) || "0", 10) || 0; } catch (e) { /* no storage: the best lasts for this page */ }
  let gameRunning = false;
  let paused = false;
  let keys = { left: false, right: false };
  let time = 0;
  let lastFrame = null;
  let owed = 0;

  // The bitmap is 480 x 600 times a whole number, picked for the size it is shown at (and the screen's pixel ratio), always in the playfield's own proportions.
  function fitCanvas() {
    const shown = canvas.getBoundingClientRect().width || CANVAS_WIDTH;
    const k = Math.max(1, Math.min(3, Math.ceil((shown * (window.devicePixelRatio || 1)) / CANVAS_WIDTH)));
    canvas.width = CANVAS_WIDTH * k;
    canvas.height = CANVAS_HEIGHT * k;
    ctx.setTransform(k, 0, 0, k, 0, 0);
    if (player) render();
  }

  function createPlatform(x, y, width, type, moveRange, moveDir) {
    return {
      x,
      y,
      width,
      height: PLATFORM_HEIGHT,
      type: type || "normal",
      moveDir: type === "moving" ? moveDir : 0,
      moveRange: type === "moving" ? moveRange : 0,
      startX: x,
    };
  }

  // How many 1/60 s ticks a jump from a platform's top stays inside the landing window of one `gap` px higher (step() lands a falling player whose feet are 2 px above to 12 px below that top). The player moves MOVE_SPEED a tick, so this bounds the sideways travel of one jump.
  function airTicks(gap) {
    let vy = JUMP_FORCE;
    let feet = -1;  // the feet's height over the platform jumped from, upward negative (step() leaves the player 1 px above the top)
    let last = 0;
    for (let n = 1; n < 400; n++) {
      vy += GRAVITY;
      feet += vy;
      if (vy >= 0 && feet > -gap + 12) break;  // fell past the window
      if (vy >= 0 && feet >= -gap - 2) last = n;
    }
    return last;
  }

  // The left edges a platform can be drawn at: [lowest, highest]. A moving one sweeps startX +- moveRange (kept on the screen).
  function sweep(startX, width, type, moveRange) {
    if (type !== "moving") return [startX, startX];
    return [Math.max(0, startX - moveRange), Math.min(CANVAS_WIDTH - width, startX + moveRange)];
  }

  // The sideways travel a jump between two platforms needs in the worst case of where moving ones are: from the far edge of the one to just inside the other, less the player's own width.
  function travelNeeded(a, aWidth, b, bWidth) {
    return Math.max(0, b[1] - (a[0] + aWidth) - PLAYER_WIDTH, a[1] - (b[0] + bWidth) - PLAYER_WIDTH);
  }

  // The next platform up from `prev`: a random gap, width and type, then a left edge picked among the ones a jump from `prev` can reach (using REACH_SHARE of the travel one jump allows, so the route is a comfortable one, not a pixel-perfect one). Every platform
  // can be jumped to from the one before it, so there is always a way up. A break platform is still a step: it holds for the landing and goes after it. `rand` is Math.random's shape (a test passes a scripted one).
  function nextPlatform(prev, rand, breakShare, movingShare) {
    const gap = PLATFORM_GAP_MIN + rand() * (PLATFORM_GAP_MAX - PLATFORM_GAP_MIN);
    const width = PLATFORM_MIN_WIDTH + rand() * (PLATFORM_MAX_WIDTH - PLATFORM_MIN_WIDTH);
    const roll = rand();
    let type = "normal";
    if (roll < breakShare) type = "break";
    else if (roll < movingShare) type = "moving";
    let moveRange = 0;
    let moveDir = 0;
    if (type === "moving") {
      moveRange = 40 + rand() * 40;
      moveDir = rand() > 0.5 ? 1 : -1;
    }
    const fraction = rand();
    const budget = REACH_SHARE * MOVE_SPEED * airTicks(gap);
    const from = sweep(prev.startX, prev.width, prev.type, prev.moveRange);
    const y = prev.y - gap;
    for (let pass = 0; pass < 2; pass++) {
      const reachable = [];
      for (let x = 0; x <= CANVAS_WIDTH - width; x++) {
        if (travelNeeded(from, prev.width, sweep(x, width, type, moveRange), width) <= budget) reachable.push(x);
      }
      if (reachable.length) {
        return createPlatform(reachable[Math.min(reachable.length - 1, Math.floor(fraction * reachable.length))], y, width, type, moveRange, moveDir);
      }
      type = "normal";  // a wide sweep can leave no reachable spot; a still platform over the last one always has one
    }
    return createPlatform(Math.max(0, Math.min(CANVAS_WIDTH - width, prev.startX + (prev.width - width) / 2)), y, width, "normal", 0, 0);
  }

  function initPlatforms() {
    platforms = [];
    const width = PLATFORM_MIN_WIDTH + Math.random() * (PLATFORM_MAX_WIDTH - PLATFORM_MIN_WIDTH);
    platforms.push(createPlatform((CANVAS_WIDTH - width) / 2, CANVAS_HEIGHT - 80, width, "normal", 0, 0));
    for (let i = 1; i < 10; i++) platforms.push(nextPlatform(platforms[i - 1], Math.random, 0.15, 0.35));
    frontier = platforms[platforms.length - 1];
  }

  function addPlatformsAbove(topY) {
    while (frontier.y > topY - CANVAS_HEIGHT - 200) {
      frontier = nextPlatform(frontier, Math.random, 0.12, 0.32);
      platforms.push(frontier);
    }
  }

  function resetGame() {
    cameraY = 0;
    score = 0;
    time = 0;
    paused = false;
    keys.left = false;
    keys.right = false;
    initPlatforms();
    const firstPlatform = platforms[0];
    player = {
      x: (CANVAS_WIDTH - PLAYER_WIDTH) / 2,
      y: firstPlatform.y - PLAYER_HEIGHT - 2,
      vx: 0,
      vy: 0,
      width: PLAYER_WIDTH,
      height: PLAYER_HEIGHT,
    };
    startCameraY = player.y - CANVAS_HEIGHT * CAMERA_LEAD;
    gameRunning = true;
    scoreEl.textContent = "0";
    highScoreEl.textContent = highScore;
  }

  function drawPlayer() {
    const x = player.x;
    const y = player.y - cameraY;
    if (y < -PLAYER_HEIGHT - 20 || y > CANVAS_HEIGHT + 20) return;

    ctx.save();
    ctx.translate(x + PLAYER_WIDTH / 2, y + PLAYER_HEIGHT / 2);
    if (keys.left) ctx.scale(-1, 1);
    ctx.translate(-(x + PLAYER_WIDTH / 2), -(y + PLAYER_HEIGHT / 2));

    ctx.fillStyle = "#2d3436";
    ctx.beginPath();
    ctx.roundRect(x, y, PLAYER_WIDTH, PLAYER_HEIGHT, 8);
    ctx.fill();

    ctx.fillStyle = "#fff";
    ctx.beginPath();
    ctx.arc(x + 12, y + 14, 6, 0, Math.PI * 2);
    ctx.arc(x + PLAYER_WIDTH - 12, y + 14, 6, 0, Math.PI * 2);
    ctx.fill();

    ctx.fillStyle = "#2d3436";
    ctx.beginPath();
    ctx.arc(x + 12, y + 14, 3, 0, Math.PI * 2);
    ctx.arc(x + PLAYER_WIDTH - 12, y + 14, 3, 0, Math.PI * 2);
    ctx.fill();

    ctx.restore();
  }

  function drawPlatform(p) {
    const y = p.y - cameraY;
    if (y < -PLATFORM_HEIGHT - 20 || y > CANVAS_HEIGHT + 50) return;

    const x = p.x;
    const w = p.width;
    const h = p.height;

    if (p.type === "normal") {
      ctx.fillStyle = "#6bcb77";
      ctx.strokeStyle = "#4ade80";
    } else if (p.type === "break") {
      ctx.fillStyle = "#c9a959";
      ctx.strokeStyle = "#b8860b";
    } else {
      ctx.fillStyle = "#4d96ff";
      ctx.strokeStyle = "#6eb5ff";
    }

    ctx.lineWidth = 2;
    ctx.beginPath();
    ctx.roundRect(x, y, w, h, 6);
    ctx.fill();
    ctx.stroke();
  }

  function render() {
    ctx.clearRect(0, 0, CANVAS_WIDTH, CANVAS_HEIGHT);
    platforms.forEach(drawPlatform);
    drawPlayer();
  }

  function gameOver() {
    gameRunning = false;
    if (animationId) cancelAnimationFrame(animationId);
    animationId = null;
    finalScoreEl.textContent = score;
    gameOverOverlay.classList.remove("hidden");
    if (window.MentalBreak) window.MentalBreak.over(score);  // Mental Break (#363): the finished game's final score
  }

  // One 1/60 s tick of the game.
  function step() {
    time++;

    if (keys.left) player.vx = -MOVE_SPEED;
    else if (keys.right) player.vx = MOVE_SPEED;
    else player.vx *= 0.85;
    player.x += player.vx;
    player.x = Math.max(0, Math.min(CANVAS_WIDTH - player.width, player.x));
    player.vy += GRAVITY;
    player.y += player.vy;

    for (let i = platforms.length - 1; i >= 0; i--) {
      const p = platforms[i];
      if (p.type === "moving") {
        p.x = p.startX + Math.sin((time + p.startX) * 0.03) * p.moveRange * p.moveDir;
        p.x = Math.max(0, Math.min(CANVAS_WIDTH - p.width, p.x));
      }

      const py = p.y - cameraY;
      if (py > CANVAS_HEIGHT + 100) {
        platforms.splice(i, 1);
        continue;
      }

      const playerBottom = player.y + player.height;
      const platformTop = p.y;
      const overlapX =
        player.x + player.width > p.x && player.x < p.x + p.width;
      if (
        overlapX &&
        playerBottom >= platformTop - 2 &&
        playerBottom <= platformTop + 12 &&
        player.vy >= 0
      ) {
        player.vy = JUMP_FORCE;
        player.y = platformTop - player.height - 1;
        if (p.type === "break") platforms.splice(i, 1);
      }
    }

    const targetCameraY = player.y - CANVAS_HEIGHT * CAMERA_LEAD;
    if (targetCameraY < cameraY) {
      cameraY = targetCameraY;
      const newScore = Math.max(0, Math.floor((startCameraY - cameraY) / 8));
      if (newScore > score) {
        score = newScore;
        scoreEl.textContent = score;
        document.dispatchEvent(new CustomEvent("skyhop-score", { detail: score }));
        if (score > highScore) {
          highScore = score;
          highScoreEl.textContent = highScore;
          try { localStorage.setItem(HIGH_SCORE_KEY, String(highScore)); } catch (e) { /* no storage */ }
        }
      }
      addPlatformsAbove(cameraY);
    }

    if (player.y - cameraY > CANVAS_HEIGHT + 50) gameOver();
  }

  function gameLoop(now) {
    animationId = null;
    if (!gameRunning || paused) return;
    if (lastFrame === null) lastFrame = now;
    owed += Math.min(now - lastFrame, 100);  // a long stall (a hidden tab) is not caught up on
    lastFrame = now;
    while (owed >= STEP_MS && gameRunning) {
      step();
      owed -= STEP_MS;
    }
    render();
    if (gameRunning) animationId = requestAnimationFrame(gameLoop);
  }

  function startGame() {
    if (gameRunning) return;
    startOverlay.classList.add("hidden");
    gameOverOverlay.classList.add("hidden");
    pauseOverlay.classList.add("hidden");
    resetGame();
    lastFrame = null;
    owed = 0;
    animationId = requestAnimationFrame(gameLoop);
  }

  function togglePause() {
    if (!gameRunning) return;
    paused = !paused;
    pauseOverlay.classList.toggle("hidden", !paused);
    if (paused) {
      keys.left = false;
      keys.right = false;
    } else {
      lastFrame = null;
      owed = 0;
      if (!animationId) animationId = requestAnimationFrame(gameLoop);
    }
  }

  startBtn.addEventListener("click", startGame);
  restartBtn.addEventListener("click", startGame);

  document.addEventListener("keydown", function (e) {
    if (e.key === "ArrowLeft" || e.key === "a" || e.key === "A") keys.left = true;
    if (e.key === "ArrowRight" || e.key === "d" || e.key === "D") keys.right = true;
    if (e.key === " " || e.key === "Enter") {
      e.preventDefault();
      if (!e.repeat) startGame();
    }
    if ((e.key === "p" || e.key === "P") && !e.repeat) togglePause();
    if (e.key.indexOf("Arrow") === 0) e.preventDefault();
  });

  document.addEventListener("keyup", function (e) {
    if (e.key === "ArrowLeft" || e.key === "a" || e.key === "A") keys.left = false;
    if (e.key === "ArrowRight" || e.key === "d" || e.key === "D") keys.right = false;
  });

  window.addEventListener("blur", function () { keys.left = false; keys.right = false; });
  window.addEventListener("resize", fitCanvas);
  fitCanvas();
  highScoreEl.textContent = highScore;

  // For the platform-layout test (node); a browser has no `module`.
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { airTicks, createPlatform, nextPlatform, initPlatforms, addPlatformsAbove, getPlatforms: () => platforms, CANVAS_WIDTH, CANVAS_HEIGHT, REACH_SHARE };
  }
})();
