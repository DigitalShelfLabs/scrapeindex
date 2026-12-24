(function () {
  const savedTheme = localStorage.getItem("scrapeindex_theme");
  if (savedTheme) {
    document.documentElement.setAttribute("data-theme", savedTheme);
  } else if (window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches) {
    document.documentElement.setAttribute("data-theme", "dark");
  }
  document.addEventListener("DOMContentLoaded", function () {
    const btn = document.getElementById("theme-toggle");
    if (btn) {
      const syncLabel = function () {
        const dark = document.documentElement.getAttribute("data-theme") === "dark";
        btn.textContent = dark ? "Light mode" : "Dark mode";
      };
      syncLabel();
      btn.addEventListener("click", function () {
        const dark = document.documentElement.getAttribute("data-theme") === "dark";
        const next = dark ? "light" : "dark";
        document.documentElement.setAttribute("data-theme", next);
        localStorage.setItem("scrapeindex_theme", next);
        syncLabel();
      });
    }
    const dataEl = document.getElementById("directory-data");
    if (!dataEl) return;
    const payload = JSON.parse(dataEl.textContent);
    const providers = payload.providers;
    const fx = payload.fx_usd_to_eur || 0.9365;
    const reqInput = document.getElementById("calc-requests");
    const reqRange = document.getElementById("calc-requests-range");
    const jsToggle = document.getElementById("calc-js");
    const diffSelect = document.getElementById("calc-difficulty");
    const targetSelect = document.getElementById("calc-target");
    const sortSelect = document.getElementById("calc-sort");
    const currencySelect = document.getElementById("calc-currency");
    const searchInput = document.getElementById("calc-search");
    const tbody = document.getElementById("provider-table-body");
    const summaryEl = document.getElementById("calc-summary");
    function badgeClass(rate) {
      if (rate >= 0.90) return "badge-good";
      if (rate >= 0.75) return "badge-warn";
      return "badge-bad";
    }
    function fmtMoney(usd, cur) {
      const val = cur === "EUR" ? usd * fx : usd;
      const sym = cur === "EUR" ? "€" : "$";
      if (val >= 100) return sym + Math.round(val).toLocaleString();
      return sym + val.toFixed(2);
    }
    function escHtml(s) {
      return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
    }
    function calcRow(p, reqs, jsOn, diff, target) {
      const targetRow = target && target !== "all" ? p.targets[target] : null;
      const sr = targetRow ? targetRow.sr : p.avg_sr;
      const lat = targetRow ? targetRow.lat : p.avg_lat;
      const benchCost = targetRow && targetRow.cost > 0 ? targetRow.cost : p.avg_bench_cost;
      let effPer1k;
      if (diff === "hard_benchmark" && benchCost > 0) {
        effPer1k = benchCost;
      } else if (diff === "protected" || diff === "hard_benchmark") {
        effPer1k = p.base_cost * (jsOn ? p.js_res_mult : p.res_mult);
      } else {
        effPer1k = p.base_cost * (jsOn ? p.js_mult : 1.0);
      }
      const usageCost = (reqs / 1000.0) * effPer1k;
      const monthlyUsd = (p.starting_usd !== null && reqs > 0) ? Math.max(p.starting_usd, usageCost) : usageCost;
      return { provider: p, sr: sr, lat: lat, effPer1k: effPer1k, monthlyUsd: monthlyUsd };
    }
    function render() {
      const reqs = Math.max(0, parseInt(reqInput.value || "100000", 10) || 0);
      const jsOn = jsToggle.checked;
      const diff = diffSelect.value;
      const target = targetSelect.value;
      const sortBy = sortSelect.value;
      const cur = currencySelect.value;
      const q = (searchInput.value || "").trim().toLowerCase();
      const rows = providers
        .filter(function (p) { return !q || p.name.toLowerCase().indexOf(q) !== -1 || p.tagline.toLowerCase().indexOf(q) !== -1; })
        .map(function (p) { return calcRow(p, reqs, jsOn, diff, target); });
      rows.sort(function (a, b) {
        if (sortBy === "success") return b.sr - a.sr || a.monthlyUsd - b.monthlyUsd;
        if (sortBy === "latency") return a.lat - b.lat;
        if (sortBy === "starting") {
          const sa = a.provider.starting_usd === null ? 999999 : a.provider.starting_usd;
          const sb = b.provider.starting_usd === null ? 999999 : b.provider.starting_usd;
          return sa - sb;
        }
        return a.monthlyUsd - b.monthlyUsd || b.sr - a.sr;
      });
      if (summaryEl) {
        const qualified = rows.filter(function (r) { return r.sr >= 0.85; });
        const bestVal = qualified.length ? qualified.reduce(function (m, r) { return r.monthlyUsd < m.monthlyUsd ? r : m; }, qualified[0]) : rows[0];
        const targetLabel = target === "all" ? "all 20 benchmarked targets" : target;
        summaryEl.textContent = bestVal
          ? "Showing " + rows.length + " APIs for " + reqs.toLocaleString() + " req/mo on " + targetLabel + ". Lowest-cost >=85% reliability pick: " + bestVal.provider.name + " (~" + fmtMoney(bestVal.monthlyUsd, cur) + "/mo, " + (bestVal.sr * 100).toFixed(1) + "% success)."
          : "No matching APIs.";
      }
      tbody.innerHTML = rows.map(function (r) {
        const p = r.provider;
        const startText = p.starting_usd === null ? "See vendor pricing" : (p.starting_usd === 0 ? "PAYG ($0)" : fmtMoney(p.starting_usd, cur) + "/mo");
        const latText = r.lat >= 1000 ? (r.lat / 1000).toFixed(1) + "s" : Math.round(r.lat) + "ms";
        return "<tr>" +
          "<td><strong><a href=\"apis/" + escHtml(p.slug) + "/index.html\">" + escHtml(p.name) + "</a></strong><div style=\"font-size:0.78rem;color:var(--muted);\">" + escHtml(p.free_tier) + "</div></td>" +
          "<td><span class=\"badge " + badgeClass(r.sr) + "\">" + (r.sr * 100).toFixed(1) + "%</span></td>" +
          "<td class=\"mono\">" + latText + "</td>" +
          "<td class=\"mono\">" + fmtMoney(r.effPer1k, cur) + "/1K</td>" +
          "<td class=\"mono\"><strong>" + fmtMoney(r.monthlyUsd, cur) + "/mo</strong></td>" +
          "<td class=\"mono\">" + startText + "</td>" +
          "<td><a class=\"btn\" href=\"" + escHtml(p.affiliate_url) + "\" rel=\"sponsored noopener noreferrer\" target=\"_blank\">Visit &rarr;</a></td>" +
          "</tr>";
      }).join("");
    }
    reqInput.addEventListener("input", function () {
      reqRange.value = Math.min(5000000, Math.max(10000, parseInt(reqInput.value || "100000", 10) || 10000));
      render();
    });
    reqRange.addEventListener("input", function () {
      reqInput.value = reqRange.value;
      render();
    });
    [jsToggle, diffSelect, targetSelect, sortSelect, currencySelect, searchInput].forEach(function (el) {
      el.addEventListener("input", render);
      el.addEventListener("change", render);
    });
    render();
  });
})();
