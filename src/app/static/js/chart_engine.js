// High-FPS Canvas 2D renderer: ResizeObserver zero-reflow geometry, 1D/1W/1M/1Q, 23/5 intraday, and O(N) grid panes.
import {
  $,
  callbacks,
  DEFAULT_SPAN_BY_TF,
  formatPrice,
  formatVol,
  FUTURE_SLOTS_BY_TF,
  getThemeColors,
  MA_PRESETS,
  OVERLAY_COLORS,
  state,
} from './state.js';
import {
  drawAiDrawingsOverlay,
  drawFutureHorizonOverlay,
  drawPinsOverlay,
  drawRiskLinesOverlay,
  drawStrategyAndReplayOverlays,
  hitDrawingHandleAt,
  hitFutureChipAt,
  hitPinAt,
  hitRiskLineAt,
} from './chart_overlays.js';

export function setupChartResizeObserver() {
  const stage = $('singleChartStage');
  const kCanvas = $('kCanvas');
  const crossCanvas = $('crosshairCanvas');
  if (!stage || !kCanvas || !crossCanvas) return;

  const syncSize = () => {
    const w = stage.clientWidth || 720;
    const h = stage.clientHeight || 420;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    state.crosshairGeo = { w, h, dpr };
    for (const cv of [kCanvas, crossCanvas]) {
      cv.width = Math.round(w * dpr);
      cv.height = Math.round(h * dpr);
      cv.style.width = `${w}px`;
      cv.style.height = `${h}px`;
    }
    callbacks.renderBaseChart();
    callbacks.renderCrosshairOverlay();
    if (state.gridLayout !== '1x1') callbacks.renderPaneGrid();
  };

  if (typeof ResizeObserver !== 'undefined') {
    const ro = new ResizeObserver(syncSize);
    ro.observe(stage);
  }
  window.addEventListener('resize', syncSize, { passive: true });
  syncSize();
}

export function calcMaSeries(bars, period) {
  const out = new Array(bars.length).fill(null);
  let sum = 0;
  for (let i = 0; i < bars.length; i += 1) {
    sum += Number(bars[i].close);
    if (i >= period) sum -= Number(bars[i - period].close);
    if (i >= period - 1) out[i] = sum / period;
  }
  return out;
}

export function resetVisibleWindowToDefault() {
  const n = state.bars.length;
  const span = DEFAULT_SPAN_BY_TF[state.tf] || 68;
  state.visibleEndIdx = n;
  state.visibleStartIdx = Math.max(0, n - span);
}

function positionLivePulse(x, y, up) {
  const el = $('livePulseMarker');
  if (!el) return;
  if (!Number.isFinite(x) || !Number.isFinite(y)) {
    el.style.display = 'none';
    return;
  }
  el.style.display = 'block';
  el.style.left = `${x}px`;
  el.style.top = `${y}px`;
  el.classList.toggle('is-down', !up);
}

function etSessionLabelFromClock(hh, mm) {
  const mins = hh * 60 + mm;
  if (mins >= 240 && mins < 570) return '盘前';
  if (mins >= 570 && mins < 960) return '常规盘中';
  if (mins >= 960 && mins < 1200) return '盘后';
  if (mins >= 1200 && mins < 1260) return '休市清算';
  return '夜盘(23/5)';
}

// 为什么这么写：分时要一眼分清夜盘/盘前/盘中/盘后，否则用户分不清"这段没成交"和"价格没动"。
// 用浏览器自带的 Intl 时区库换算美东时间（不引第三方依赖），按相邻点的时段变化切段，
// 而不是按固定像素画死格子——点变稀疏或跨日、跨冬夏令时都不会错位。
const ET_CLOCK = new Intl.DateTimeFormat('en-US', {
  timeZone: 'America/New_York',
  hour: '2-digit',
  minute: '2-digit',
  hour12: false,
});

function etMinutes(ts) {
  const parts = ET_CLOCK.formatToParts(new Date(Number(ts) * 1000));
  const hour = Number((parts.find((p) => p.type === 'hour') || {}).value || 0) % 24;
  const minute = Number((parts.find((p) => p.type === 'minute') || {}).value || 0);
  return hour * 60 + minute;
}

function sessionOf(ts) {
  const m = etMinutes(ts);
  if (m >= 570 && m < 960) return 'regular';
  if (m >= 960 && m < 1200) return 'after';
  if (m >= 240 && m < 570) return 'pre';
  return 'night';
}

const SESSION_META = {
  night: { key: 'sessionNight', label: '夜盘' },
  pre: { key: 'sessionPre', label: '盘前' },
  regular: { key: 'sessionRegular', label: '盘中' },
  after: { key: 'sessionAfter', label: '盘后' },
};

