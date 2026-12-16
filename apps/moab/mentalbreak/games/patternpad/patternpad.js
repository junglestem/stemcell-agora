// Sequence logic adapted from he-is-talha/html-css-javascript-games (36-Simon-Says-Game).
(() => {
  const pads = Array.from(document.querySelectorAll(".pad"));
  const start = document.getElementById("start");
  const status = document.getElementById("status");
  const scoreView = document.getElementById("score");
  const frequencies = [261.63, 329.63, 392, 523.25];
  const gamePattern = [];
  let phase = "idle";
  let cursor = 0;
  let score = 0;
  let audio;
  const flashes = new Map();

  function tone(index) {
    if (!audio || audio.state !== "running") return;
    const oscillator = audio.createOscillator();
    const envelope = audio.createGain();
    const now = audio.currentTime;
    oscillator.frequency.value = frequencies[index];
    envelope.gain.setValueAtTime(0.12, now);
    envelope.gain.exponentialRampToValueAtTime(0.001, now + 0.15);
    oscillator.connect(envelope);
    envelope.connect(audio.destination); // bridge.js inserts the Party Mode / CRT volume gain
    oscillator.start(now);
    oscillator.stop(now + 0.15);
    oscillator.onended = () => envelope.disconnect();
  }

  function flash(index) {
    const pad = pads[index];
    clearTimeout(flashes.get(pad));
    pad.classList.add("lit");
    tone(index);
    flashes.set(pad, setTimeout(() => pad.classList.remove("lit"), 240));
  }

  function setPhase(next, message) {
    phase = next;
    status.textContent = message;
    pads.forEach((pad) => { pad.disabled = next !== "input"; });
    start.disabled = next === "watch" || next === "input";
  }

  function nextSequence() {
    setPhase("watch", "Watch the pattern.");
    const randomPad = Math.floor(Math.random() * pads.length);
    gamePattern.push(randomPad);
    let step = 0;
    function playStep() {
      if (step === gamePattern.length) {
        cursor = 0;
        setPhase("input", "Repeat the pattern.");
        return;
      }
      flash(gamePattern[step]);
      step++;
      setTimeout(playStep, 520);
    }
    setTimeout(playStep, 400);
  }

  function press(index) {
    if (phase !== "input") return;
    flash(index);
    if (gamePattern[cursor] !== index) {
      setPhase("over", "Pattern missed.");
      start.textContent = "Play again";
      start.focus();
      window.MentalBreak.over(score, "loss");
      return;
    }
    cursor++;
    if (cursor === gamePattern.length) {
      scoreView.textContent = ++score;
      window.MentalBreak.score(score);
      nextSequence();
    }
  }

  function startGame() {
    if (start.disabled) return;
    const Audio = window.AudioContext || window.webkitAudioContext;
    try {
      if (Audio) {
        audio ||= new Audio();
        audio.resume().catch(() => {});
      }
    } catch { /* The visual pattern is playable without Web Audio. */ }
    flashes.forEach((timer, pad) => {
      clearTimeout(timer);
      pad.classList.remove("lit");
    });
    gamePattern.length = 0;
    score = 0;
    scoreView.textContent = score;
    nextSequence();
  }

  start.addEventListener("click", startGame);
  pads.forEach((pad, index) => pad.addEventListener("click", () => press(index)));
  window.addEventListener("keydown", (event) => {
    if (event.altKey || event.ctrlKey || event.metaKey || event.repeat) return;
    if (/^[1-4]$/.test(event.key)) {
      event.preventDefault();
      press(Number(event.key) - 1);
    } else if (event.key === "Enter" && event.target.tagName !== "BUTTON" && !start.disabled) {
      event.preventDefault();
      startGame();
    }
  });
})();
