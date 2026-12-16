// Mental Break (#408): Tetrix shares the board's origin, so its saves must not use the engine's bare keys
// ("tetrix", "littlejs.global", a tweak entry). Every localStorage read and write from this page is prefixed.
// The parent page keeps its own window.localStorage, so the shelf's "moab-mb-best" is untouched.
(function () {
  var PREFIX = "moab-mb-tetrix:";
  var store = window.localStorage;
  function keyOf(key) { return PREFIX + String(key); }
  function mine() {
    var keys = [];
    for (var i = 0; i < store.length; i++) {
      var key = store.key(i);
      if (key && key.indexOf(PREFIX) === 0) keys.push(key.slice(PREFIX.length));
    }
    return keys;
  }
  var api = new Proxy(store, {
    get: function (target, prop) {
      if (prop === "getItem") return function (key) { return target.getItem(keyOf(key)); };
      if (prop === "setItem") return function (key, value) { target.setItem(keyOf(key), String(value)); };
      if (prop === "removeItem") return function (key) { target.removeItem(keyOf(key)); };
      if (prop === "clear") return function () { mine().forEach(function (key) { target.removeItem(keyOf(key)); }); };
      if (prop === "key") return function (index) { var keys = mine(); return index >= 0 && index < keys.length ? keys[index] : null; };
      if (prop === "length") return mine().length;
      if (typeof prop === "string") return target.getItem(keyOf(prop));
      var value = target[prop];
      return typeof value === "function" ? value.bind(target) : value;
    },
    set: function (target, prop, value) {
      if (typeof prop === "string") { target.setItem(keyOf(prop), String(value)); return true; }
      return false;
    },
    ownKeys: function () { return mine(); },
    getOwnPropertyDescriptor: function (target, prop) {
      if (typeof prop !== "string" || mine().indexOf(prop) === -1) return undefined;
      return { configurable: true, enumerable: true, value: target.getItem(keyOf(prop)) };
    },
  });
  Object.defineProperty(window, "localStorage", { configurable: true, enumerable: true, get: function () { return api; } });
})();
