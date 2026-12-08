// Shared UI state, theme palette, DOM helpers, and cross-module callback registry.

export const QUICK_LAUNCH = [
  { ticker: 'NVDA', name_zh: '英伟达', color: '#76b900' },
  { ticker: 'AAPL', name_zh: '苹果', color: '#94a3b8' },
  { ticker: 'BTC-USDT', name_zh: '比特币', color: '#f7931a' },
  { ticker: 'AMD', name_zh: '超威半导体', color: '#ed1c24' },
  { ticker: 'TSLA', name_zh: '特斯拉', color: '#e31937' },
  { ticker: 'QQQ', name_zh: '纳指100ETF', color: '#8b5cf6' },
];

export const MA_PRESETS = [
  { period: 5, label: 'MA5 · 周线', color: '#f59e0b' },
  { period: 10, label: 'MA10 · 双周', color: '#38bdf8' },
  { period: 20, label: 'MA20 · 月均线', color: '#a855f7' },
  { period: 50, label: 'MA50 · 机构季线', color: '#ec4899' },
  { period: 60, label: 'MA60 · 生命线', color: '#10b981' },
  { period: 120, label: 'MA120 · 半年线', color: '#fb923c' },
  { period: 200, label: 'MA200 · 牛熊年线', color: '#94a3b8' },
];

export const FUTURE_SLOTS_BY_TF = { '1D': 14, '1W': 10, '1M': 6, '1Q': 4 };
export const DEFAULT_SPAN_BY_TF = { '1D': 68, '1W': 44, '1M': 24, '1Q': 16 };
export const OVERLAY_COLORS = ['#38bdf8', '#f59e0b', '#a855f7', '#ec4899'];

export const state = {
  theme: localStorage.getItem('vs_theme') || 'dark',
  themeColors: null,
  sheets: [],
  activeSheetId: '',
  activeSheetName: 'NVDA分析',
  activeThreadId: '',
  threadEpoch: 1,
  symbol: 'US:NVDA',
  symbolMeta: {},
  assetProfile: {},
  tf: '1D',
  bars: [],
  pins: [],
  liveSession: {},
  futureHorizon: { events: [], future_dates: [], source_mode: '' },
  dataSource: 'sqlite_cache',
  isOfflineFallback: false,
  customVisibleCats: null,
  // Authoritative default: 1D continuous line + live session breathing line, clean of extra MAs.
  chartMode: 'daily',
  intraday: null,
  chartStyle: 'line_only',
  chartStyleExplicit: false,
  maPeriods: [],
  compareSymbols: [],
  compareOverlays: null,
  gridLayout: '1x1',
  gridPanes: [],
  paneDataMap: {},
  gridSyncCursorRatio: null,
  riskPlan: { enabled: false, entry: null, stop: null, target: null, eval: null },
  actionDeltas: [],
  strategySignals: [],
  blindReplay: { enabled: false, asOf: '', fullBars: null },
  visibleStartIdx: 0,
  visibleEndIdx: 0,
  pinLayout: [],
  futureChipsLayout: [],
  futureDividerX: null,
  selectedPinKey: null,
  selectedPinObj: null,
  hoveredPinKey: null,
  hoveredFutureIdx: null,
  hoverIdx: -1,
  hoverX: 0,
  hoverY: 0,
  hoverInside: false,
  lastClickAt: 0,
  aiDrawings: [],
  userForkDrawings: [],
  showAiLayer: true,
  spotlightIds: null,
  hoveredStepIndex: null,
  activeSnapshotId: '',
  draggingHandle: null,
  draggingRiskLine: null,
  lastView: null,
  attachments: [],
  isStreaming: false,
  rightPaneCollapsed: false,
  drawerOpen: false,
  drawerTab: 'pin',
  drawerCaliper: null,
  historyOpen: false,
  historyScope: 'current',
  historyThreads: [],
  vaultPresets: {},
  vaultConfig: {},
  crosshairGeo: { w: 0, h: 0, dpr: 1 },
  _pinExplainLock: '',
};

