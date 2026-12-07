// Canvas overlays: Stage 04-08 visual primitives (window.StageOverlays), AI drawings, risk lines, pins & catalysts.
import { formatPrice, getThemeColors, state } from './state.js';

const StageOverlays = {
  drawWarmupMask(ctx, bars, warmupEndIdx, xScale, plotTop, plotHeight) {
    if (warmupEndIdx <= 0 || !bars || !bars.length) return;
    const idx = Math.min(bars.length - 1, Math.max(0, warmupEndIdx));
    const endX = xScale(idx);
    ctx.save();
    ctx.fillStyle = 'rgba(15, 23, 42, 0.42)';
    ctx.fillRect(0, plotTop, Math.max(0, endX), plotHeight);
    ctx.fillStyle = 'rgba(148, 163, 184, 0.85)';
    ctx.font = '11px system-ui, sans-serif';
    ctx.fillText('预热区 · 不计入胜率', 10, plotTop + 18);
    ctx.restore();
  },

  drawBlindMask(ctx, rightCurtainX, chartRight, plotTop, plotHeight) {
    const w = Math.max(0, chartRight - rightCurtainX);
    if (w <= 0) return;
    ctx.save();
    ctx.fillStyle = 'rgba(2, 6, 23, 0.82)';
    ctx.fillRect(rightCurtainX, plotTop, w, plotHeight);
    ctx.strokeStyle = 'rgba(56, 189, 248, 0.72)';
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(rightCurtainX, plotTop);
    ctx.lineTo(rightCurtainX, plotTop + plotHeight);
    ctx.stroke();
    ctx.setLineDash([]);
    ctx.fillStyle = '#38bdf8';
    ctx.font = 'bold 12px system-ui, sans-serif';
    ctx.fillText('Blind Replay 盲测遮罩', rightCurtainX + 10, plotTop + 22);
    ctx.restore();
  },

  drawSignalMarkers(ctx, signals, idxToX, priceToY) {
    if (!Array.isArray(signals) || !signals.length) return;
    ctx.save();
    for (const sig of signals) {
      const targetIdx = sig.fill_idx ?? sig.signal_idx;
      const targetPrice = sig.fill_price ?? sig.signal_close;
      if (targetIdx == null || targetPrice == null) continue;
      const x = idxToX(targetIdx);
      const y = priceToY(targetPrice);
      if (!Number.isFinite(x) || !Number.isFinite(y)) continue;
      const isBuy = sig.side === 'buy';
      ctx.fillStyle = isBuy ? '#10b981' : '#ef4444';
      ctx.font = 'bold 11px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(isBuy ? '▲ BUY' : '▼ SELL', x, isBuy ? y + 14 : y - 8);
    }
    ctx.restore();
  },
};

window.StageOverlays = StageOverlays;
export { StageOverlays };

const CAT_COLORS = {
  E: '#38bdf8',
  S: '#a855f7',
  D: '#10b981',
  '!': '#f59e0b',
  C: '#06b6d4',
  H: '#ec4899',
  I: '#8b5cf6',
  M: '#64748b',
};

export function visibleCatSet() {
  if (state.customVisibleCats instanceof Set) return state.customVisibleCats;
  return new Set(['E', 'S']);
}

