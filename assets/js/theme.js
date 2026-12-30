// The header button that switches between light and dark. baseof.html applies a saved choice before the page paints.
(function () {
  "use strict";
  var STORE = "docs-radar-theme";
  var root = document.documentElement;
  var btn = document.getElementById("theme");
  var system = window.matchMedia("(prefers-color-scheme: dark)");

  function systemTheme() { return system.matches ? "dark" : "light"; }
  function other() { return (root.dataset.theme || systemTheme()) === "dark" ? "light" : "dark"; }
  function label() {
    var next = other();
    btn.setAttribute("aria-label", "Switch to " + next + " mode");
    btn.title = "Switch to " + next + " mode";
    btn.querySelectorAll("svg").forEach(function (icon) { icon.toggleAttribute("hidden", icon.dataset.for !== next); });
  }

  btn.addEventListener("click", function () {
    var next = other();
    // Choosing the system's own theme goes back to following the system.
    var follow = next === systemTheme();
    if (follow) delete root.dataset.theme; else root.dataset.theme = next;
    try {
      if (follow) localStorage.removeItem(STORE); else localStorage.setItem(STORE, next);
    } catch (e) { /* storage blocked: the choice lasts until the next page */ }
    label();
  });
  system.addEventListener("change", label);
  label();
  btn.hidden = false;
})();
