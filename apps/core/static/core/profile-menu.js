// Account menu on the profile button. Theme choices go through AgoraTheme (theme.js). No-ops when the button is absent.
(function () {
  var button = document.getElementById("profile-button");
  var menu = document.getElementById("profile-menu");
  if (!button || !menu) return;
  var themeItem = document.getElementById("theme-item");
  var themeMenu = document.getElementById("theme-menu");
  var mainMenu = document.getElementById("menu-main");

  function syncTheme() {
    if (!window.AgoraTheme) return;
    var choice = window.AgoraTheme.choice();
    menu.querySelectorAll("[data-theme-option]").forEach(function (el) {
      el.setAttribute("aria-checked", el.getAttribute("data-theme-option") === choice ? "true" : "false");
    });
  }

  function showMain() {
    if (themeMenu) themeMenu.hidden = true;
    if (mainMenu) mainMenu.hidden = false;
    if (themeItem) themeItem.setAttribute("aria-expanded", "false");
  }

  function closeMenu() {
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
    showMain();
  }

  function openMenu() {
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    syncTheme();
  }

  button.addEventListener("click", function (event) {
    event.stopPropagation();
    if (menu.hidden) openMenu();
    else closeMenu();
  });

  document.addEventListener("click", function (event) {
    if (menu.hidden) return;
    if (menu.contains(event.target) || event.target === button) return;
    closeMenu();
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !menu.hidden) {
      closeMenu();
      button.focus();
    }
  });

  if (themeItem && themeMenu && mainMenu) {
    themeItem.addEventListener("click", function () {
      mainMenu.hidden = true;
      themeMenu.hidden = false;
      themeItem.setAttribute("aria-expanded", "true");
      syncTheme();
    });
    var back = document.getElementById("theme-back");
    if (back) back.addEventListener("click", showMain);
    themeMenu.querySelectorAll("[data-theme-option]").forEach(function (el) {
      el.addEventListener("click", function () {
        if (window.AgoraTheme) window.AgoraTheme.set(el.getAttribute("data-theme-option"));
        syncTheme();
      });
    });
  }
})();