export function drawPinsOverlay(ctx, view) {
  const { visibleBars, barW, padLeft, priceY, xAtVis, plotBottom } = view;
  const visibleCats = visibleCatSet();
  const byIdx = new Map();

  for (const p of state.pins || []) {
    if (!visibleCats.has(p.category)) continue;
    const visIdx = visibleBars.findIndex((b) => String(b.time) === String(p.time));
    if (visIdx < 0) continue;
    if (!byIdx.has(visIdx)) byIdx.set(visIdx, []);
    byIdx.get(visIdx).push(p);
  }

  state.pinLayout = [];
  for (const [visIdx, list] of byIdx.entries()) {
    const bar = visibleBars[visIdx];
    const cx = xAtVis(visIdx);
    const highY = priceY(bar.high);
    const lowY = priceY(bar.low);
    const above = visIdx % 2 === 0 || lowY > plotBottom - 40;
    const baseY = above ? Math.max(16, highY - 16) : Math.min(plotBottom - 16, lowY + 18);

    list.forEach((pin, k) => {
      const py = above ? baseY - k * 19 : baseY + k * 19;
      const color = CAT_COLORS[pin.category] || '#38bdf8';
      const isSelected = state.selectedPinKey === `${pin.time}|${pin.category}|${pin.title}`;
      const isHovered = state.hoveredPinKey === `${pin.time}|${pin.category}|${pin.title}`;

      ctx.save();
      ctx.strokeStyle = color;
      ctx.lineWidth = 1;
      ctx.setLineDash([2, 2]);
      ctx.beginPath();
      ctx.moveTo(cx, above ? py + 8 : py - 8);
      ctx.lineTo(cx, above ? highY : lowY);
      ctx.stroke();
      ctx.setLineDash([]);

      const r = isSelected || isHovered ? 9.5 : 8;
      ctx.beginPath();
      ctx.arc(cx, py, r, 0, Math.PI * 2);
      ctx.fillStyle = color;
      ctx.fill();
      if (isSelected || isHovered) {
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 2;
        ctx.stroke();
      }
      ctx.fillStyle = '#0f172a';
      ctx.font = 'bold 10px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(pin.category || '!', cx, py + 0.5);
      ctx.restore();

      state.pinLayout.push({ x: cx, y: py, r: Math.max(11, barW * 0.45), pin });
    });
  }
}

export function drawFutureHorizonOverlay(ctx, view) {
  const { plotLeft, plotTop, plotHeight, plotRight, padLeft, visibleLen, barW, slotW, futureSlots } = view;
  const tc = getThemeColors();
  state.futureChipsLayout = [];
  if (!futureSlots || futureSlots <= 0) {
    state.futureDividerX = null;
    return;
  }

  const divX = padLeft + visibleLen * slotW;
  state.futureDividerX = divX;
  const futureWidth = Math.max(0, plotRight - divX);
  if (futureWidth < 24) return;

  ctx.save();
  ctx.fillStyle = tc.futureBg;
  ctx.fillRect(divX, plotTop, futureWidth, plotHeight);
  ctx.strokeStyle = tc.grid;
  ctx.setLineDash([4, 4]);
  ctx.beginPath();
  ctx.moveTo(divX, plotTop);
  ctx.lineTo(divX, plotTop + plotHeight);
  ctx.stroke();
  ctx.setLineDash([]);

  const events = (state.futureHorizon && state.futureHorizon.events) || [];
  const rowStep = 24;
  events.slice(0, 5).forEach((ev, idx) => {
    const slot = Math.min(futureSlots - 1, Math.max(0, Number(ev.slot_offset ?? idx * 2)));
    const cx = Math.min(plotRight - 46, Math.max(divX + 38, divX + (slot + 0.5) * slotW));
    const cy = plotTop + 20 + (idx % 4) * rowStep;
    const cat = ev.category || 'C';
    const color = CAT_COLORS[cat] || '#38bdf8';
    const label = `[${cat}] ${String(ev.raw_timestamp || '').slice(5)}`;

    ctx.font = '11px system-ui, sans-serif';
    const tw = ctx.measureText(label).width;
    const bw = Math.min(futureWidth - 8, tw + 14);
    const bx = Math.min(plotRight - bw - 4, Math.max(divX + 4, cx - bw / 2));

    ctx.fillStyle = state.theme === 'light' ? 'rgba(255,255,255,0.92)' : 'rgba(15,23,42,0.88)';
    ctx.strokeStyle = color;
    ctx.lineWidth = state.hoveredFutureIdx === idx ? 1.8 : 1;
    ctx.beginPath();
    ctx.roundRect(bx, cy - 10, bw, 20, 5);
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = color;
    ctx.textAlign = 'left';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, bx + 7, cy);

    state.futureChipsLayout.push({ x: bx, y: cy - 10, w: bw, h: 20, event: ev, idx });
  });

  if (events.length === 0) {
    ctx.fillStyle = tc.axisText;
    ctx.font = '11px system-ui, sans-serif';
    ctx.textAlign = 'center';
    ctx.fillText('未来催化时间窗', divX + futureWidth / 2, plotTop + 20);
  }
  ctx.restore();
}

