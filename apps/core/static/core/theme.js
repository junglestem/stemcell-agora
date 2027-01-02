// Mode: "system" | "light" | "dark", remembered in localStorage ("agora-theme"). No stored value (or one we do not know) means system.
// This file runs in <head>, before first paint, so the mode is settled before anything is drawn. It sets <html data-theme>.
// System follows prefers-color-scheme and re-resolves live when the OS setting changes; an explicit light or dark ignores the OS.
// The tenant theme is data-palette on <html>, written by the server (tenant → theme → mode). This file does not change it.
// data-theme-lock="default" is the anonymous path (sign-in, password setup and recovery, and public intake). Ignore a stored choice and do not write one. System still follows the OS.
(function () {
  const KEY = "agora-theme";
  const CHOICES = ["system", "light", "dark"];
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  const locked = root.getAttribute("data-theme-lock") === "default";
  let choice;
  if (!locked) {
    try { choice = localStorage.getItem(KEY); } catch { /* storage unavailable: system */ }
  }
  if (!CHOICES.includes(choice)) choice = "system";

  const effective = () => choice === "system" ? (system.matches ? "dark" : "light") : choice;
  const apply = () => root.setAttribute("data-theme", effective());
  apply();
  system.addEventListener("change", () => { if (choice === "system") apply(); });

  window.AgoraTheme = {
    choice: () => choice,
    set(next) {
      if (locked || !CHOICES.includes(next)) return;
      choice = next;
      try { localStorage.setItem(KEY, choice); } catch { /* applies for this page */ }
      apply();
    },
  };
})();
