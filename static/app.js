const symbolSelect = document.getElementById("symbolSelect");
const tfSelect = document.getElementById("tfSelect");
const refreshBtn = document.getElementById("refreshBtn");
const pricePill = document.getElementById("pricePill");
const statusText = document.getElementById("statusText");
const alertBanner = document.getElementById("alertBanner");
const alertBannerMsg = document.getElementById("alertBannerMsg");
const clearAlertBtn = document.getElementById("clearAlertBtn");
const installBtn = document.getElementById("installBtn");

const chkEmas = document.getElementById("chkEmas");
const chkAlert = document.getElementById("chkAlert");
const chkLiq = document.getElementById("chkLiq");
const chkSr = document.getElementById("chkSr");
const resetBtn = document.getElementById("resetBtn");
const reportBtn = document.getElementById("reportBtn");
const pngBtn = document.getElementById("pngBtn");
const reportBox = document.getElementById("reportBox");
const chartCanvas = document.getElementById("chartCanvas");

let deferredPrompt = null;
let lastState = null;

// Interactive chart state (pan, zoom, crosshair)
let viewCount = 80;       // number of visible candles (zoom level)
let panOffset = 0;       // candles shifted back from latest candle
let isDragging = false;
let dragStartX = 0;
let dragStartPan = 0;
let lastTouchDist = null;
let pointerPos = null;     // { x, y } relative to canvas CSS box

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

function calcEMA(values, period) {
  if (!values || values.length === 0) return [];
  const k = 2 / (period + 1);
  const out = [values[0]];
  for (let i = 1; i < values.length; i++) {
    out.push(values[i] * k + out[i - 1] * (1 - k));
  }
  return out;
}

function calcLiquidityLevels(candles) {
  if (!candles || candles.length < 7) return { bsl: [], ssl: [] };
  const bsl = [];
  const ssl = [];
  for (let i = 3; i < candles.length - 3; i++) {
    const h = candles[i].high;
    const l = candles[i].low;
    const leftH = candles.slice(i - 3, i).every((x) => h > x.high);
    const rightH = candles.slice(i + 1, i + 4).every((x) => h > x.high);
    if (leftH && rightH) bsl.push(h);

    const leftL = candles.slice(i - 3, i).every((x) => l < x.low);
    const rightL = candles.slice(i + 1, i + 4).every((x) => l < x.low);
    if (leftL && rightL) ssl.push(l);
  }
  return {
    bsl: bsl.slice(-3),
    ssl: ssl.slice(-3)
  };
}

function getVisibleCandles(allCandles) {
  if (!allCandles || allCandles.length === 0) {
    return { slice: [], startIdx: 0, endIdx: 0 };
  }
  const total = allCandles.length;
  const count = Math.max(20, Math.min(viewCount, total));
  const maxPan = Math.max(0, total - count);
  panOffset = Math.max(0, Math.min(panOffset, maxPan));

  const endIdx = total - panOffset;
  const startIdx = Math.max(0, endIdx - count);
  return {
    slice: allCandles.slice(startIdx, endIdx),
    startIdx,
    endIdx
  };
}