export function drawAiDrawingsOverlay(ctx, view) {
  if (!state.showAiLayer || !(state.aiDrawings || []).length) return;
  const { visibleBars, xAtVis, priceY, plotLeft, plotRight, plotTop, plotBottom } = view;
  const idxByTime = new Map();
  visibleBars.forEach((b, i) => idxByTime.set(String(b.time), i));

  const resolveX = (t) => {
    if (idxByTime.has(String(t))) return xAtVis(idxByTime.get(String(t)));
    if (!visibleBars.length) return plotLeft;
    if (String(t) <= String(visibleBars[0].time)) return xAtVis(0);
    if (String(t) >= String(visibleBars[visibleBars.length - 1].time)) return xAtVis(visibleBars.length - 1);
    const hit = visibleBars.findIndex((b) => String(b.time) >= String(t));
    return xAtVis(hit >= 0 ? hit : 0);
  };

  const hasSpotlight = Array.isArray(state.spotlightIds) && state.spotlightIds.length > 0;
  const spotSet = hasSpotlight ? new Set(state.spotlightIds) : null;

  for (const prim of state.aiDrawings) {
    const dim = spotSet && !spotSet.has(prim.id);
    ctx.save();
    ctx.globalAlpha = dim ? 0.22 : 1.0;

    if (prim.type === 'zone') {
      const x1 = resolveX(prim.start_time);
      const x2 = Math.max(x1 + 8, resolveX(prim.end_time));
      const y1 = priceY(prim.high_price);
      const y2 = Math.max(y1 + 4, priceY(prim.low_price));
      ctx.fillStyle = prim.fill_color || 'rgba(168, 85, 247, 0.14)';
      ctx.fillRect(x1, y1, x2 - x1, y2 - y1);
      ctx.strokeStyle = prim.border_color || 'rgba(192, 132, 252, 0.72)';
      ctx.lineWidth = 1;
      ctx.strokeRect(x1, y1, x2 - x1, y2 - y1);
      if (prim.label) {
        ctx.fillStyle = prim.border_color || '#c084fc';
        ctx.font = '11px system-ui, sans-serif';
        ctx.fillText(prim.label, x1 + 6, Math.max(plotTop + 14, y1 + 14));
      }
    } else if (prim.type === 'trendline' && prim.p1 && prim.p2) {
      const x1 = resolveX(prim.p1.time);
      const y1 = priceY(prim.p1.price);
      const x2 = resolveX(prim.p2.time);
      const y2 = priceY(prim.p2.price);
      ctx.strokeStyle = prim.color || '#38bdf8';
      ctx.lineWidth = 2;
      if (prim.style === 'dashed') ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      if (prim.extend_right && Math.abs(x2 - x1) > 1) {
        const slope = (y2 - y1) / (x2 - x1);
        const extX = Math.max(x2, plotRight - 6);
        const extY = y1 + slope * (extX - x1);
        ctx.lineTo(extX, Math.min(plotBottom, Math.max(plotTop, extY)));
      } else {
        ctx.lineTo(x2, y2);
      }
      ctx.stroke();
      ctx.setLineDash([]);

      for (const [endKey, px, py] of [['p1', x1, y1], ['p2', x2, y2]]) {
        ctx.beginPath();
        ctx.arc(px, py, 5, 0, Math.PI * 2);
        ctx.fillStyle = '#0f172a';
        ctx.fill();
        ctx.strokeStyle = prim.color || '#38bdf8';
        ctx.lineWidth = 2;
        ctx.stroke();
        prim[`_screen_${endKey}`] = { x: px, y: py };
      }
    } else if (prim.type === 'arrow' && prim.bar_time && prim.price != null) {
      const ax = resolveX(prim.bar_time);
      const ay = priceY(prim.price);
      ctx.fillStyle = prim.color || '#10b981';
      ctx.font = 'bold 12px system-ui, sans-serif';
      ctx.textAlign = 'center';
      ctx.fillText(prim.direction === 'down' ? `▼ ${prim.text || ''}` : `▲ ${prim.text || ''}`, ax, ay - 10);
    } else if (prim.type === 'measured_move' && prim.levels) {
      const xStart = plotRight - 140;
      const levels = prim.levels || {};
      ctx.font = '10.5px ui-monospace, monospace';
      for (const [k, val] of Object.entries(levels)) {
        const ly = priceY(val);
        ctx.strokeStyle = 'rgba(245, 158, 11, 0.72)';
        ctx.setLineDash([3, 3]);
        ctx.beginPath();
        ctx.moveTo(xStart, ly);
        ctx.lineTo(plotRight - 4, ly);
        ctx.stroke();
        ctx.setLineDash([]);
        ctx.fillStyle = '#f59e0b';
        ctx.fillText(`MM ${k}: $${formatPrice(val)}`, xStart + 4, ly - 4);
      }
    } else if (prim.type === 'context_banner' && prim.text) {
      ctx.fillStyle = 'rgba(56, 189, 248, 0.14)';
      ctx.fillRect(plotLeft + 8, plotTop + 34, Math.min(460, plotRight - plotLeft - 24), 22);
      ctx.fillStyle = '#38bdf8';
      ctx.font = '11.5px system-ui, sans-serif';
      ctx.fillText(String(prim.text).slice(0, 72), plotLeft + 16, plotTop + 49);
    }

    ctx.restore();
  }
}

