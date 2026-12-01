/* Famous funds page (what well-known investors held at the last quarter end, from their US 13F filings via Nasdaq)
   and the stock page card "Insiders and big funds". Information only: it never changes the advice. Uses window.TD helpers. */
(function () {
  "use strict";
  const T = () => window.TD;
  const $ = (s, el) => (el || document).querySelector(s);
  const $$ = (s, el) => Array.from((el || document).querySelectorAll(s));

  const dateText = (d) => d ? new Date(d + "T12:00:00Z").toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" }) : "–";
  const bn = (v) => v == null ? "–" : v >= 1e9 ? "$" + (v / 1e9).toFixed(v >= 1e10 ? 0 : 1) + " bn" : "$" + Math.round(v / 1e6) + " m";
  /** Change since the quarter before, in words and a sign (never colour alone). */
  function changeBadge(p) {
    const td = T();
    if (p.change === "new") return `<span class="chg chg-new">New</span>`;
    if (p.change === "sold") return `<span class="chg chg-cut">Sold out</span>`;
    if (p.change === "added") return `<span class="chg chg-add">Added ${p.changePct != null ? "+" + Math.round(p.changePct) + "%" : ""}</span>`;
    if (p.change === "cut") return `<span class="chg chg-cut">Cut ${p.changePct != null ? "−" + Math.abs(Math.round(p.changePct)) + "%" : ""}</span>`;
    return `<span class="chg">${td.esc("Same")}</span>`;
  }
  const stockLink = (p) => p.symbol ? `<a href="#/stock/${encodeURIComponent(p.symbol)}"><b>${T().esc(p.symbol)}</b></a>` : `<b>–</b>`;

  function ownedSymbols() {
    const td = T();
    return new Set(td.brokerPositions().map((p) => p.symbol).concat(td.store.get("manual", []).map((m) => m.symbol)).map((s) => (s || "").toUpperCase().replace(/\.(US)$/, "")));
  }

  async function page(view) {
    const td = T();
    view.innerHTML = `<div class="page-title"><h1>Famous funds</h1>
        <p class="sub">What well-known investors held at the end of the last quarter, from their US filings (13F). They report up to 45 days after the quarter ends, so this is the past, not what they hold today. Use it to see how others think, not to copy their trades.</p></div>
      <div class="card"><div class="card-head"><h2><i data-lucide="trending-up"></i>Bought by several of them</h2><span class="muted" style="font-size:12.5px">new or raised by 10%+ last quarter</span></div><div id="fdBought"><p class="muted" role="status">Reading 20 funds' filings… about 30 seconds the first time.</p>${td.skeleton(5)}</div></div>
      <div class="grid g2" style="margin-top:16px">
        <div class="card"><div class="card-head"><h2><i data-lucide="briefcase"></i>Your holdings in their portfolios</h2></div><div id="fdMine">${td.skeleton(4)}</div></div>
        <div class="card"><div class="card-head"><h2><i data-lucide="trending-down"></i>Sold out by several</h2></div><div id="fdSold">${td.skeleton(4)}</div></div>
      </div>
      <div class="card" style="margin-top:16px"><div class="card-head"><h2><i data-lucide="landmark"></i>One fund at a time</h2></div><div id="fdPick"></div><div id="fdOne">${td.skeleton(6)}</div></div>`;
    if (window.lucide) window.lucide.createIcons();
    let d;
    try { d = await td.api("/api/funds"); } catch (e) { $("#fdBought").innerHTML = `<p class="error">Fund filings couldn't be loaded: ${td.esc(e.message)}</p>`; return; }
    if (!$("#fdBought")) return;
    const mine = ownedSymbols();
    const own = (s) => mine.has(s) ? ` <span class="tag">you own it</span>` : "";
    $("#fdBought").innerHTML = d.mostBought.length ? `<div class="table-wrap"><table class="fd-tbl"><thead><tr><th>Stock</th><th>Bought by</th></tr></thead><tbody>${d.mostBought.map((b) =>
      `<tr><td>${stockLink(b)}${own(b.symbol)}<small class="muted fd-nm">${td.esc(b.name)}</small></td><td><b class="num">${b.funds.length} funds</b>${b.new ? ` <span class="muted">(${b.new} new)</span>` : ""}<small class="muted fd-fl">${td.esc(b.funds.join(", "))}</small></td></tr>`).join("")}</tbody></table></div>
      <p class="muted fd-foot">Quarter ending ${dateText(d.quarter)}. Funds whose last report is older are left out of this list.</p>` : `<p class="muted">No stock was bought by two or more of these funds last quarter.</p>`;
    $("#fdSold").innerHTML = d.mostSold.length ? `<ul class="fd-list">${d.mostSold.map((b) => `<li>${stockLink(b)}${own(b.symbol)}<span class="muted">${td.esc(b.funds.join(", "))}</span></li>`).join("")}</ul>` : `<p class="muted">No stock was sold out by two or more of them.</p>`;
    // your holdings: found among each fund's 50 largest positions or its new ones
    const hits = {};
    d.funds.filter((f) => !f.error && !f.stale).forEach((f) => {
      const seen = new Set(); // a new position is also among the biggest: count each fund once per stock
      (f.top || []).concat(f.new || []).forEach((p) => {
        if (!p.symbol || !mine.has(p.symbol) || seen.has(p.symbol)) return;
        seen.add(p.symbol);
        (hits[p.symbol] = hits[p.symbol] || []).push({ f, p });
      });
    });
    const hs = Object.entries(hits).sort((a, b) => b[1].length - a[1].length);
    $("#fdMine").innerHTML = hs.length ? `<ul class="fd-list">${hs.map(([s, arr]) => `<li><a href="#/stock/${encodeURIComponent(s)}"><b>${td.esc(s)}</b></a><span>${arr.map(({ f, p }) => `${td.esc(f.name)} ${changeBadge(p)}`).join(" · ")}</span></li>`).join("")}</ul>
      <p class="muted fd-foot">Among each fund's 50 largest positions and its new ones. Shares listed only outside the US (for example in Amsterdam or Seoul) aren't in these filings.</p>` : `<p class="muted">None of your holdings is among these funds' 50 largest positions.</p>`;
    // one fund
    const ok = d.funds.filter((f) => !f.error);
    let pick = td.store.get("fundPick", ok[0] && ok[0].id);
    if (!ok.find((f) => f.id === pick)) pick = ok[0] && ok[0].id;
    const drawPick = () => {
      $("#fdPick").innerHTML = `<div class="fd-chips" role="group" aria-label="Fund">${ok.map((f) => `<button type="button" class="pill ${f.id === pick ? "on" : ""}" data-id="${td.esc(f.id)}" aria-pressed="${f.id === pick}">${td.esc(f.name)}${f.stale ? ` <small>old report</small>` : ""}</button>`).join("")}</div>`;
      $$("#fdPick button").forEach((b) => b.addEventListener("click", () => { pick = b.dataset.id; td.store.set("fundPick", pick); drawPick(); drawOne(); }));
    };
    const drawOne = () => {
      const f = ok.find((x) => x.id === pick);
      if (!f) { $("#fdOne").innerHTML = `<p class="muted">No fund loaded.</p>`; return; }
      const row = (p) => `<tr><td>${stockLink(p)}${own(p.symbol)}<small class="muted fd-nm">${td.esc(p.name)}${p.cls && !/^COM/i.test(p.cls) ? " · " + td.esc(p.cls) : ""}</small></td><td class="r num">${p.pct != null ? p.pct.toFixed(1) + "%" : "–"}</td><td>${changeBadge(p)}</td><td class="r num hide-m">${bn(p.value)}</td></tr>`;
      $("#fdOne").innerHTML = `<div class="fd-head"><div><h3>${td.esc(f.name)} <span class="tag">${td.esc(f.style)}</span></h3><p class="muted">${td.esc(f.who)}. Report for the quarter ending <b>${dateText(f.reportDate)}</b>${f.stale ? ` <span class="chg chg-cut">old report: they may have stopped filing</span>` : ""}.</p></div>
          <div class="fd-stats"><span><b class="num">${bn(f.totalValue)}</b>in US shares</span><span><b class="num">${f.positions}</b>positions</span><span><b class="num">${f.newCount}</b>new</span><span><b class="num">${f.soldCount}</b>sold out</span></div></div>
        <div class="table-wrap"><table class="fd-tbl"><thead><tr><th>Biggest positions</th><th class="r">Of the fund</th><th>Last quarter</th><th class="r hide-m">Value</th></tr></thead><tbody>${(f.top || []).slice(0, 20).map(row).join("")}</tbody></table></div>
        <div class="grid g2 fd-two">
          <div><h4>New positions</h4>${(f.new || []).length ? `<ul class="fd-list">${f.new.slice(0, 10).map((p) => `<li>${stockLink(p)}<span class="muted">${td.esc(p.name)} · ${bn(p.value)}</span></li>`).join("")}</ul>` : `<p class="muted">None.</p>`}</div>
          <div><h4>Sold out</h4>${(f.sold || []).length ? `<ul class="fd-list">${f.sold.slice(0, 10).map((p) => `<li>${stockLink(p)}<span class="muted">${td.esc(p.name)}</span></li>`).join("")}</ul>` : `<p class="muted">None.</p>`}</div>
        </div>`;
    };
    drawPick(); drawOne();
    if (window.lucide) window.lucide.createIcons();
  }

  /** Stock page: insiders buying with their own money, famous funds that hold it, and how all funds moved. */
  async function stockCard(el, symbol, isLive) {
    const td = T();
    const [ins, ff] = await Promise.all([
      td.api("/api/insiders?symbol=" + encodeURIComponent(symbol)).catch(() => null),
      td.api("/api/fundsfor?symbol=" + encodeURIComponent(symbol)).catch(() => null),
    ]);
    if (isLive && !isLive()) return;
    if ((!ins || !ins.available) && (!ff || !ff.available)) {
      el.innerHTML = `<p class="muted">${td.esc((ins && ins.why) || (ff && ff.why) || "No insider or fund data for this stock.")}</p>`;
      return;
    }
    let h = "";
    if (ins && ins.available) {
      h += `<div class="ins-line ${ins.buys3m ? "ins-yes" : ""}"><i data-lucide="${ins.buys3m ? "user-check" : "user-round"}"></i><div><b>${td.esc(ins.note)}</b>
        ${ins.sells12m ? `<small class="muted">Sales in 12 months: ${ins.sells12m}${ins.plannedSellPct != null ? `, ${ins.plannedSellPct}% planned in advance` : ""}. Insiders sell for many reasons (taxes, houses), so sales say much less than buys.</small>` : ""}</div></div>
        ${ins.buys.length ? `<ul class="fd-list">${ins.buys.slice(0, 4).map((b) => `<li><span>${td.esc(b.who)} <small class="muted">${td.esc(b.role)}</small></span><span class="muted">${dateText(b.date)} · ${b.shares.toLocaleString("en-GB")} shares${b.value ? ` · $${Math.round(b.value).toLocaleString("en-GB")}` : ""}</span></li>`).join("")}</ul>` : ""}`;
    }
    if (ff && ff.available) {
      const inst = ff.institutions || {};
      h += `<h4 class="fd-h4">Famous funds that hold it</h4>${ff.famous.length ? `<ul class="fd-list">${ff.famous.map((x) => `<li><span>${td.esc(x.name)} <small class="muted">${td.esc(x.who)}</small></span>${changeBadge(x)}</li>`).join("")}</ul>` : `<p class="muted">None of the 20 famous funds on the <a href="#/funds">Famous funds</a> page holds it.</p>`}
        ${inst.holders ? `<p class="muted fd-foot">All funds that report: ${inst.ownedPct ? td.esc(inst.ownedPct) + " of the shares, " : ""}${(inst.added || 0).toLocaleString("en-GB")} added and ${(inst.cut || 0).toLocaleString("en-GB")} cut last quarter; ${(inst.new || 0).toLocaleString("en-GB")} new, ${(inst.soldOut || 0).toLocaleString("en-GB")} sold out. Filed up to 45 days late: the past, not today.</p>` : ""}`;
    }
    el.innerHTML = h + `<p class="muted fd-foot">Information only: it doesn't change the advice on this page.</p>`;
    if (window.lucide) window.lucide.createIcons();
  }

  window.Funds = { page, stockCard };
})();
