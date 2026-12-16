// Snake, from he-is-talha/html-css-javascript-games (MIT, Copyright (c) 2024 Talha Bin Yousaf). Changed for the Mental Break monitor (see ../../NOTICE.md):
//   - the blocking browser dialog on game over is an in-page message, and Space/Enter plays again without reloading the page (a dialog would freeze the monitor's iframe);
//   - the high score's localStorage key is namespaced ("moab-mb-snake-high-score"): the page is same-origin with the board, which shares its storage;
//   - arrows are read on keydown, a turn is checked against the direction the snake last MOVED (two quick key presses could otherwise turn it back into itself),
//     and the food never lands on the snake; P pauses;
//   - the score goes to the monitor through a page event (index.html), and the on-screen arrow buttons (Font Awesome icons) are gone.
const playBoard = document.querySelector(".play-board");
const scoreElement = document.querySelector(".score");
const highScoreElement = document.querySelector(".high-score");
const messageBox = document.querySelector(".message");
const messageTitle = document.querySelector(".message-title");
const messageText = document.querySelector(".message-text");

const HIGH_SCORE_KEY = "moab-mb-snake-high-score";
const SIZE = 30;

let gameOver, paused, started;
let foodX, foodY;
let snakeX, snakeY;
let velocityX, velocityY;   // where the snake will turn at the next tick
let movedX, movedY;         // where it last moved: a turn is judged against this
let snakeBody;
let setIntervalId;
let score;

// Getting high score from the local storage (it may be unavailable: then it lasts only for this page)
let highScore = 0;
try { highScore = Number(localStorage.getItem(HIGH_SCORE_KEY)) || 0; } catch (e) { /* no storage */ }
highScoreElement.innerText = `High Score: ${highScore}`;

const showMessage = (title, text) => {
    messageTitle.textContent = title;
    messageText.textContent = text;
    messageBox.hidden = false;
}

const reportScore = () => document.dispatchEvent(new CustomEvent("snake-score", { detail: score }));

const updateFoodPosition = () => {
    // Passing a random 1 - 30 value as food position, never on the snake
    do {
        foodX = Math.floor(Math.random() * SIZE) + 1;
        foodY = Math.floor(Math.random() * SIZE) + 1;
    } while (snakeBody.some(part => part[0] === foodX && part[1] === foodY) || (foodX === snakeX && foodY === snakeY));
}

const handleGameOver = () => {
    // Stopping the timer; the message offers a replay
    clearInterval(setIntervalId);
    setIntervalId = null;
    reportScore();
    if (window.MentalBreak) window.MentalBreak.over(score);  // Mental Break (#363): the finished game's final score
    showMessage("Game over", `You scored ${score}. Press Space or Enter to play again.`);
}

const newGame = () => {
    clearInterval(setIntervalId);
    gameOver = false;
    paused = false;
    started = false;
    snakeX = 5; snakeY = 5;
    velocityX = 0; velocityY = 0;
    movedX = 0; movedY = 0;
    snakeBody = [];
    score = 0;
    scoreElement.innerText = `Score: ${score}`;
    updateFoodPosition();
    playBoard.innerHTML = `<div class="food" style="grid-area: ${foodY} / ${foodX}"></div><div class="head" style="grid-area: ${snakeY} / ${snakeX}"></div>`;
    showMessage("Snake", "Press an arrow key to start. P pauses.");
}

const start = () => {
    started = true;
    messageBox.hidden = true;
    setIntervalId = setInterval(initGame, 100);
}

const togglePause = () => {
    if (!started || gameOver) return;
    paused = !paused;
    if (paused) {
        clearInterval(setIntervalId);
        showMessage("Paused", "Press P to carry on.");
    } else {
        messageBox.hidden = true;
        setIntervalId = setInterval(initGame, 100);
    }
}

const changeDirection = e => {
    // Changing velocity value based on key press
    if (e.key === "ArrowUp" && movedY != 1) {
        velocityX = 0;
        velocityY = -1;
    } else if (e.key === "ArrowDown" && movedY != -1) {
        velocityX = 0;
        velocityY = 1;
    } else if (e.key === "ArrowLeft" && movedX != 1) {
        velocityX = -1;
        velocityY = 0;
    } else if (e.key === "ArrowRight" && movedX != -1) {
        velocityX = 1;
        velocityY = 0;
    } else {
        return false;
    }
    return true;
}

const onKeyDown = e => {
    if (e.key.startsWith("Arrow") || e.key === " ") e.preventDefault();  // the keys belong to the game, not the page
    if (gameOver) {
        if (e.key === " " || e.key === "Enter") newGame();
        return;
    }
    if (e.key === "p" || e.key === "P") return togglePause();
    if (paused) return;
    if (changeDirection(e) && !started) start();
}

const initGame = () => {
    if (gameOver) return handleGameOver();
    let html = `<div class="food" style="grid-area: ${foodY} / ${foodX}"></div>`;

    // Checking if the snake hit the food
    if (snakeX === foodX && snakeY === foodY) {
        snakeBody.push([foodX, foodY]); // Pushing food position to snake body array (x, y, like the rest of the body)
        updateFoodPosition();
        score++; // increment score by 1
        highScore = score >= highScore ? score : highScore;
        try { localStorage.setItem(HIGH_SCORE_KEY, highScore); } catch (e) { /* no storage */ }
        scoreElement.innerText = `Score: ${score}`;
        highScoreElement.innerText = `High Score: ${highScore}`;
        reportScore();
    }
    // Updating the snake's head position based on the current velocity
    snakeX += velocityX;
    snakeY += velocityY;
    movedX = velocityX;
    movedY = velocityY;

    // Shifting forward the values of the elements in the snake body by one
    for (let i = snakeBody.length - 1; i > 0; i--) {
        snakeBody[i] = snakeBody[i - 1];
    }
    snakeBody[0] = [snakeX, snakeY]; // Setting first element of snake body to current snake position

    // Checking if the snake's head is out of wall, if so setting gameOver to true
    if (snakeX <= 0 || snakeX > SIZE || snakeY <= 0 || snakeY > SIZE) {
        return gameOver = true;
    }

    for (let i = 0; i < snakeBody.length; i++) {
        // Adding a div for each part of the snake's body
        html += `<div class="head" style="grid-area: ${snakeBody[i][1]} / ${snakeBody[i][0]}"></div>`;
        // Checking if the snake head hit the body, if so set gameOver to true
        if (i !== 0 && snakeBody[0][1] === snakeBody[i][1] && snakeBody[0][0] === snakeBody[i][0]) {
            gameOver = true;
        }
    }
    playBoard.innerHTML = html;
}

newGame();
document.addEventListener("keydown", onKeyDown);
