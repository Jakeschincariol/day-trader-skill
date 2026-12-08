/* Interface colours chosen on the page (main colour, background, colour-blind up/down), applied before
   anything is drawn so the page never flashes the default colours. Stored in this browser only. */
(function () {
  "use strict";
  var BG = { dark: "#0d0d0d", black: "#000000", navy: "#0a1020", grey: "#1b1c1e" };
  try {
    var t = JSON.parse(localStorage.getItem("td.theme") || "{}") || {};
    var d = document.documentElement;
    if (t.accent && t.accent !== "blue") d.setAttribute("data-accent", t.accent);
    if (t.bg && t.bg !== "dark" && BG[t.bg]) {
      d.setAttribute("data-bg", t.bg);
      var m = document.querySelector('meta[name="theme-color"]');
      if (m) m.setAttribute("content", BG[t.bg]);
    }
    if (JSON.parse(localStorage.getItem("td.cbColours") || "false")) d.classList.add("cb");
  } catch (e) { /* storage blocked (private mode): the default colours stay */ }
})();