function drawChart(candles, levels, livePrice, plan) {
  const ctx = chartCanvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const rect = chartCanvas.getBoundingClientRect();
  const w = Math.max(300, rect.width || 600);
  const h = Math.max(240, rect.height || 360);
  chartCanvas.width = Math.floor(w * dpr);
  chartCanvas.height = Math.floor(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  ctx.fillStyle = "#121d2b";
  ctx.fillRect(0, 0, w, h);

  if (!candles || candles.length === 0) return;

  const { slice, startIdx } = getVisibleCandles(candles);
  if (!slice.length) return;

  // Compute EMAs over full series so visible EMA is accurate at startIdx
  const fullCloses = candles.map((c) => c.close);
  const fullEma20 = calcEMA(fullCloses, 20);
  const fullEma50 = calcEMA(fullCloses, 50);
  const ema20 = fullEma20.slice(startIdx, startIdx + slice.length);
  const ema50 = fullEma50.slice(startIdx, startIdx + slice.length);
  const liq = calcLiquidityLevels(slice);

  const lows = slice.map((c) => c.low);
  const highs = slice.map((c) => c.high);
  let minP = Math.min(...lows, livePrice);
  let maxP = Math.max(...highs, livePrice);

  if (chkSr.checked) {
    (levels || []).slice(0, 6).forEach((z) => {
      minP = Math.min(minP, z.low);
      maxP = Math.max(maxP, z.high);
    });
  }
  if (chkLiq.checked) {
    liq.bsl.forEach((p) => { maxP = Math.max(maxP, p); });
    liq.ssl.forEach((p) => { minP = Math.min(minP, p); });
  }
  if (chkAlert.checked && plan && plan.sl) {
    minP = Math.min(minP, plan.sl, ...(plan.tps || []));
    maxP = Math.max(maxP, plan.sl, ...(plan.tps || []));
  }

  const pad = Math.max((maxP - minP) * 0.08, livePrice * 0.0005);
  minP -= pad;
  maxP += pad;

  const plotW = w - 78;
  const plotH = h - 24;
  const priceRange = Math.max(maxP - minP, 1e-9);
  const yScale = (p) => 12 + (1 - (p - minP) / priceRange) * (plotH - 12);
  const yToPrice = (y) => minP + (1 - (y - 12) / Math.max(plotH - 12, 1)) * priceRange;

  // 1. S/R zones
  if (chkSr.checked) {
    (levels || []).slice(0, 6).forEach((z) => {
      const yTop = yScale(z.high);
      const yBot = yScale(z.low);
      const isRes = z.kind === "Resistance";
      ctx.fillStyle = isRes ? "rgba(255, 92, 114, 0.15)" : "rgba(24, 194, 141, 0.15)";
      ctx.fillRect(8, Math.min(yTop, yBot), plotW, Math.max(2, Math.abs(yBot - yTop)));
      ctx.strokeStyle = isRes ? "#ff7180" : "#55e2ad";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(8, yScale(z.mid));
      ctx.lineTo(plotW + 8, yScale(z.mid));
      ctx.stroke();
    });
  }

  // 2. BSL / SSL liquidity lines
  if (chkLiq.checked) {
    ctx.save();
    ctx.setLineDash([5, 4]);
    liq.bsl.forEach((p) => {
      const y = yScale(p);
      ctx.strokeStyle = "#b39ddb";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(8, y);
      ctx.lineTo(plotW + 8, y);
      ctx.stroke();
      ctx.fillStyle = "#b39ddb";
      ctx.font = "bold 10px sans-serif";
      ctx.fillText("BSL", 12, y - 3);
    });
    liq.ssl.forEach((p) => {
      const y = yScale(p);
      ctx.strokeStyle = "#80cbc4";
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      ctx.moveTo(8, y);
      ctx.lineTo(plotW + 8, y);
      ctx.stroke();
      ctx.fillStyle = "#80cbc4";
      ctx.font = "bold 10px sans-serif";
      ctx.fillText("SSL", 12, y - 3);
    });
    ctx.restore();
  }

  // 3. Candles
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

  // 4. EMAs (EMA20 & EMA50)
  if (chkEmas.checked) {
    ctx.lineWidth = 1.5;
    ctx.strokeStyle = "#56ccf2";
    ctx.beginPath();
    ema20.forEach((val, idx) => {
      const x = 8 + idx * step + step * 0.5;
      const y = yScale(val);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();

    ctx.strokeStyle = "#f2994a";
    ctx.beginPath();
    ema50.forEach((val, idx) => {
      const x = 8 + idx * step + step * 0.5;
      const y = yScale(val);
      if (idx === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }

  // 5. Alert SL / TP lines
  if (chkAlert.checked && plan && plan.sl) {
    const ySl = yScale(plan.sl);
    ctx.strokeStyle = "#ff5252";
    ctx.lineWidth = 1.2;
    ctx.beginPath();
    ctx.moveTo(8, ySl);
    ctx.lineTo(plotW + 8, ySl);
    ctx.stroke();
    ctx.fillStyle = "#ff8a80";
    ctx.font = "bold 10px sans-serif";
    ctx.fillText("SL", 12, ySl - 3);

    if (plan.tps && plan.tps[0]) {
      const yTp = yScale(plan.tps[0]);
      ctx.strokeStyle = "#00e676";
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(8, yTp);
      ctx.lineTo(plotW + 8, yTp);
      ctx.stroke();
      ctx.fillStyle = "#69f0ae";
      ctx.fillText("TP1", 12, yTp - 3);
    }
  }

  // 6. Live price line + right axis tag
  const yLive = yScale(livePrice);
  ctx.strokeStyle = "#ffd54f";
  ctx.setLineDash([4, 3]);
  ctx.beginPath();
  ctx.moveTo(8, yLive);
  ctx.lineTo(plotW + 8, yLive);
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = "#2d5a88";
  ctx.fillRect(plotW + 10, yLive - 10, 66, 20);
  ctx.fillStyle = "#ffffff";
  ctx.font = "bold 10px monospace";
  ctx.fillText(fmtPrice(livePrice), plotW + 13, yLive + 3);

  // 7. Crosshair & candle readout
  if (pointerPos && pointerPos.x >= 8 && pointerPos.x <= plotW + 8 && pointerPos.y >= 12 && pointerPos.y <= plotH) {
    const px = pointerPos.x;
    const py = pointerPos.y;
    const hoveredPrice = yToPrice(py);
    const candleIdx = Math.max(0, Math.min(slice.length - 1, Math.floor((px - 8) / step)));
    const hc = slice[candleIdx];

    ctx.save();
    ctx.strokeStyle = "rgba(226, 238, 248, 0.45)";
    ctx.setLineDash([3, 3]);
    ctx.lineWidth = 1;

    ctx.beginPath();
    ctx.moveTo(px, 12);
    ctx.lineTo(px, plotH);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(8, py);
    ctx.lineTo(plotW + 8, py);
    ctx.stroke();
    ctx.setLineDash([]);

    // Right-axis price badge for crosshair
    ctx.fillStyle = "#37474f";
    ctx.fillRect(plotW + 10, py - 10, 66, 20);
    ctx.fillStyle = "#ffd54f";
    ctx.font = "bold 10px monospace";
    ctx.fillText(fmtPrice(hoveredPrice), plotW + 13, py + 3);

    // Top-left OHLC readout pill
    if (hc) {
      const infoText = `O: ${fmtPrice(hc.open)}  H: ${fmtPrice(hc.high)}  L: ${fmtPrice(hc.low)}  C: ${fmtPrice(hc.close)}  |  Zoom: ${slice.length}`;
      ctx.font = "11px monospace";
      const boxW = Math.min(plotW - 16, ctx.measureText(infoText).width + 14);
      ctx.fillStyle = "rgba(11, 17, 26, 0.88)";
      ctx.fillRect(12, 14, boxW, 20);
      ctx.fillStyle = "#e6eef8";
      ctx.fillText(infoText, 18, 28, boxW - 10);
    }
    ctx.restore();
  }
}

function redrawFromCache() {
  if (!lastState) return;
  const tf = tfSelect.value;
  const tfData = (lastState.timeframes && (lastState.timeframes[tf] || lastState.timeframes["1h"])) || { candles: [] };
  drawChart(tfData.candles, lastState.mtf_levels, lastState.price, lastState.plan_15m || {});
}

// Mouse pan, zoom & crosshair events
chartCanvas.addEventListener("mousedown", (e) => {
  const rect = chartCanvas.getBoundingClientRect();
  isDragging = true;
  dragStartX = e.clientX - rect.left;
  dragStartPan = panOffset;
});

window.addEventListener("mousemove", (e) => {
  const rect = chartCanvas.getBoundingClientRect();
  const x = e.clientX - rect.left;
  const y = e.clientY - rect.top;

  if (x >= 0 && x <= rect.width && y >= 0 && y <= rect.height) {
    pointerPos = { x, y };
  } else if (!isDragging) {
    pointerPos = null;
  }

  if (isDragging && lastState) {
    const tf = tfSelect.value;
    const candles = (((lastState.timeframes || {})[tf] || {}).candles) || [];
    const plotW = Math.max(100, rect.width - 78);
    const visibleLen = Math.max(20, Math.min(viewCount, candles.length || 80));
    const pxPerCandle = plotW / visibleLen;
    const dx = x - dragStartX;
    // Dragging right moves back into historical candles (increase panOffset)
    panOffset = Math.round(dragStartPan + dx / Math.max(pxPerCandle, 2));
    redrawFromCache();
  } else if (pointerPos && lastState) {
    redrawFromCache();
  }
});

window.addEventListener("mouseup", () => {
  isDragging = false;
});

chartCanvas.addEventListener("mouseleave", () => {
  if (!isDragging) {
    pointerPos = null;
    redrawFromCache();
  }
});

chartCanvas.addEventListener("wheel", (e) => {
  e.preventDefault();
  if (!lastState) return;
  const stepZoom = e.deltaY < 0 ? -10 : 10;
  viewCount = Math.max(20, Math.min(120, viewCount + stepZoom));
  redrawFromCache();
}, { passive: false });

// Touch pan, pinch-zoom & crosshair events (mobile)
chartCanvas.addEventListener("touchstart", (e) => {
  const rect = chartCanvas.getBoundingClientRect();
  if (e.touches.length === 1) {
    const t = e.touches[0];
    const x = t.clientX - rect.left;
    const y = t.clientY - rect.top;
    isDragging = true;
    dragStartX = x;
    dragStartPan = panOffset;
    pointerPos = { x, y };
    lastTouchDist = null;
  } else if (e.touches.length === 2) {
    isDragging = false;
    const dx = e.touches[0].clientX - e.touches[1].clientX;
    const dy = e.touches[0].clientY - e.touches[1].clientY;
    lastTouchDist = Math.hypot(dx, dy);
  }
}, { passive: true });

chartCanvas.addEventListener("touchmove", (e) => {
  if (!lastState) return;
  const rect = chartCanvas.getBoundingClientRect();
  if (e.touches.length === 1 && isDragging) {
    e.preventDefault();
    const t = e.touches[0];
    const x = t.clientX - rect.left;
    const y = t.clientY - rect.top;
    pointerPos = { x, y };

    const tf = tfSelect.value;
    const candles = (((lastState.timeframes || {})[tf] || {}).candles) || [];
    const plotW = Math.max(100, rect.width - 78);
    const visibleLen = Math.max(20, Math.min(viewCount, candles.length || 80));
    const pxPerCandle = plotW / visibleLen;
    const dx = x - dragStartX;
    panOffset = Math.round(dragStartPan + dx / Math.max(pxPerCandle, 2));
    redrawFromCache();
  } else if (e.touches.length === 2 && lastTouchDist) {
    e.preventDefault();
    const dx = e.touches[0].clientX - e.touches[1].clientX;
    const dy = e.touches[0].clientY - e.touches[1].clientY;
    const dist = Math.hypot(dx, dy);
    const delta = lastTouchDist - dist;
    if (Math.abs(delta) > 6) {
      viewCount = Math.max(20, Math.min(120, viewCount + (delta > 0 ? 6 : -6)));
      lastTouchDist = dist;
      redrawFromCache();
    }
  }
}, { passive: false });

chartCanvas.addEventListener("touchend", () => {
  isDragging = false;
  lastTouchDist = null;
});

function renderAll(data) {
  lastState = data;
  const tf = tfSelect.value;
  const tfData = (data.timeframes && (data.timeframes[tf] || data.timeframes["1h"])) || {
    bias: "NEUTRAL / MIXED",
    structure: "—",
    candles: []
  };
  const price = data.price;
  const plan = data.plan_15m || {};

  statusText.className = "status-live";
  statusText.textContent = `Live • ${data.symbol} • ${data.updated}`;
  pricePill.textContent = `${data.symbol}: ${fmtPrice(price)}`;
  document.getElementById("chartTitle").textContent =
    `${data.symbol} • ${tf} • ${tfData.bias} • ${tfData.structure}`;

  drawChart(tfData.candles, data.mtf_levels, price, plan);

  const sideCls = (plan.side || "").includes("LONG") ? "bull" : ((plan.side || "").includes("SHORT") ? "bear" : "warn");
  const biasCls = tfData.bias === "BULLISH" ? "bull" : (tfData.bias === "BEARISH" ? "bear" : "warn");
  document.getElementById("marketSummary").innerHTML = `
    <div class="kv"><span class="muted">Bias (${tf})</span><span class="${biasCls}"><strong>${tfData.bias}</strong></span></div>
    <div class="kv"><span class="muted">Structure</span><span>${tfData.structure}</span></div>
    <div class="kv"><span class="muted">Funding / OI</span><span>${(Number(data.funding || 0) * 100).toFixed(4)}% / ${Number(data.oi || 0).toLocaleString()}</span></div>
    <div class="kv"><span class="muted">15m Setup</span><span class="${sideCls}"><strong>${plan.side || "WAIT"}</strong> — ${plan.status || ""}</span></div>
    ${plan.sl ? `<div class="kv"><span class="muted">SL / TPs</span><span>SL ${fmtPrice(plan.sl)} | TP1 ${fmtPrice((plan.tps || [])[0])}</span></div>` : ""}
  `;

  const tfOrder = ["1m", "5m", "15m", "1h", "4h", "1d"];
  document.getElementById("tfGrid").innerHTML = tfOrder.map((t) => {
    const b = ((data.timeframes && data.timeframes[t]) || {}).bias || "—";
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

  const sdZones = [...(tfData.supports || []), ...(tfData.resistances || [])].slice(0, 5);
  document.getElementById("sdZonesBox").innerHTML = sdZones.length
    ? sdZones.map((z) => {
        const isSup = z.kind === "Support";
        return `<div class="zone-row">
          <span class="${isSup ? "bull" : "bear"}"><strong>${isSup ? "Demand" : "Supply"}</strong> ${fmtPrice(z.low)} – ${fmtPrice(z.high)}</span>
          <span class="muted">Mid ${fmtPrice(z.mid)}</span>
        </div>`;
      }).join("")
    : `<div class="muted" style="font-size:12px;">No active supply/demand zones.</div>`;

  const alerts = data.alerts || [];
  if (alerts.length > 0 && chkAlert.checked) {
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
  statusText.className = "status-off";
  statusText.textContent = "Updating…";
  try {
    const sym = symbolSelect.value;
    const res = await fetch(`/api/market?symbol=${encodeURIComponent(sym)}`);
    if (!res.ok) throw new Error("Network response error");
    const json = await res.json();
    renderAll(json);
  } catch (err) {
    statusText.className = "status-off";
    statusText.textContent = "Offline / Retry";
  } finally {
    refreshBtn.disabled = false;
  }
}

[chkEmas, chkAlert, chkLiq, chkSr].forEach((el) => {
  el.addEventListener("change", () => {
    if (lastState) renderAll(lastState);
  });
});

resetBtn.addEventListener("click", () => {
  symbolSelect.value = "BTCUSDT";
  tfSelect.value = "1h";
  viewCount = 80;
  panOffset = 0;
  pointerPos = null;
  chkEmas.checked = true;
  chkAlert.checked = true;
  chkLiq.checked = true;
  chkSr.checked = true;
  reportBox.style.display = "none";
  fetchMarket();
});

reportBtn.addEventListener("click", () => {
  if (!lastState) return;
  const tf = tfSelect.value;
  const tfData = (lastState.timeframes && lastState.timeframes[tf]) || {};
  const plan = lastState.plan_15m || {};
  const lines = [
    `Symbol: ${lastState.symbol} | Price: ${fmtPrice(lastState.price)} | Time: ${lastState.updated}`,
    `TF (${tf}) Bias: ${tfData.bias || "—"} | Structure: ${tfData.structure || "—"}`,
    `15m Plan: ${plan.side || "WAIT"} (${plan.status || "—"})`,
    plan.sl ? `SL: ${fmtPrice(plan.sl)} | TP1: ${fmtPrice((plan.tps || [])[0])}` : "SL/TP: Not active",
    `Top S/R Zones: ${((lastState.mtf_levels || []).slice(0, 3).map((z) => `${z.kind[0]} ${fmtPrice(z.low)}-${fmtPrice(z.high)} (${z.tf_label})`).join(" | ")) || "None"}`
  ];
  reportBox.textContent = lines.join("\n");
  reportBox.style.display = reportBox.style.display === "none" ? "block" : "none";
});

pngBtn.addEventListener("click", () => {
  const link = document.createElement("a");
  link.download = `${symbolSelect.value}_${tfSelect.value}_chart.png`;
  link.href = chartCanvas.toDataURL("image/png");
  link.click();
});

symbolSelect.addEventListener("change", () => {
  panOffset = 0;
  fetchMarket();
});
tfSelect.addEventListener("change", () => {
  panOffset = 0;
  if (lastState) renderAll(lastState);
});
refreshBtn.addEventListener("click", fetchMarket);
window.addEventListener("resize", () => { if (lastState) renderAll(lastState); });

fetchMarket();
setInterval(fetchMarket, 30000);
