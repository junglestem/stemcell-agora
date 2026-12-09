// Account menu on the profile button (WAI-ARIA menu button with one submenu). Theme choices go through AgoraTheme (theme.js).
// Keyboard: Enter/Space/ArrowDown open on the first item, ArrowUp opens on the last; Up/Down/Home/End move and wrap;
// Right (or activating Theme) opens the Theme panel, Left (or Back) returns to the account panel; Escape closes the
// submenu, then the menu; Tab closes it. Focus always lands on a visible control after each transition.
// No-ops when the button is absent.
(function () {
  var button = document.getElementById("profile-button");
  var menu = document.getElementById("profile-menu");
  if (!button || !menu) return;
  var themeItem = document.getElementById("theme-item");
  var themeMenu = document.getElementById("theme-menu");
  var mainMenu = document.getElementById("menu-main");
  var back = document.getElementById("theme-back");
  var ITEMS = '[role="menuitem"], [role="menuitemradio"]';

  // The panel that is showing: the Theme panel when open, otherwise the account panel.
  function panel() {
    return themeMenu && !themeMenu.hidden ? themeMenu : mainMenu || menu;
  }

  function items() {
    return Array.prototype.slice.call(panel().querySelectorAll(ITEMS)).filter(function (el) {
      return !el.disabled && el.getClientRects().length > 0;
    });
  }

  function focusItem(which) {
    var list = items();
    if (!list.length) return;
    var i = which === "last" ? list.length - 1 : typeof which === "number" ? which : 0;
    list[i].focus();
  }

  function move(delta) {
    var list = items();
    if (!list.length) return;
    var at = list.indexOf(document.activeElement);
    var next = at < 0 ? (delta > 0 ? 0 : list.length - 1) : (at + delta + list.length) % list.length;
    list[next].focus();
  }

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

  function showTheme() {
    if (!themeItem || !themeMenu || !mainMenu) return;
    mainMenu.hidden = true;
    themeMenu.hidden = false;
    themeItem.setAttribute("aria-expanded", "true");
    syncTheme();
    // Land on the current choice, so the radio group is entered where the user is.
    var checked = themeMenu.querySelector('[aria-checked="true"]');
    var list = items();
    var at = checked ? list.indexOf(checked) : -1;
    focusItem(at >= 0 ? at : 0);
  }

  // Back to the account panel; focus returns to the Theme item that opened the submenu.
  function backToMain() {
    showMain();
    if (themeItem) themeItem.focus();
  }

  function closeMenu(returnFocus) {
    menu.hidden = true;
    button.setAttribute("aria-expanded", "false");
    showMain();
    if (returnFocus) button.focus();
  }

  function openMenu(which) {
    menu.hidden = false;
    button.setAttribute("aria-expanded", "true");
    syncTheme();
    focusItem(which);
  }

  button.addEventListener("click", function (event) {
    event.stopPropagation();
    if (menu.hidden) openMenu("first");
    else closeMenu(true);
  });

  button.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown") {
      event.preventDefault();
      if (menu.hidden) openMenu("first");
      else focusItem("first");
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      if (menu.hidden) openMenu("last");
      else focusItem("last");
    }
  });

  document.addEventListener("click", function (event) {
    if (menu.hidden) return;
    if (menu.contains(event.target) || event.target === button) return;
    closeMenu(false); // the click has already put focus where the user pointed
  });

  menu.addEventListener("keydown", function (event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    var inTheme = themeMenu && !themeMenu.hidden;
    switch (event.key) {
      case "ArrowDown":
        event.preventDefault();
        move(1);
        break;
      case "ArrowUp":
        event.preventDefault();
        move(-1);
        break;
      case "Home":
        event.preventDefault();
        focusItem("first");
        break;
      case "End":
        event.preventDefault();
        focusItem("last");
        break;
      case "ArrowRight":
        if (!inTheme && document.activeElement === themeItem) {
          event.preventDefault();
          showTheme();
        }
        break;
      case "ArrowLeft":
        if (inTheme) {
          event.preventDefault();
          backToMain();
        }
        break;
      case "Escape":
        event.preventDefault();
        event.stopPropagation();
        if (inTheme) backToMain();
        else closeMenu(true);
        break;
      case "Tab":
        // Leave the menu with Tab, from the trigger's place in the page order.
        closeMenu(true);
        break;
      case " ":
        // Links activate on Enter natively; make Space match the buttons.
        if (document.activeElement && document.activeElement.tagName === "A") {
          event.preventDefault();
          document.activeElement.click();
        }
        break;
    }
  });

  // Escape with focus outside the menu (the pointer opened it): still closes, and returns focus to the button.
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !menu.hidden) closeMenu(true);
  });

  if (themeItem && themeMenu && mainMenu) {
    themeItem.addEventListener("click", showTheme);
    if (back) back.addEventListener("click", backToMain);
    themeMenu.querySelectorAll("[data-theme-option]").forEach(function (el) {
      el.addEventListener("click", function () {
        if (window.AgoraTheme) window.AgoraTheme.set(el.getAttribute("data-theme-option"));
        syncTheme();
      });
    });
  }

  // Roving focus: items take focus from script and arrow keys, not from the Tab order.
  menu.querySelectorAll(ITEMS).forEach(function (el) {
    el.setAttribute("tabindex", "-1");
  });
})();
