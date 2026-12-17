// Display theme changes the answer layout in place. Signed-in settings follow the account.
(function () {
  const root = document.documentElement;
  const choices = ["standard", "showcase", "editorial", "compact"];
  function adopt(value) {
    if (choices.includes(value)) root.dataset.displayTheme = value;
  }
  window.MoabDisplayTheme = {
    choice: () => root.dataset.displayTheme,
    stored: () => null,
    adopt,
    set(value) {
      adopt(value);
      window.MoabPreferences?.changed("display_theme", value);
    },
  };
})();