function drawIntradaySessionBands(ctx, pts, xOfTs, plotLeft, plotRight, plotTop, plotBottom, tc) {
  if (!pts.length) return;
  const runs = [];
  let current = sessionOf(pts[0].ts);
  let startTs = pts[0].ts;
  for (let i = 1; i < pts.length; i += 1) {
    const kind = sessionOf(pts[i].ts);
    if (kind !== current) {
      runs.push({ kind: current, from: startTs, to: pts[i].ts });
      current = kind;
      startTs = pts[i].ts;
    }
  }
  runs.push({ kind: current, from: startTs, to: pts[pts.length - 1].ts });

  ctx.save();
  for (const run of runs) {
    const x0 = Math.max(plotLeft, xOfTs(run.from));
    const x1 = Math.min(plotRight, xOfTs(run.to));
    if (x1 - x0 < 1) continue;
    ctx.fillStyle = tc[SESSION_META[run.kind].key];
    ctx.fillRect(x0, plotTop, x1 - x0, plotBottom - plotTop);
  }
  ctx.font = '10px system-ui, sans-serif';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'top';
  for (const run of runs) {
    const x0 = Math.max(plotLeft, xOfTs(run.from));
    const x1 = Math.min(plotRight, xOfTs(run.to));
    if (x1 - x0 < 42) continue;
    ctx.fillStyle = tc.axisText;
    ctx.fillText(SESSION_META[run.kind].label, (x0 + x1) / 2, plotTop + 4);
  }
  ctx.restore();
}

