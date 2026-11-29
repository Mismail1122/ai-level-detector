const symbolSelect = document.getElementById("symbolSelect");
const tfSelect = document.getElementById("tfSelect");
const refreshBtn = document.getElementById("refreshBtn");
const pricePill = document.getElementById("pricePill");
const statusText = document.getElementById("statusText");
const alertBanner = document.getElementById("alertBanner");
const alertBannerMsg = document.getElementById("alertBannerMsg");
const clearAlertBtn = document.getElementById("clearAlertBtn");
const installBtn = document.getElementById("installBtn");

let deferredPrompt = null;
let lastState = null;

if ("serviceWorker" in navigator) {
  window.addEventListener("load", () => {
    navigator.serviceWorker.register("/static/sw.js").catch(() => {});
  });
}

window.addEventListener("beforeinstallprompt", (e) => {
  e.preventDefault();
  deferredPrompt = e;
  installBtn.style.display = "inline-block";
});

installBtn.addEventListener("click", async () => {
  if (!deferredPrompt) return;
  deferredPrompt.prompt();
  await deferredPrompt.userChoice;
  deferredPrompt = null;
  installBtn.style.display = "none";
});

clearAlertBtn.addEventListener("click", () => {
  alertBanner.className = "alert-banner";
  alertBannerMsg.textContent = "ALERTS: Waiting for LONG / SHORT entry trigger...";
});

