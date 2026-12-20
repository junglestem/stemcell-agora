// Theme: "system" | "light" | "dark", remembered in localStorage ("agora-theme"). No stored value (or one we do not know) means system.
// This file runs in <head>, before first paint, so the theme is settled before anything is drawn: it resolves the choice to the
// effective theme and sets it on <html data-theme>. System follows prefers-color-scheme and re-resolves live when the OS setting
// changes; an explicit light or dark ignores the OS. (Without script, base.css still follows the OS on its own.)
// A future menu reads and sets the choice through window.AgoraTheme.
(function () {
  const KEY = "agora-theme";
  const CHOICES = ["system", "light", "dark"];
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  let choice;
  try { choice = localStorage.getItem(KEY); } catch { /* storage unavailable: system */ }
  if (!CHOICES.includes(choice)) choice = "system";

  const effective = () => choice === "system" ? (system.matches ? "dark" : "light") : choice;
  const apply = () => root.setAttribute("data-theme", effective());
  apply();
  system.addEventListener("change", () => { if (choice === "system") apply(); });

  const palettes = ["standard", "showcase", "editorial", "compact", "junglestem"];
  if (root.dataset.logoTheme === "1") palettes.push("logo");
  let palette;
  try { palette = localStorage.getItem("agora-palette"); } catch {}
  if (!palettes.includes(palette)) palette = "standard";
  root.dataset.palette = palette;

  window.AgoraTheme = {
    palette: () => palette,
    setPalette(next) {
      if (!palettes.includes(next)) return;
      palette = next;
      root.dataset.palette = next;
      try { localStorage.setItem("agora-palette", next); } catch {}
    },
    choice: () => choice,
    set(next) {
      if (!CHOICES.includes(next)) return;
      choice = next;
      try { localStorage.setItem(KEY, choice); } catch { /* applies for this page */ }
      apply();
    },
  };
})();