export function drawRiskLinesOverlay(ctx, view) {
  const rp = state.riskPlan;
  if (!rp || !rp.enabled || rp.entry == null || rp.stop == null || rp.target == null) return;
  const { plotLeft, plotRight, priceY } = view;
  const lines = [
    { key: 'target', price: rp.target, color: '#10b981', tag: '止盈 Target' },
    { key: 'entry', price: rp.entry, color: '#38bdf8', tag: '入场 Entry' },
    { key: 'stop', price: rp.stop, color: '#ef4444', tag: '止损 Stop' },
  ];
  ctx.save();
  for (const l of lines) {
    const y = priceY(l.price);
    ctx.strokeStyle = l.color;
    ctx.lineWidth = 1.6;
    ctx.setLineDash([6, 4]);
    ctx.beginPath();
    ctx.moveTo(plotLeft, y);
    ctx.lineTo(plotRight, y);
    ctx.stroke();
    ctx.setLineDash([]);

    const label = `${l.tag} $${formatPrice(l.price)}`;
    ctx.font = 'bold 11px ui-monospace, monospace';
    const w = ctx.measureText(label).width + 14;
    ctx.fillStyle = l.color;
    ctx.fillRect(plotLeft + 8, y - 10, w, 20);
    ctx.fillStyle = '#0f172a';
    ctx.textBaseline = 'middle';
    ctx.fillText(label, plotLeft + 15, y);
  }
  ctx.restore();
}

export function drawStrategyAndReplayOverlays(ctx, view) {
  const { visibleBars, xAtVis, priceY, plotTop, plotHeight, plotRight } = view;
  if (Array.isArray(state.strategySignals) && state.strategySignals.length && visibleBars.length) {
    const startIdx = state.visibleStartIdx || 0;
    StageOverlays.drawSignalMarkers(
      ctx,
      state.strategySignals.filter((s) => {
        const idx = (s.fill_idx ?? s.signal_idx) - startIdx;
        return idx >= 0 && idx < visibleBars.length;
      }).map((s) => ({ ...s, fill_idx: (s.fill_idx ?? s.signal_idx) - startIdx })),
      (visIdx) => xAtVis(visIdx),
      (p) => priceY(p),
    );
  }
  if (state.blindReplay && state.blindReplay.enabled && state.futureDividerX) {
    StageOverlays.drawBlindMask(ctx, state.futureDividerX, plotRight, plotTop, plotHeight);
  }
}

export function hitPinAt(x, y) {
  for (const item of state.pinLayout || []) {
    if (Math.hypot(x - item.x, y - item.y) <= Math.max(12, item.r)) return item;
  }
  return null;
}

export function hitFutureChipAt(x, y) {
  for (const ch of state.futureChipsLayout || []) {
    if (x >= ch.x && x <= ch.x + ch.w && y >= ch.y && y <= ch.y + ch.h) return ch;
  }
  return null;
}

export function hitDrawingHandleAt(x, y) {
  if (!state.showAiLayer) return null;
  for (const prim of state.aiDrawings || []) {
    if (prim.type !== 'trendline') continue;
    for (const endKey of ['p1', 'p2']) {
      const pt = prim[`_screen_${endKey}`];
      if (pt && Math.hypot(x - pt.x, y - pt.y) <= 11) {
        return { prim, endKey };
      }
    }
  }
  return null;
}

export function hitRiskLineAt(y, view) {
  const rp = state.riskPlan;
  if (!rp || !rp.enabled || !view) return null;
  for (const key of ['target', 'entry', 'stop']) {
    const p = rp[key];
    if (p == null) continue;
    if (Math.abs(y - view.priceY(p)) <= 7) return key;
  }
  return null;
}