function renderIntradayChart(kCanvas, ctx, w, h) {
  const tc = getThemeColors();
  const payload = state.intraday || {};
  const pts = payload.points || [];
  const hud = $('ohlcHud');
  const shortSym = String(state.symbol || '').replace(/^US:|^OKX:/, '');
  if (!pts.length) {
    positionLivePulse(NaN, NaN, true);
    ctx.fillStyle = tc.axisText;
    ctx.font = '13px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('分时数据加载中或当前休市无新增成交...', w / 2, h / 2);
    if (hud) hud.textContent = `${shortSym} · 分时`;
    state.lastView = null;
    return;
  }

  const padLeft = 18;
  const padRight = 72;
  const padTop = 34;
  const padBottom = 26;
  const plotLeft = padLeft;
  const plotRight = w - padRight;
  const plotTop = padTop;
  const plotBottom = h - padBottom;
  const plotW = Math.max(40, plotRight - plotLeft);
  const plotH = Math.max(40, plotBottom - plotTop);

  const prevClose = Number(payload.prev_close || pts[0].price);
  const lastPrice = Number(payload.last_price || pts[pts.length - 1].price);
  let pMin = Math.min(prevClose, ...pts.map((p) => Number(p.price)));
  let pMax = Math.max(prevClose, ...pts.map((p) => Number(p.price)));
  const span = Math.max(0.01, (pMax - pMin) * 0.14);
  pMin -= span;
  pMax += span;
  const priceY = (p) => plotBottom - ((p - pMin) / Math.max(1e-9, pMax - pMin)) * plotH;

  const tMin = Number(pts[0].ts);
  const tMax = Math.max(tMin + 60, Number(pts[pts.length - 1].ts));
  const xOfTs = (ts) => plotLeft + ((ts - tMin) / (tMax - tMin)) * plotW;

  // 先铺时段底色，再画网格与价格线，保证底色永远在最低层。
  drawIntradaySessionBands(ctx, pts, xOfTs, plotLeft, plotRight, plotTop, plotBottom, tc);

  // Gridlines & price axis
  ctx.strokeStyle = tc.grid;
  ctx.lineWidth = 1;
  ctx.font = '10.5px ui-monospace, monospace';
  ctx.fillStyle = tc.axisText;
  ctx.textAlign = 'left';
  for (let i = 0; i <= 4; i += 1) {
    const val = pMin + ((pMax - pMin) * i) / 4;
    const y = priceY(val);
    ctx.beginPath();
    ctx.moveTo(plotLeft, y);
    ctx.lineTo(plotRight, y);
    ctx.stroke();
    ctx.fillText(`$${formatPrice(val)}`, plotRight + 6, y + 3);
  }

  // Prev-close baseline
  const baseY = priceY(prevClose);
  ctx.save();
  ctx.strokeStyle = 'rgba(148,163,184,0.45)';
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(plotLeft, baseY);
  ctx.lineTo(plotRight, baseY);
  ctx.stroke();
  ctx.restore();

  const up = lastPrice >= prevClose;
  const col = up ? tc.up : tc.down;
  const gradRgb = col === tc.up ? '16,185,129' : '239,68,68';

  ctx.save();
  ctx.beginPath();
  pts.forEach((p, idx) => {
    const x = xOfTs(Number(p.ts));
    const y = priceY(Number(p.price));
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.strokeStyle = col;
  ctx.lineWidth = 2;
  ctx.stroke();

  const lastX = xOfTs(Number(pts[pts.length - 1].ts));
  const firstX = xOfTs(Number(pts[0].ts));
  const lastY = priceY(lastPrice);
  ctx.lineTo(lastX, plotBottom);
  ctx.lineTo(firstX, plotBottom);
  ctx.closePath();
  const grad = ctx.createLinearGradient(0, plotTop, 0, plotBottom);
  grad.addColorStop(0, `rgba(${gradRgb}, 0.24)`);
  grad.addColorStop(1, `rgba(${gradRgb}, 0.01)`);
  ctx.fillStyle = grad;
  ctx.fill();
  ctx.restore();

  // X-axis ET / UTC timestamps
  ctx.fillStyle = tc.axisText;
  ctx.font = '10.5px ui-monospace, monospace';
  ctx.textAlign = 'center';
  const isCrypto = String(state.symbol || '').startsWith('OKX:');
  const tz = isCrypto ? 'UTC' : 'America/New_York';
  const fmt = new Intl.DateTimeFormat('en-US', { timeZone: tz, hour: '2-digit', minute: '2-digit', hour12: false });
  for (let k = 0; k <= 4; k += 1) {
    const ts = Math.round(tMin + ((tMax - tMin) * k) / 4);
    const label = fmt.format(new Date(ts * 1000)) + (isCrypto ? 'Z' : '');
    ctx.fillText(label, xOfTs(ts), h - 8);
  }

  positionLivePulse(lastX, lastY, up);
  const pct = prevClose > 0 ? ((lastPrice - prevClose) / prevClose) * 100 : 0;
  if (hud) {
    hud.textContent = `${shortSym} · 分时  $${formatPrice(lastPrice)}  (${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%)  昨收 $${formatPrice(prevClose)}`;
  }

  state.lastView = {
    isIntraday: true,
    isCrypto,
    tz,
    pts,
    prevClose,
    xOfTs,
    priceY,
    plotLeft,
    plotRight,
    plotTop,
    plotBottom,
  };
}

export function renderBaseChart() {
  const kCanvas = $('kCanvas');
  if (!kCanvas) return;
  const ctx = kCanvas.getContext('2d');
  if (!ctx) return;
  const { w, h, dpr } = state.crosshairGeo;
  if (!w || !h) return;

  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const tc = getThemeColors();
  ctx.fillStyle = tc.bgCanvas;
  ctx.fillRect(0, 0, w, h);

  if (state.chartMode === 'intraday') {
    renderIntradayChart(kCanvas, ctx, w, h);
    return;
  }

  const allBars = state.bars || [];
  if (!allBars.length) {
    positionLivePulse(NaN, NaN, true);
    state.lastView = null;
    return;
  }

  const start = Math.max(0, Math.min(allBars.length - 1, state.visibleStartIdx || 0));
  const end = Math.max(start + 1, Math.min(allBars.length, state.visibleEndIdx || allBars.length));
  const visibleBars = allBars.slice(start, end);
  const visibleLen = visibleBars.length;
  const hasCompare = Boolean(state.compareOverlays && state.compareOverlays.overlays && state.compareOverlays.overlays.length);
  const futureSlots = hasCompare ? 0 : (FUTURE_SLOTS_BY_TF[state.tf] || 0);
  const totalSlots = visibleLen + futureSlots;

  const padLeft = 18;
  const padRight = 72;
  const padTop = 34;
  const volRatio = hasCompare ? 0 : 0.17;
  const padBottom = 26;
  const usableH = Math.max(80, h - padTop - padBottom);
  const plotH = usableH * (1 - volRatio);
  const plotTop = padTop;
  const plotBottom = padTop + plotH;
  const volTop = plotBottom + 8;
  const volBottom = h - padBottom;
  const plotLeft = padLeft;
  const plotRight = w - padRight;
  const plotW = Math.max(60, plotRight - plotLeft);
  const slotW = plotW / Math.max(1, totalSlots);
  const barW = Math.max(2, Math.min(18, slotW * 0.68));
  const xAtVis = (i) => padLeft + (i + 0.5) * slotW;

  const hud = $('ohlcHud');
  const shortSym = String(state.symbol || '').replace(/^US:|^OKX:/, '');

  if (hasCompare) {
    // 0% normalized comparison mode
    const primary = state.compareOverlays.primary || [];
    const overlays = state.compareOverlays.overlays || [];
    const pSlice = primary.slice(Math.max(0, primary.length - visibleLen));
    const vals = [];
    for (const p of pSlice) vals.push(Number(p.pct || 0));
    for (const ov of overlays) {
      const oSlice = (ov.series || []).slice(Math.max(0, (ov.series || []).length - visibleLen));
      for (const p of oSlice) if (p.pct != null) vals.push(Number(p.pct));
    }
    const minPct = Math.min(-2, ...vals);
    const maxPct = Math.max(2, ...vals);
    const span = Math.max(1, (maxPct - minPct) * 0.14);
    const lo = minPct - span;
    const hi = maxPct + span;
    const pctY = (v) => plotBottom - ((v - lo) / (hi - lo)) * plotH;

    ctx.strokeStyle = tc.grid;
    ctx.font = '10.5px ui-monospace, monospace';
    ctx.fillStyle = tc.axisText;
    for (let i = 0; i <= 4; i += 1) {
      const v = lo + ((hi - lo) * i) / 4;
      const y = pctY(v);
      ctx.beginPath();
      ctx.moveTo(plotLeft, y);
      ctx.lineTo(plotRight, y);
      ctx.stroke();
      ctx.fillText(`${v >= 0 ? '+' : ''}${v.toFixed(1)}%`, plotRight + 6, y + 3);
    }

    const drawCurve = (seriesSlice, color, width) => {
      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = width;
      ctx.beginPath();
      let started = false;
      seriesSlice.forEach((pt, i) => {
        if (pt.pct == null) return;
        const x = xAtVis(i);
        const y = pctY(Number(pt.pct));
        if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
      });
      ctx.stroke();
      ctx.restore();
    };

    drawCurve(pSlice, tc.lineStroke, 2.2);
    overlays.forEach((ov, idx) => {
      const oSlice = (ov.series || []).slice(Math.max(0, (ov.series || []).length - visibleLen));
      drawCurve(oSlice, OVERLAY_COLORS[idx % OVERLAY_COLORS.length], 1.8);
    });
    positionLivePulse(NaN, NaN, true);
    if (hud) hud.textContent = `${shortSym} · ${state.tf} · 0% 同轴收益对比 (${overlays.length + 1} 标的)`;
    state.lastView = { isCompare: true, visibleBars, visibleLen, xAtVis, slotW, barW, padLeft, plotLeft, plotRight, plotTop, plotBottom, plotH, pctY, priceY: pctY };
    return;
  }

  // Standard price domain
  const prices = [];
  for (const b of visibleBars) prices.push(Number(b.low), Number(b.high));
  const maCache = {};
  for (const period of state.maPeriods || []) {
    const full = calcMaSeries(allBars, period);
    const slice = full.slice(start, end);
    maCache[period] = slice;
    for (const v of slice) if (v != null) prices.push(v);
  }
  const lsPx = state.tf === '1D' && Number(state.liveSession?.last_price) > 0 ? Number(state.liveSession.last_price) : null;
  if (lsPx) prices.push(lsPx);

  let pMin = Math.min(...prices);
  let pMax = Math.max(...prices);
  const padY = Math.max(0.01, (pMax - pMin) * 0.12);
  pMin -= padY;
  pMax += padY;
  const priceY = (p) => plotBottom - ((p - pMin) / Math.max(1e-9, pMax - pMin)) * plotH;

  // Grid & price labels
  ctx.strokeStyle = tc.grid;
  ctx.lineWidth = 1;
  ctx.font = '10.5px ui-monospace, monospace';
  ctx.fillStyle = tc.axisText;
  ctx.textAlign = 'left';
  for (let i = 0; i <= 4; i += 1) {
    const val = pMin + ((pMax - pMin) * i) / 4;
    const y = priceY(val);
    ctx.beginPath();
    ctx.moveTo(plotLeft, y);
    ctx.lineTo(plotRight, y);
    ctx.stroke();
    ctx.fillText(`$${formatPrice(val)}`, plotRight + 6, y + 3);
  }

  // Volume histogram
  const maxVol = Math.max(1, ...visibleBars.map((b) => Number(b.volume || 0)));
  const volH = Math.max(16, volBottom - volTop);
  visibleBars.forEach((b, i) => {
    const x = xAtVis(i);
    const up = Number(b.close) >= Number(b.open);
    const vh = (Number(b.volume || 0) / maxVol) * volH;
    ctx.fillStyle = up ? 'rgba(16,185,129,0.28)' : 'rgba(239,68,68,0.28)';
    ctx.fillRect(x - barW / 2, volBottom - vh, barW, vh);
  });

  const view = {
    isCompare: false,
    isIntraday: false,
    visibleBars,
    visibleLen,
    slotW,
    barW,
    padLeft,
    plotLeft,
    plotRight,
    plotTop,
    plotBottom,
    plotHeight: plotH,
    plotH,
    futureSlots,
    xAtVis,
    priceY,
    pMin,
    pMax,
  };
  state.lastView = view;

  // Future catalyst shaded right zone
  drawFutureHorizonOverlay(ctx, view);

  // Price visualization: clean continuous line + live tail vs candles
  if (state.chartStyle === 'line_only') {
    ctx.save();
    ctx.beginPath();
    visibleBars.forEach((b, i) => {
      const x = xAtVis(i);
      const y = priceY(Number(b.close));
      if (i === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    const lastVisX = xAtVis(visibleLen - 1);
    let tailX = lastVisX;
    let tailY = priceY(Number(visibleBars[visibleLen - 1].close));
    let tailUp = Number(visibleBars[visibleLen - 1].close) >= Number(visibleBars[visibleLen - 1].open);
    if (lsPx && futureSlots > 0) {
      tailX = Math.min(plotRight - 6, lastVisX + Math.max(10, slotW * 0.85));
      tailY = priceY(lsPx);
      tailUp = lsPx >= Number(visibleBars[visibleLen - 1].close);
      ctx.lineTo(tailX, tailY);
    }
    ctx.strokeStyle = tc.lineStroke;
    ctx.lineWidth = 2;
    ctx.stroke();

    ctx.lineTo(tailX, plotBottom);
    ctx.lineTo(xAtVis(0), plotBottom);
    ctx.closePath();
    const g = ctx.createLinearGradient(0, plotTop, 0, plotBottom);
    g.addColorStop(0, tc.lineAreaTop);
    g.addColorStop(1, 'rgba(56,189,248,0)');
    ctx.fillStyle = g;
    ctx.fill();
    ctx.restore();
    positionLivePulse(lsPx ? tailX : NaN, lsPx ? tailY : NaN, tailUp);
  } else {
    visibleBars.forEach((b, i) => {
      const x = xAtVis(i);
      const up = Number(b.close) >= Number(b.open);
      const col = up ? tc.up : tc.down;
      ctx.strokeStyle = col;
      ctx.lineWidth = 1.2;
      ctx.beginPath();
      ctx.moveTo(x, priceY(Number(b.high)));
      ctx.lineTo(x, priceY(Number(b.low)));
      ctx.stroke();
      const yOpen = priceY(Number(b.open));
      const yClose = priceY(Number(b.close));
      const top = Math.min(yOpen, yClose);
      const bh = Math.max(1.5, Math.abs(yClose - yOpen));
      ctx.fillStyle = col;
      ctx.fillRect(x - barW / 2, top, barW, bh);
    });
    if (lsPx && futureSlots > 0) {
      const tailX = Math.min(plotRight - 6, xAtVis(visibleLen - 1) + Math.max(10, slotW * 0.85));
      const tailY = priceY(lsPx);
      ctx.save();
      ctx.strokeStyle = tc.accent;
      ctx.setLineDash([3, 3]);
      ctx.beginPath();
      ctx.moveTo(xAtVis(visibleLen - 1), priceY(Number(visibleBars[visibleLen - 1].close)));
      ctx.lineTo(tailX, tailY);
      ctx.stroke();
      ctx.restore();
      positionLivePulse(tailX, tailY, lsPx >= Number(visibleBars[visibleLen - 1].close));
    } else {
      positionLivePulse(NaN, NaN, true);
    }
  }

  // Moving averages
  for (const period of state.maPeriods || []) {
    const series = maCache[period];
    const preset = MA_PRESETS.find((m) => m.period === period);
    ctx.save();
    ctx.strokeStyle = preset ? preset.color : '#38bdf8';
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    let started = false;
    series.forEach((val, i) => {
      if (val == null) return;
      const x = xAtVis(i);
      const y = priceY(val);
      if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.restore();
  }

  // X-axis date ticks
  ctx.fillStyle = tc.axisText;
  ctx.font = '10.5px ui-monospace, monospace';
  ctx.textAlign = 'center';
  const step = Math.max(1, Math.floor(visibleLen / 6));
  for (let i = 0; i < visibleLen; i += step) {
    ctx.fillText(String(visibleBars[i].time).slice(2), xAtVis(i), h - 8);
  }

  // Overlays
  drawPinsOverlay(ctx, view);
  drawAiDrawingsOverlay(ctx, view);
  drawRiskLinesOverlay(ctx, view);
  drawStrategyAndReplayOverlays(ctx, view);

  const lastBar = visibleBars[visibleLen - 1];
  const liveSuffix = lsPx ? ` · 在途 $${formatPrice(lsPx)}` : '';
  if (hud) {
    hud.textContent = `${shortSym} · ${state.tf}  O:${formatPrice(lastBar.open)}  H:${formatPrice(lastBar.high)}  L:${formatPrice(lastBar.low)}  C:${formatPrice(lastBar.close)}  V:${formatVol(lastBar.volume)}${liveSuffix}`;
  }
}

function findNearestIntradayPoint(pts, targetTs) {
  let lo = 0;
  let hi = pts.length - 1;
  while (lo < hi) {
    const mid = (lo + hi) >> 1;
    if (Number(pts[mid].ts) < targetTs) lo = mid + 1;
    else hi = mid;
  }
  if (lo > 0 && Math.abs(Number(pts[lo - 1].ts) - targetTs) < Math.abs(Number(pts[lo].ts) - targetTs)) {
    return pts[lo - 1];
  }
  return pts[lo];
}

export function renderCrosshairOverlay() {
  const cv = $('crosshairCanvas');
  const tip = $('chartTooltip');
  if (!cv) return;
  const ctx = cv.getContext('2d');
  if (!ctx) return;
  const { w, h, dpr } = state.crosshairGeo;
  if (!w || !h) return;

  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);

  const view = state.lastView;
  if (!state.hoverInside || !view) {
    if (tip) tip.style.display = 'none';
    return;
  }
  const tc = getThemeColors();
  const { plotLeft, plotRight, plotTop, plotBottom } = view;
  const x = Math.min(plotRight, Math.max(plotLeft, state.hoverX));
  const y = Math.min(plotBottom, Math.max(plotTop, state.hoverY));

  if (view.isIntraday && view.pts && view.pts.length) {
    const pts = view.pts;
    const tMin = Number(pts[0].ts);
    const tMax = Math.max(tMin + 60, Number(pts[pts.length - 1].ts));
    const ratio = (x - plotLeft) / Math.max(1, plotRight - plotLeft);
    const targetTs = tMin + ratio * (tMax - tMin);
    const pt = findNearestIntradayPoint(pts, targetTs);
    if (!pt) return;
    const snapX = view.xOfTs(Number(pt.ts));
    const snapY = view.priceY(Number(pt.price));

    ctx.save();
    ctx.strokeStyle = tc.cross;
    ctx.lineWidth = 1;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(snapX, plotTop);
    ctx.lineTo(snapX, plotBottom);
    ctx.moveTo(plotLeft, snapY);
    ctx.lineTo(plotRight, snapY);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.beginPath();
    ctx.arc(snapX, snapY, 4, 0, Math.PI * 2);
    ctx.fillStyle = tc.accent;
    ctx.fill();
    ctx.restore();

    if (tip) {
      const dt = new Date(Number(pt.ts) * 1000);
      const clock = new Intl.DateTimeFormat('en-US', { timeZone: view.tz, hour: '2-digit', minute: '2-digit', hour12: false }).format(dt);
      const parts = clock.split(':').map(Number);
      const sess = view.isCrypto ? '7×24 UTC' : etSessionLabelFromClock(parts[0] || 0, parts[1] || 0);
      const pct = view.prevClose > 0 ? ((Number(pt.price) - view.prevClose) / view.prevClose) * 100 : 0;
      tip.innerHTML = `<div style="font-weight:600;">${clock} (${sess})</div><div>价格: <b>$${formatPrice(pt.price)}</b></div><div style="color:${pct >= 0 ? 'var(--up)' : 'var(--down)'};">较昨收: ${pct >= 0 ? '+' : ''}${pct.toFixed(2)}%</div>`;
      tip.style.display = 'block';
      tip.style.left = `${Math.min(w - 175, Math.max(12, snapX + 12))}px`;
      tip.style.top = `${Math.max(12, snapY - 40)}px`;
    }
    return;
  }

  // Daily / multi-timeframe crosshair
  if (!view.visibleBars || !view.visibleBars.length) return;
  const rawIdx = Math.floor((x - view.padLeft) / Math.max(1, view.slotW));
  const idx = Math.max(0, Math.min(view.visibleBars.length - 1, rawIdx));
  state.hoverIdx = idx;
  const bar = view.visibleBars[idx];
  const snapX = view.xAtVis(idx);

  ctx.save();
  ctx.strokeStyle = tc.cross;
  ctx.lineWidth = 1;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(snapX, plotTop);
  ctx.lineTo(snapX, plotBottom);
  ctx.moveTo(plotLeft, y);
  ctx.lineTo(plotRight, y);
  ctx.stroke();
  ctx.restore();

  if (tip && bar) {
    const chg = Number(bar.open) > 0 ? ((Number(bar.close) - Number(bar.open)) / Number(bar.open)) * 100 : 0;
    tip.innerHTML = `<div style="font-weight:600;">${bar.time}</div><div>开 ${formatPrice(bar.open)} 高 ${formatPrice(bar.high)}</div><div>低 ${formatPrice(bar.low)} 收 <b>${formatPrice(bar.close)}</b> (<span style="color:${chg >= 0 ? 'var(--up)' : 'var(--down)'}">${chg >= 0 ? '+' : ''}${chg.toFixed(2)}%</span>)</div><div>量 ${formatVol(bar.volume)}</div>`;
    tip.style.display = 'block';
    tip.style.left = `${Math.min(w - 195, Math.max(12, snapX + 12))}px`;
    tip.style.top = `${Math.max(12, y - 48)}px`;
  }
}

function drawPaneMiniChart(canvas, bars, titleLabel) {
  const ctx = canvas.getContext('2d');
  if (!ctx) return;
  const w = canvas.clientWidth || 320;
  const h = canvas.clientHeight || 200;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(h * dpr)) {
    canvas.width = Math.round(w * dpr);
    canvas.height = Math.round(h * dpr);
  }
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  const tc = getThemeColors();
  ctx.fillStyle = tc.bgCanvas;
  ctx.fillRect(0, 0, w, h);

  const slice = (bars || []).slice(-68);
  if (!slice.length) return;
  let lo = Infinity;
  let hi = -Infinity;
  for (const b of slice) {
    if (b.low < lo) lo = b.low;
    if (b.high > hi) hi = b.high;
  }
  const pad = Math.max(0.01, (hi - lo) * 0.1);
  lo -= pad;
  hi += pad;

  const pLeft = 10;
  const pRight = w - 10;
  const pTop = 10;
  const pBottom = h - 14;
  const toY = (v) => pBottom - ((v - lo) / Math.max(1e-9, hi - lo)) * (pBottom - pTop);
  const toX = (i) => pLeft + ((i + 0.5) / slice.length) * (pRight - pLeft);

  ctx.strokeStyle = tc.lineStroke;
  ctx.lineWidth = 1.6;
  ctx.beginPath();
  slice.forEach((b, i) => {
    const x = toX(i);
    const y = toY(b.close);
    if (i === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();

  // O(N) MA20 sliding curve in grid panes
  const ma20 = calcMaSeries(slice, 20);
  ctx.strokeStyle = '#a855f7';
  ctx.lineWidth = 1.1;
  ctx.beginPath();
  let started = false;
  ma20.forEach((v, i) => {
    if (v == null) return;
    const x = toX(i);
    const y = toY(v);
    if (!started) { ctx.moveTo(x, y); started = true; } else ctx.lineTo(x, y);
  });
  ctx.stroke();

  if (state.gridSyncCursorRatio != null) {
    const cx = pLeft + state.gridSyncCursorRatio * (pRight - pLeft);
    ctx.strokeStyle = tc.cross;
    ctx.setLineDash([3, 3]);
    ctx.beginPath();
    ctx.moveTo(cx, pTop);
    ctx.lineTo(cx, pBottom);
    ctx.stroke();
    ctx.setLineDash([]);
  }
}

export function renderPaneGrid() {
  const stage = $('paneGridStage');
  const single = $('singleChartStage');
  if (!stage || !single) return;
  if (state.gridLayout === '1x1') {
    stage.style.display = 'none';
    single.style.display = 'block';
    return;
  }
  single.style.display = 'none';
  stage.style.display = 'grid';
  stage.className = `pane-grid-stage layout-${state.gridLayout}`;
  stage.innerHTML = '';

  for (const pane of state.gridPanes || []) {
    const cell = document.createElement('div');
    cell.className = 'pane-cell';
    const data = state.paneDataMap[`${pane.symbol}|${pane.timeframe}`] || state.paneDataMap[pane.symbol] || {};
    const bars = data.bars || [];
    const last = bars[bars.length - 1];
    const lsPx = pane.timeframe === '1D' && data.liveSession?.last_price ? data.liveSession.last_price : last?.close;

    const head = document.createElement('div');
    head.className = 'pane-cell-head';
    head.innerHTML = `<span><b>${pane.symbol}</b> · ${pane.timeframe}</span><span class="num-mono">${lsPx ? '$' + formatPrice(lsPx) : '--'}</span>`;
    const cv = document.createElement('canvas');
    cv.className = 'pane-cell-canvas';
    cell.appendChild(head);
    cell.appendChild(cv);
    cell.addEventListener('mousemove', (e) => {
      const rect = cv.getBoundingClientRect();
      state.gridSyncCursorRatio = Math.max(0, Math.min(1, (e.clientX - rect.left) / Math.max(1, rect.width)));
      renderPaneGrid();
    });
    cell.addEventListener('click', () => {
      state.gridLayout = '1x1';
      callbacks.loadBars(pane.symbol, pane.timeframe);
    });
    stage.appendChild(cell);
    requestAnimationFrame(() => drawPaneMiniChart(cv, bars, `${pane.symbol} ${pane.timeframe}`));
  }
}

export function bindChartInteractions() {
  const stage = $('singleChartStage');
  const cross = $('crosshairCanvas');
  if (!stage || !cross) return;

  let isPanning = false;
  let panStartX = 0;
  let panStartIdx = 0;

  cross.addEventListener('wheel', (e) => {
    if (state.chartMode === 'intraday' || !state.bars.length) return;
    e.preventDefault();
    const curSpan = (state.visibleEndIdx || state.bars.length) - (state.visibleStartIdx || 0);
    const delta = e.deltaY > 0 ? Math.max(4, Math.round(curSpan * 0.14)) : -Math.max(4, Math.round(curSpan * 0.14));
    const nextSpan = Math.max(20, Math.min(state.bars.length, curSpan + delta));
    const rightEnd = state.visibleEndIdx || state.bars.length;
    state.visibleEndIdx = Math.min(state.bars.length, rightEnd);
    state.visibleStartIdx = Math.max(0, state.visibleEndIdx - nextSpan);
    renderBaseChart();
    renderCrosshairOverlay();
  }, { passive: false });

  cross.addEventListener('mousedown', (e) => {
    const x = e.offsetX;
    const y = e.offsetY;
    const handle = hitDrawingHandleAt(x, y);
    if (handle) {
      state.draggingHandle = handle;
      return;
    }
    const rKey = hitRiskLineAt(y, state.lastView);
    if (rKey) {
      state.draggingRiskLine = rKey;
      return;
    }
    if (state.chartMode !== 'intraday') {
      isPanning = true;
      panStartX = x;
      panStartIdx = state.visibleStartIdx || 0;
    }
  });

  cross.addEventListener('mousemove', (e) => {
    const x = e.offsetX;
    const y = e.offsetY;
    state.hoverInside = true;
    state.hoverX = x;
    state.hoverY = y;

    if (state.draggingHandle && state.lastView && !state.lastView.isIntraday) {
      const view = state.lastView;
      const idx = Math.max(0, Math.min(view.visibleBars.length - 1, Math.floor((x - view.padLeft) / Math.max(1, view.slotW))));
      const bar = view.visibleBars[idx];
      const price = view.pMin + ((view.plotBottom - y) / Math.max(1, view.plotH)) * (view.pMax - view.pMin);
      const { prim, endKey } = state.draggingHandle;
      prim[endKey] = { time: bar.time, price: Math.round(price * 100) / 100 };
      renderBaseChart();
      return;
    }

    if (state.draggingRiskLine && state.lastView && !state.lastView.isIntraday) {
      const view = state.lastView;
      const price = view.pMin + ((view.plotBottom - y) / Math.max(1, view.plotH)) * (view.pMax - view.pMin);
      state.riskPlan[state.draggingRiskLine] = Math.round(price * 100) / 100;
      renderBaseChart();
      return;
    }

    if (isPanning && state.lastView && !state.lastView.isIntraday) {
      const dx = x - panStartX;
      const shift = Math.round(-dx / Math.max(4, state.lastView.slotW));
      const span = (state.visibleEndIdx || state.bars.length) - (state.visibleStartIdx || 0);
      const nextStart = Math.max(0, Math.min(state.bars.length - span, panStartIdx + shift));
      state.visibleStartIdx = nextStart;
      state.visibleEndIdx = nextStart + span;
      renderBaseChart();
    }

    const pinHit = hitPinAt(x, y);
    const nextPinKey = pinHit ? `${pinHit.pin.time}|${pinHit.pin.category}|${pinHit.pin.title}` : null;
    const futHit = hitFutureChipAt(x, y);
    const pop = $('catalystPopover');
    if (futHit && pop) {
      const ev = futHit.event;
      pop.innerHTML = `<div style="font-weight:600;margin-bottom:3px;">[${ev.category}] ${ev.title}</div><div style="font-size:11.5px;color:var(--text-secondary);">${ev.summary || ''}</div><div style="font-size:11px;color:var(--text-muted);margin-top:4px;">预计日期: ${ev.raw_timestamp} (${ev.confidence || 'EXPECTED'})</div>`;
      pop.style.display = 'block';
      pop.style.left = `${Math.max(12, Math.min(state.crosshairGeo.w - 260, futHit.x - 190))}px`;
      pop.style.top = `${Math.max(12, futHit.y + 24)}px`;
    } else if (pop) {
      pop.style.display = 'none';
    }

    if (nextPinKey !== state.hoveredPinKey || (futHit ? futHit.idx : null) !== state.hoveredFutureIdx) {
      state.hoveredPinKey = nextPinKey;
      state.hoveredFutureIdx = futHit ? futHit.idx : null;
      renderBaseChart();
    }
    renderCrosshairOverlay();
  });

  window.addEventListener('mouseup', async () => {
    isPanning = false;
    if (state.draggingHandle) {
      const dragged = state.draggingHandle;
      state.draggingHandle = null;
      state.actionDeltas.push({ type: 'trendline_fork', id: dragged.prim.id, p1: dragged.prim.p1, p2: dragged.prim.p2 });
      callbacks.syncRiskBarDelta('已手工调整趋势线锚点');
      callbacks.scheduleSaveSheet();
    }
    if (state.draggingRiskLine) {
      state.draggingRiskLine = null;
      try {
        const res = await fetch('/api/canvas/evaluate-risk', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            symbol: state.symbol,
            timeframe: state.tf,
            entry_price: state.riskPlan.entry,
            stop_price: state.riskPlan.stop,
            target_price: state.riskPlan.target,
          }),
        });
        if (res.ok) {
          const data = await res.json();
          state.riskPlan.eval = data.evaluation;
          state.actionDeltas.push({ type: 'risk_line_drag', eval: data.evaluation });
          callbacks.syncRiskBarDelta(`R=${data.evaluation.rr_ratio} (${data.evaluation.atr_stop_multiple}x ATR)`);
        }
      } catch {
        // Ignore network transient
      }
      callbacks.scheduleSaveSheet();
    }
  });

  cross.addEventListener('mouseleave', () => {
    state.hoverInside = false;
    state.hoveredPinKey = null;
    state.hoveredFutureIdx = null;
    const pop = $('catalystPopover');
    if (pop) pop.style.display = 'none';
    renderCrosshairOverlay();
  });

  cross.addEventListener('click', (e) => {
    const hit = hitPinAt(e.offsetX, e.offsetY);
    if (!hit) return;
    const pin = hit.pin;
    state.selectedPinKey = `${pin.time}|${pin.category}|${pin.title}`;
    state.selectedPinObj = pin;
    renderBaseChart();
    callbacks.updateDrawerContent();
    callbacks.explainPinStream(pin);
  });

  cross.addEventListener('dblclick', () => {
    if (state.chartMode === 'intraday') return;
    resetVisibleWindowToDefault();
    renderBaseChart();
  });
}
