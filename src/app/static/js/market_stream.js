// Single-connection EventSource SSE market ticker fan-out with automatic backoff fallback.
import { $, callbacks, formatPrice, state } from './state.js';

let _streamSource = null;
let _fallbackTimer = null;
let _paintScheduled = false;

export const SESSION_LABELS_ZH = {
  regular: '盘中交易中',
  pre_market: '盘前交易中',
  after_hours: '盘后交易中',
  overnight: '夜盘(23/5)',
  clearing_pause: '系统结算休市 (20:00-21:00 ET)',
  crypto_24x7: '7×24 全天候交易',
  closed: '休市',
};

function schedulePaint() {
  if (_paintScheduled) return;
  _paintScheduled = true;
  requestAnimationFrame(() => {
    _paintScheduled = false;
    callbacks.renderBaseChart();
    if (state.gridLayout !== '1x1') callbacks.renderPaneGrid();
  });
}

export function updateLiveSessionBadge() {
  const pill = $('liveSessionPill');
  const dot = $('liveDot');
  const txt = $('liveSessionText');
  const pxEl = $('livePrice');
  if (!pill || !txt || !pxEl) return;

  const ls = state.liveSession || {};
  const sessionKey = ls.session_now || ls.extended_type || (ls.is_trading ? 'regular' : 'closed');
  const label = ls.session_label || SESSION_LABELS_ZH[sessionKey] || '实时行情';
  const etStr = ls.et_clock || ls.extended_time || '';

  if (dot) {
    dot.classList.toggle('is-live', Boolean(ls.is_trading || ls.last_price));
  }
  txt.textContent = etStr ? `${label} · ${etStr}` : label;

  const price = Number(ls.last_price || ls.price || 0);
  const pct = ls.change_pct ?? ls.day_change_pct;
  if (price > 0) {
    const pctNum = Number(pct);
    const pctText = Number.isFinite(pctNum) ? ` (${pctNum >= 0 ? '+' : ''}${pctNum.toFixed(2)}%)` : '';
    pxEl.textContent = ` $${formatPrice(price)}${pctText}`;
    pxEl.style.color = !Number.isFinite(pctNum) ? 'var(--text-primary)' : pctNum >= 0 ? 'var(--up)' : 'var(--down)';
  } else {
    pxEl.textContent = '';
  }
}

function applyTickForPrimary(q) {
  if (!q || !q.last_price) return;
  const px = Number(q.last_price);
  if (!Number.isFinite(px) || px <= 0) return;

  state.liveSession = {
    ...(state.liveSession || {}),
    last_price: px,
    price: px,
    change_pct: q.change_pct ?? state.liveSession?.change_pct,
    session_now: q.session_now || state.liveSession?.session_now,
    session_label: q.session_label || state.liveSession?.session_label,
    et_clock: q.et_clock || state.liveSession?.et_clock,
    is_trading: q.is_trading ?? true,
    source: q.price_source || q.source || state.liveSession?.source,
  };
  updateLiveSessionBadge();

  // Keep intraday tail aligned live without polling /api/market/intraday every 2s.
  if (state.chartMode === 'intraday' && state.intraday && Array.isArray(state.intraday.points)) {
    const pts = state.intraday.points;
    const nowTs = Math.floor(Number(q.fetched_at || Date.now() / 1000));
    state.intraday.last_price = px;
    if (!pts.length || nowTs > Number(pts[pts.length - 1].ts)) {
      pts.push({ ts: nowTs, price: px });
    } else {
      pts[pts.length - 1].price = px;
    }
  }
  schedulePaint();
}

export function applyQuoteBatch(ticksObj) {
  if (!ticksObj || typeof ticksObj !== 'object') return;
  const primaryTicker = String(state.symbol || '').replace(/^US:|^OKX:/, '').toUpperCase();
  let matched = false;

  if (ticksObj[primaryTicker]) {
    applyTickForPrimary(ticksObj[primaryTicker]);
    matched = true;
  }

  // Update 1x2 / 2x2 grid panes in place cleanly.
  if (state.gridLayout !== '1x1' && Array.isArray(state.gridPanes)) {
    let gridDirty = false;
    for (const p of state.gridPanes) {
      const tk = String(p.symbol || '').replace(/^US:|^OKX:/, '').toUpperCase();
      if (ticksObj[tk] && state.paneDataMap[p.symbol]) {
        state.paneDataMap[p.symbol].liveSession = {
          ...(state.paneDataMap[p.symbol].liveSession || {}),
          last_price: ticksObj[tk].last_price,
          change_pct: ticksObj[tk].change_pct,
        };
        gridDirty = true;
      }
    }
    if (gridDirty && !matched) schedulePaint();
  }
}

export async function fetchLiveSessionStatus() {
  if (!state.symbol || state.symbol.startsWith('OKX:')) {
    updateLiveSessionBadge();
    return;
  }
  const ticker = String(state.symbol).replace(/^US:/, '').toUpperCase();
  try {
    const res = await fetch(`/api/market/ticks?symbols=${encodeURIComponent(ticker)}`);
    if (!res.ok) return;
    const data = await res.json();
    if (data && data.ticks) applyQuoteBatch(data.ticks);
  } catch {
    // Non-fatal; EventSource handles streaming updates.
  }
}

function stopFallbackPolling() {
  if (_fallbackTimer) {
    clearInterval(_fallbackTimer);
    _fallbackTimer = null;
  }
}

function startFallbackPolling() {
  if (_fallbackTimer) return;
  _fallbackTimer = setInterval(fetchLiveSessionStatus, 4000);
}

export function connectMarketStream() {
  if (typeof EventSource === 'undefined') {
    startFallbackPolling();
    return;
  }
  if (_streamSource && _streamSource.readyState !== EventSource.CLOSED) return;

  _streamSource = new EventSource('/api/market/stream');
  _streamSource.addEventListener('open', () => {
    stopFallbackPolling();
  });
  _streamSource.addEventListener('ticks', (ev) => {
    stopFallbackPolling();
    try {
      const payload = JSON.parse(ev.data || '{}');
      if (payload && payload.ticks) applyQuoteBatch(payload.ticks);
    } catch {
      // Ignore malformed SSE frame.
    }
  });
  _streamSource.onerror = () => {
    startFallbackPolling();
  };
}
