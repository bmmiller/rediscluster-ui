// Applied before first paint to avoid a theme flash. The authoritative value is
// stored per user on the server; localStorage only caches the last one used.
(function () {
  var pref = localStorage.getItem("rcm-theme") || "system";
  var dark = pref === "dark" || (pref === "system" && window.matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
})();
