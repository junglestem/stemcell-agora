// Hangman: he-is-talha/html-css-javascript-games, 12-Hangman-Game, MIT, Copyright (c) 2024 Talha Bin Yousaf (see LICENSE).
// Changed for Mental Break (#352): keydown instead of the deprecated keypress (and no reaction to Ctrl/Alt/Meta chords), Enter or Space plays again once a round is over, the win test reads the
// guessed letters instead of the rendered text, and the stage is scaled to fit the monitor. The game makes no sound and keeps nothing in the browser's storage, so the bridge's sound gate and
// the shelf's best-score row have nothing to govern here.
const wordElement = document.getElementById("word");
const wrongLettersElement = document.getElementById("wrong-letters");
const playAgainButton = document.getElementById("play-button");
const popup = document.getElementById("popup-container");
const notification = document.getElementById("notification-container");
const finalMessage = document.getElementById("final-message");
const finalMessageRevealWord = document.getElementById("final-message-reveal-word");
const figureParts = document.querySelectorAll(".figure-part");

const words = [
  "application",
  "programming",
  "interface",
  "wizard",
  "element",
  "prototype",
  "callback",
  "undefined",
  "arguments",
  "settings",
  "selector",
  "container",
  "instance",
  "response",
  "console",
  "constructor",
  "token",
  "function",
  "return",
  "length",
  "type",
  "node",
];
let selectedWord = words[Math.floor(Math.random() * words.length)];

let playable = true;

const correctLetters = [];
const wrongLetters = [];

function displayWord() {
  wordElement.innerHTML = `
    ${selectedWord
      .split("") // to array
      .map(
        (letter) => `
    <span class="letter">
    ${correctLetters.includes(letter) ? letter : ""}
    </span>
    `
      )
      .join("")} 
    `; // to string
  if (selectedWord.split("").every((letter) => correctLetters.includes(letter))) {
    finalMessage.innerText = "Congratulations! You won! 😃";
    finalMessageRevealWord.innerText = "";
    popup.style.display = "flex";
    playable = false;
  }
}

function updateWrongLettersElement() {
  wrongLettersElement.innerHTML = `
  ${wrongLetters.length > 0 ? "<p>Wrong</p>" : ""}
  ${wrongLetters.map((letter) => `<span>${letter}</span>`).join("")}
  `;
  figureParts.forEach((part, index) => {
    const errors = wrongLetters.length;
    index < errors ? (part.style.display = "block") : (part.style.display = "none");
  });
  if (wrongLetters.length === figureParts.length) {
    finalMessage.innerText = "Unfortunately you lost. 😕";
    finalMessageRevealWord.innerText = `...the word was: ${selectedWord}`;
    popup.style.display = "flex";
    playable = false;
  }
}

let notificationTimer = 0;
function showNotification() {
  notification.classList.add("show");
  clearTimeout(notificationTimer);
  notificationTimer = setTimeout(() => {
    notification.classList.remove("show");
  }, 2000);
}

function playAgain() {
  playable = true;
  correctLetters.splice(0);
  wrongLetters.splice(0);
  selectedWord = words[Math.floor(Math.random() * words.length)];
  displayWord();
  updateWrongLettersElement();
  popup.style.display = "none";
}

window.addEventListener("keydown", (e) => {
  if (e.ctrlKey || e.altKey || e.metaKey) return;
  if (!playable) {
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      playAgain();
    }
    return;
  }
  const letter = e.key.toLowerCase();
  if (letter.length === 1 && letter >= "a" && letter <= "z") {
    if (selectedWord.includes(letter)) {
      if (!correctLetters.includes(letter)) {
        correctLetters.push(letter);
        displayWord();
      } else {
        showNotification();
      }
    } else {
      if (!wrongLetters.includes(letter)) {
        wrongLetters.push(letter);
        updateWrongLettersElement();
      } else {
        showNotification();
      }
    }
  }
});

playAgainButton.addEventListener("click", playAgain);

// Fit the 520 x 470 stage to the monitor's screen, keeping its proportions.
const stage = document.getElementById("stage");
function fit() {
  const scale = Math.min(window.innerWidth / stage.offsetWidth, window.innerHeight / stage.offsetHeight);
  stage.style.transform = `scale(${scale})`;
}
window.addEventListener("resize", fit);

// Init
displayWord();
fit();
