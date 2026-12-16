// Theme: "system" | "light" | "dark", remembered in localStorage ("moab-theme"). No stored value (or one we do not know) means system.
// This file runs in <head>, before first paint, so the theme is settled before anything is drawn: it resolves the choice to the
// effective theme and sets it on <html data-theme>. System follows prefers-color-scheme and re-resolves live when the OS setting
// changes; an explicit light or dark ignores the OS. (Without script, shell.css still follows the OS on its own.)
// The profile menu (menu.js) reads and sets the choice through window.MoabTheme.
// localStorage is the no-flash cache of the signed-in user's server preference (#53, preferences.js): `set` also tells
// window.MoabPreferences (present only on signed-in pages) so the change writes through, and `adopt` takes a value from the server
// without telling anyone. `stored()` is the choice the user has actually made (null when none), which is what gets uploaded.
(function () {
  const KEY = "moab-theme";
  const CHOICES = ["system", "light", "dark"];
  const root = document.documentElement;
  const system = matchMedia("(prefers-color-scheme: dark)");
  let choice, stored = null;
  try { choice = localStorage.getItem(KEY); } catch { /* storage unavailable: system */ }
  if (CHOICES.includes(choice)) stored = choice; else choice = "system";

  const effective = () => choice === "system" ? (system.matches ? "dark" : "light") : choice;
  const apply = () => root.setAttribute("data-theme", effective());
  apply();
  system.addEventListener("change", () => { if (choice === "system") apply(); });

  function adopt(next) {
    if (!CHOICES.includes(next)) return false;
    choice = stored = next;
    try { localStorage.setItem(KEY, choice); } catch { /* applies for this page */ }
    apply();
    return true;
  }

  window.MoabTheme = {
    choice: () => choice,
    stored: () => stored,
    adopt,
    set(next) {
      if (adopt(next) && window.MoabPreferences) window.MoabPreferences.changed("theme", choice);
    },
  };
})();
