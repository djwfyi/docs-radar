(function () {
  "use strict";
  var PAGE = 25;
  var STORE = "docs-radar-hidden";
  var cards = Array.from(document.querySelectorAll(".card"));
  var form = document.getElementById("filters");
  document.documentElement.classList.add("js");

  function loadHidden() {
    try { return new Set(JSON.parse(localStorage.getItem(STORE)) || []); } catch (e) { return new Set(); }
  }
  function saveHidden() {
    try { localStorage.setItem(STORE, JSON.stringify(Array.from(hidden))); } catch (e) { /* storage blocked */ }
  }
  var hidden = loadHidden();

  function setButton(card) {
    var on = hidden.has(card.dataset.key);
    var btn = card.querySelector(".hide-btn");
    btn.firstChild.textContent = on ? "Unhide" : "Hide";
    card.classList.toggle("is-hidden", on);
  }

  var limit = PAGE;
  var statusTimer;
  function value(name) {
    var el = form.elements[name];
    return el.type === "checkbox" ? (el.checked ? "1" : "") : el.value.trim();
  }
  var names = ["q", "track", "now", "source", "docs", "platform", "hiring", "pick", "new", "hidden"];

  function apply() {
    if (!form) {
      cards.forEach(function (c) { c.hidden = hidden.has(c.dataset.key); });
      return;
    }
    var f = {};
    names.forEach(function (n) { f[n] = value(n); });
    var words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
    var matched = 0;
    cards.forEach(function (c) {
      var d = c.dataset;
      var ok = (!f.track || d.track === f.track) &&
        (!f.now || d.now.split(" ").indexOf(f.now) > -1) &&
        (!f.source || d.source.split(" ").indexOf(f.source) > -1) &&
        (!f.docs || d.docs === f.docs) &&
        (!f.platform || d.platform === f.platform) &&
        (!f.hiring || "hiring" in d) && (!f.pick || "pick" in d) && (!f["new"] || "new" in d) &&
        (f.hidden || !hidden.has(d.key)) &&
        words.every(function (w) { return d.search.indexOf(w) > -1; });
      if (ok) matched++;
      c.hidden = !ok || matched > limit;
    });
    var shown = Math.min(matched, limit);
    var active = names.filter(function (n) { return f[n]; });
    var panelCount = active.filter(function (n) { return n !== "q"; }).length;
    document.getElementById("filter-count").textContent = panelCount ? "(" + panelCount + " on)" : "";
    document.getElementById("clear").hidden = !active.length;
    document.getElementById("empty").hidden = matched > 0;
    var more = document.getElementById("show-more");
    more.hidden = matched <= limit;
    more.textContent = "Show " + Math.min(PAGE, matched - limit) + " more";
    clearTimeout(statusTimer);  // announce once typing pauses
    statusTimer = setTimeout(function () {
      document.getElementById("status").textContent = "Showing " + shown + " of " + matched + (matched === 1 ? " lead" : " leads");
    }, 200);
    var next = new URLSearchParams();
    active.forEach(function (n) { next.set(n, f[n]); });
    var qs = next.toString();
    history.replaceState(null, "", qs ? "?" + qs : location.pathname);
  }

  cards.forEach(function (card) {
    setButton(card);
    card.querySelector(".hide-btn").addEventListener("click", function () {
      var key = card.dataset.key;
      if (hidden.has(key)) hidden.delete(key); else hidden.add(key);
      saveHidden();
      var visible = cards.filter(function (c) { return !c.hidden; });
      var i = visible.indexOf(card);
      setButton(card);
      apply();
      if (card.hidden) {  // keep keyboard focus near where it was
        var near = visible.slice(i + 1).concat(visible.slice(0, i).reverse()).find(function (c) { return !c.hidden; });
        (near ? near.querySelector(".hide-btn") : document.getElementById("main")).focus();
      }
    });
  });

  if (form) {
    var params = new URLSearchParams(location.search);
    names.forEach(function (n) {
      if (!params.get(n)) return;
      var el = form.elements[n];
      if (el.type === "checkbox") el.checked = true;
      else if (el.tagName !== "SELECT" || Array.from(el.options).some(function (o) { return o.value === params.get(n); })) el.value = params.get(n);
    });
    var reset = function () { limit = PAGE; apply(); };
    form.addEventListener("input", reset);
    form.addEventListener("submit", function (e) { e.preventDefault(); });
    document.getElementById("clear").addEventListener("click", function () {
      names.forEach(function (n) {
        var el = form.elements[n];
        if (el.type === "checkbox") el.checked = false; else el.value = "";
      });
      reset();
      form.elements.q.focus();
    });
    document.getElementById("show-more").addEventListener("click", function () {
      var old = limit;
      limit += PAGE;
      apply();
      var first = cards.filter(function (c) { return !c.hidden; })[old];
      if (first) first.querySelector(".button").focus();
    });
    if (window.matchMedia("(min-width: 60rem)").matches || names.slice(1).some(value)) {
      document.getElementById("filter-panel").open = true;
    }
  }
  apply();
  document.documentElement.classList.remove("pending");
})();