export const callbacks = {
  renderBaseChart: () => {},
  renderCrosshairOverlay: () => {},
  renderPaneGrid: () => {},
  syncRiskBarDelta: () => {},
  scheduleSaveSheet: () => {},
  loadBars: async () => {},
  explainPinStream: async () => {},
  runStructureReplayStream: async () => {},
  renderChatStream: () => {},
  updateChartToolbarState: () => {},
  updateDrawerContent: () => {},
};

export const $ = (id) => document.getElementById(id);

export const el = (tag, cls, text = '') => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== '') n.textContent = text;
  return n;
};

export function escHtml(s) {
  return String(s ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

export function ico(name) {
  return (window.DESK_ICONS && window.DESK_ICONS[name]) || '';
}

export function getThemeColors() {
  if (state.themeColors) return state.themeColors;
  const s = getComputedStyle(document.documentElement);
  const g = (k, fb) => (s.getPropertyValue(k) || '').trim() || fb;
  state.themeColors = {
    bgCanvas: g('--bg-canvas', '#0b0e14'),
    grid: g('--chart-grid', 'rgba(148,163,184,0.08)'),
    cross: g('--chart-crosshair', 'rgba(148,163,184,0.45)'),
    axisText: g('--chart-axis-text', '#64748b'),
    futureBg: g('--chart-future-bg', 'rgba(30,41,59,0.22)'),
    up: g('--up', '#10b981'),
    down: g('--down', '#ef4444'),
    accent: g('--accent', '#38bdf8'),
    textPrimary: g('--text-primary', '#e2e8f0'),
    textSecondary: g('--text-secondary', '#94a3b8'),
    lineStroke: state.theme === 'light' ? '#0f172a' : '#e2e8f0',
    lineAreaTop: state.theme === 'light' ? 'rgba(37,99,235,0.14)' : 'rgba(56,189,248,0.18)',
    // 为什么这么写：分时图要把「夜盘 / 盘前 / 盘中 / 盘后」四段用不同底色区分开，
    // 但颜色必须跟着主题走。这里用低透明度纯色叠加在画布上，浅色主题再降一档，
    // 保证任何主题下都只做"分区提示"而不抢走价格线本身的视觉重量。
    sessionNight: state.theme === 'light' ? 'rgba(99,102,241,0.06)' : 'rgba(99,102,241,0.11)',
    sessionPre: state.theme === 'light' ? 'rgba(148,163,184,0.07)' : 'rgba(148,163,184,0.10)',
    sessionRegular: state.theme === 'light' ? 'rgba(16,185,129,0.05)' : 'rgba(16,185,129,0.08)',
    sessionAfter: state.theme === 'light' ? 'rgba(245,158,11,0.06)' : 'rgba(245,158,11,0.10)',
  };
  return state.themeColors;
}

export function applyTheme(next) {
  state.theme = next === 'light' ? 'light' : 'dark';
  localStorage.setItem('vs_theme', state.theme);
  document.documentElement.setAttribute('data-theme', state.theme);
  state.themeColors = null;
  const btn = $('btnThemeToggle');
  if (btn) btn.innerHTML = ico(state.theme === 'light' ? 'moon' : 'sun');
}

export function formatVol(v) {
  const n = Number(v || 0);
  if (n >= 1e9) return (n / 1e9).toFixed(2) + 'B';
  if (n >= 1e6) return (n / 1e6).toFixed(2) + 'M';
  if (n >= 1e3) return (n / 1e3).toFixed(1) + 'K';
  return String(Math.round(n));
}

export function formatPrice(p) {
  const n = Number(p);
  if (!Number.isFinite(n)) return '--';
  if (Math.abs(n) >= 1000) return n.toFixed(2);
  if (Math.abs(n) >= 10) return n.toFixed(2);
  return n.toFixed(4);
}