function fmtPrice(v) {
  if (v === null || v === undefined || Number.isNaN(Number(v))) return "—";
  const num = Number(v);
  if (num >= 100) return num.toLocaleString("en-US", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
  if (num >= 1) return num.toLocaleString("en-US", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return num.toLocaleString("en-US", { minimumFractionDigits: 4, maximumFractionDigits: 4 });
}

function drawChart(candles, levels, livePrice) {
  const canvas = document.getElementById("chartCanvas");
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const rect = canvas.getBoundingClientRect();
  const w = Math.max(300, rect.width || 600);
  const h = Math.max(220, rect.height || 340);
  canvas.width = Math.floor(w * dpr);
  canvas.height = Math.floor(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  ctx.fillStyle = "#121d2b";
  ctx.fillRect(0, 0, w, h);

  if (!candles || candles.length === 0) return;

  const slice = candles.slice(-80);
  const lows = slice.map((c) => c.low);
  const highs = slice.map((c) => c.high);
  let minP = Math.min(...lows, livePrice);
  let maxP = Math.max(...highs, livePrice);
  (levels || []).slice(0, 6).forEach((z) => {
    minP = Math.min(minP, z.low);
    maxP = Math.max(maxP, z.high);
  });
  const pad = Math.max((maxP - minP) * 0.08, livePrice * 0.0005);
  minP -= pad;
  maxP += pad;

  const plotW = w - 74;
  const plotH = h - 24;
  const yScale = (p) => 12 + (1 - (p - minP) / Math.max(maxP - minP, 1e-9)) * (plotH - 12);

  // Draw S/R zones
  (levels || []).slice(0, 6).forEach((z) => {
    const yTop = yScale(z.high);
    const yBot = yScale(z.low);
    const isRes = z.kind === "Resistance";
    ctx.fillStyle = isRes ? "rgba(255, 92, 114, 0.16)" : "rgba(24, 194, 141, 0.16)";
    ctx.fillRect(8, Math.min(yTop, yBot), plotW, Math.max(2, Math.abs(yBot - yTop)));
    ctx.strokeStyle = isRes ? "#ff7180" : "#55e2ad";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(8, yScale(z.mid));
    ctx.lineTo(plotW + 8, yScale(z.mid));
    ctx.stroke();
  });

  // Draw candles
  const step = plotW / slice.length;
  const bodyW = Math.max(2, step * 0.62);
  slice.forEach((c, idx) => {
    const cx = 8 + idx * step + step * 0.5;
    const isBull = c.close >= c.open;
    const col = isBull ? "#26a69a" : "#ef5350";
    ctx.strokeStyle = col;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(cx, yScale(c.high));
    ctx.lineTo(cx, yScale(c.low));
    ctx.stroke();

    const yO = yScale(c.open);
    const yC = yScale(c.close);
    ctx.fillStyle = col;
    ctx.fillRect(cx - bodyW / 2, Math.min(yO, yC), bodyW, Math.max(1.5, Math.abs(yC - yO)));
  });

  // Live price line + right axis tag
  const yLive = yScale(livePrice);
  ctx.strokeStyle = "#ffd54f";
  ctx.setLineDash([4, 3]);
  ctx.beginPath();
  ctx.moveTo(8, yLive);
  ctx.lineTo(plotW + 8, yLive);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = "#2d5a88";
  ctx.fillRect(plotW + 10, yLive - 10, 62, 20);
  ctx.fillStyle = "#ffffff";
  ctx.font = "bold 10px monospace";
  ctx.fillText(fmtPrice(livePrice), plotW + 13, yLive + 3);
}

function renderAll(data) {
  lastState = data;
  const tf = tfSelect.value;
  const tfData = data.timeframes[tf] || data.timeframes["1h"];
  const price = data.price;

  statusText.textContent = `Live • ${data.symbol} • ${data.updated}`;
  pricePill.textContent = `${data.symbol}: ${fmtPrice(price)}`;
  document.getElementById("chartTitle").textContent =
    `${data.symbol} • ${tf} • ${tfData.bias} • ${tfData.structure}`;

  drawChart(tfData.candles, data.mtf_levels, price);

  const plan = data.plan_15m || {};
  const sideCls = (plan.side || "").includes("LONG") ? "bull" : ((plan.side || "").includes("SHORT") ? "bear" : "warn");
  const biasCls = tfData.bias === "BULLISH" ? "bull" : (tfData.bias === "BEARISH" ? "bear" : "warn");
  document.getElementById("marketSummary").innerHTML = `
    <div class="kv"><span class="muted">Bias (${tf})</span><span class="${biasCls}"><strong>${tfData.bias}</strong></span></div>
    <div class="kv"><span class="muted">Structure</span><span>${tfData.structure}</span></div>
    <div class="kv"><span class="muted">Funding / OI</span><span>${(data.funding * 100).toFixed(4)}% / ${Number(data.oi || 0).toLocaleString()}</span></div>
    <div class="kv"><span class="muted">15m Setup</span><span class="${sideCls}"><strong>${plan.side || "WAIT"}</strong> — ${plan.status || ""}</span></div>
    ${plan.sl ? `<div class="kv"><span class="muted">SL / TPs</span><span>SL ${fmtPrice(plan.sl)} | TP1 ${fmtPrice((plan.tps || [])[0])}</span></div>` : ""}
  `;

  const tfOrder = ["1m", "5m", "15m", "1h", "4h", "1d"];
  document.getElementById("tfGrid").innerHTML = tfOrder.map((t) => {
    const b = (data.timeframes[t] || {}).bias || "—";
    const cls = b === "BULLISH" ? "bull" : (b === "BEARISH" ? "bear" : "warn");
    return `<div class="tf-pill"><span>${t}</span><span class="${cls}">${b}</span></div>`;
  }).join("");

  const zones = (data.mtf_levels || []).slice(0, 6);
  document.getElementById("zonesBox").innerHTML = zones.length
    ? zones.map((z) => {
        const cls = z.kind === "Resistance" ? "bear" : "bull";
        return `<div class="zone-row">
          <span class="${cls}"><strong>${z.kind === "Resistance" ? "R" : "S"}</strong> ${fmtPrice(z.low)}–${fmtPrice(z.high)}</span>
          <span class="muted">${z.grade} • ${z.tf_label}</span>
        </div>`;
      }).join("")
    : `<div class="muted" style="font-size:12px;">No nearby S/R zones.</div>`;

  const alerts = data.alerts || [];
  if (alerts.length > 0) {
    const latest = alerts[0];
    alertBanner.className = "alert-banner " + (latest.detail.includes("LONG") ? "long" : (latest.detail.includes("SHORT") ? "short" : ""));
    alertBannerMsg.textContent = `[${latest.timestamp.split(" ").pop()}] ${latest.symbol} ${latest.tf} @ ${fmtPrice(latest.price)} — ${latest.detail}`;
    document.getElementById("alertsBox").innerHTML = alerts.slice(0, 6).map((a) =>
      `<div class="kv"><span><strong>${a.symbol}</strong> ${a.tf} @ ${fmtPrice(a.price)}</span><span class="warn">${a.detail}</span></div>`
    ).join("");
  }
}

async function fetchMarket() {
  refreshBtn.disabled = true;
  statusText.textContent = "Updating…";
  try {
    const sym = symbolSelect.value;
    const res = await fetch(`/api/market?symbol=${encodeURIComponent(sym)}`);
    if (!res.ok) throw new Error("Network response error");
    const json = await res.json();
    renderAll(json);
  } catch (err) {
    statusText.textContent = "Offline / Retry";
  } finally {
    refreshBtn.disabled = false;
  }
}

symbolSelect.addEventListener("change", fetchMarket);
tfSelect.addEventListener("change", () => { if (lastState) renderAll(lastState); });
refreshBtn.addEventListener("click", fetchMarket);
window.addEventListener("resize", () => { if (lastState) renderAll(lastState); });

fetchMarket();
setInterval(fetchMarket, 30000);
