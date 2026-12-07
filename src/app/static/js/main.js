// Bootstrapper for Visualize_Stock Desk 2.0 ES Modules.
import {
  $,
  applyTheme,
  callbacks,
  el,
  escHtml,
  formatPrice,
  ico,
  MA_PRESETS,
  QUICK_LAUNCH,
  state,
} from './state.js';
import { connectMarketStream, fetchLiveSessionStatus, updateLiveSessionBadge } from './market_stream.js';
import {
  bindChartInteractions,
  renderBaseChart,
  renderCrosshairOverlay,
  renderPaneGrid,
  resetVisibleWindowToDefault,
  setupChartResizeObserver,
} from './chart_engine.js';
import { bindCopilotControls, explainPinStream, renderChatMessages } from './copilot_panel.js';

let _saveTimer = null;

function hydrateStaticIcons() {
  const map = {
    btnThemeToggle: state.theme === 'light' ? 'moon' : 'sun',
    btnOpenVault: 'key',
    btnCompareToggle: 'compare',
    btnGridToggle: 'grid4',
    btnChartStyle: state.chartStyle === 'candles' ? 'candle' : 'line',
    btnMaDropdown: 'ma',
    btnRiskToggle: 'risk',
    btnPinDropdown: 'pin',
    btnToggleAiLayer: 'eye',
    btnClearDrawings: 'trash',
    landingSearchIcon: 'search',
    btnToggleDrawer: state.drawerOpen ? 'drawerDown' : 'drawerUp',
    btnCloseDrawer: 'close',
    btnMidCollapse: state.rightPaneCollapsed ? 'chevronLeft' : 'chevronRight',
    btnHistoryToggle: 'history',
    btnNewThread: 'plus',
    btnCloseHistory: 'close',
    btnAttachMedia: 'attach',
    btnExpandComposer: 'expand',
    btnDismissDelta: 'close',
  };
  for (const [id, iconName] of Object.entries(map)) {
    const node = $(id);
    if (node) node.innerHTML = ico(iconName);
  }
}

export function updateChartToolbarState() {
  document.querySelectorAll('#tfGroup .btn').forEach((btn) => {
    const isIntradayBtn = btn.dataset.mode === 'intraday';
    const active = state.chartMode === 'intraday' ? isIntradayBtn : (!isIntradayBtn && btn.dataset.tf === state.tf);
    btn.classList.toggle('active', active);
  });

  const csBtn = $('btnChartStyle');
  if (csBtn) {
    csBtn.innerHTML = ico(state.chartStyle === 'candles' ? 'candle' : 'line');
    csBtn.classList.toggle('active', state.chartStyle === 'candles');
  }
  const maBtn = $('btnMaDropdown');
  if (maBtn) maBtn.classList.toggle('active', (state.maPeriods || []).length > 0);
  const rBtn = $('btnRiskToggle');
  if (rBtn) rBtn.classList.toggle('active', Boolean(state.riskPlan?.enabled));
  const aiBtn = $('btnToggleAiLayer');
  const clrBtn = $('btnClearDrawings');
  const hasAi = (state.aiDrawings || []).length > 0;
  if (aiBtn) aiBtn.style.display = hasAi ? 'inline-flex' : 'none';
  if (clrBtn) clrBtn.style.display = hasAi ? 'inline-flex' : 'none';
}

export function syncRiskBarDelta(msg) {
  const bar = $('riskDeltaBar');
  const btn = $('btnEvalRiskDelta');
  if (!bar || !btn) return;
  if (!msg) {
    bar.style.display = 'none';
    return;
  }
  btn.textContent = `已改动结构 (${msg}) · 点此让 Agent 重估盈亏比`;
  bar.style.display = 'flex';
}

export function scheduleSaveSheet() {
  if (!state.activeSheetId) return;
  clearTimeout(_saveTimer);
  _saveTimer = setTimeout(async () => {
    try {
      await fetch('/api/workspace/sheets', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          sheet_id: state.activeSheetId,
          name: state.activeSheetName,
          symbol: state.symbol,
          timeframe: state.tf,
          state: {
            uiVersion: 4,
            chartMode: state.chartMode,
            chartStyle: state.chartStyle,
            maPeriods: state.maPeriods,
            compareSymbols: state.compareSymbols,
            gridLayout: state.gridLayout,
            riskPlan: state.riskPlan,
            aiDrawings: state.aiDrawings,
          },
        }),
      });
      const toast = $('autosaveToast');
      if (toast) {
        toast.textContent = '已自动保存';
        toast.style.opacity = '1';
      }
    } catch {
      // Ignore autosave network blips
    }
  }, 550);
}

export function updateDrawerContent() {
  const box = $('drawerContent');
  if (!box) return;
  if (state.drawerTab === 'pin') {
    const p = state.selectedPinObj;
    if (!p) {
      box.innerHTML = `<div style="color:var(--text-muted);font-size:12px;">点击主图事件圆点 [E/S/D/!] 可在此核对原始事件时间戳与量价事实，当前共 ${(state.pins || []).length} 个事件图钉。</div>`;
    } else {
      box.innerHTML = `<div><b>[${escHtml(p.category)}] ${escHtml(p.title)}</b> (${escHtml(p.time)})</div><pre style="font-size:11px;margin-top:6px;white-space:pre-wrap;">${escHtml(JSON.stringify(p.facts || p, null, 2))}</pre>`;
    }
  } else if (state.drawerTab === 'bar') {
    const tail = (state.bars || []).slice(-6).reverse();
    box.innerHTML = `<div style="font-size:11.5px;color:var(--text-secondary);margin-bottom:6px;">数据源: <code>${escHtml(state.dataSource)}</code> · 共 ${state.bars.length} 根 (${escHtml(state.tf)})</div>` +
      tail.map((b) => `<div class="num-mono" style="font-size:11px;">${b.time}  O:${formatPrice(b.open)} H:${formatPrice(b.high)} L:${formatPrice(b.low)} C:${formatPrice(b.close)} V:${b.volume}</div>`).join('');
  } else if (state.drawerTab === 'diag') {
    box.innerHTML = `<div style="font-size:12px;">标的: <code>${escHtml(state.symbol)}</code> · 催化来源: <code>${escHtml(state.futureHorizon?.source_mode || 'local')}</code> · 模式: <code>${escHtml(state.chartMode)}</code> · 周期: <code>${escHtml(state.tf)}</code></div>`;
  } else {
    box.innerHTML = `<div style="font-size:12px;">共 ${(state.aiDrawings || []).length} 条几何图元 · ${(state.strategySignals || []).length} 个策略信号。</div>`;
  }
}

function updateOmniboxHeader() {
  const inp = $('symbolOmnibox');
  const badge = $('omniboxBadge');
  const shortSym = String(state.symbol || '').replace(/^US:|^OKX:/, '');
  if (inp && document.activeElement !== inp) {
    inp.value = state.symbolMeta?.name_zh ? `${shortSym} · ${state.symbolMeta.name_zh}` : shortSym;
  }
  if (badge && window.buildAssetMonogramDataUrl) {
    badge.innerHTML = `<img src="${window.buildAssetMonogramDataUrl(shortSym, state.symbolMeta?.brand_color || '#2563eb')}" width="20" height="20" style="border-radius:50%;display:block;" alt="" />`;
  }
}

export async function loadIntraday(symbol = state.symbol) {
  try {
    const res = await fetch(`/api/market/intraday?symbol=${encodeURIComponent(symbol)}`);
    if (!res.ok) return;
    const data = await res.json();
    state.intraday = data;
    state.symbol = data.symbol || symbol;
    if (data.last_price) {
      state.liveSession = { ...(state.liveSession || {}), last_price: data.last_price, session_now: data.session_now };
      updateLiveSessionBadge();
    }
    renderBaseChart();
  } catch {
    // Non-fatal
  }
}

export async function loadBars(symbol = state.symbol, tf = state.tf) {
  const cleanSym = symbol || 'US:NVDA';
  const cleanTf = tf || '1D';
  state.symbol = cleanSym;
  state.tf = cleanTf;
  const landing = $('newTabLanding');
  if (landing) landing.style.display = 'none';

  const compareParam = (state.compareSymbols || []).filter((s) => s !== cleanSym).join(',');
  const endpoint = compareParam
    ? `/api/market/feed?symbol=${encodeURIComponent(cleanSym)}&tf=${encodeURIComponent(cleanTf)}&compare=${encodeURIComponent(compareParam)}`
    : `/api/bars?symbol=${encodeURIComponent(cleanSym)}&tf=${encodeURIComponent(cleanTf)}`;

  const res = await fetch(endpoint);
  if (!res.ok) return;
  const data = await res.json();

  state.symbol = data.symbol || cleanSym;
  state.symbolMeta = data.symbol_meta || {};
  state.assetProfile = data.asset_profile || {};
  state.bars = data.bars || [];
  state.pins = data.pins || [];
  state.liveSession = data.live_session || {};
  state.futureHorizon = data.future_horizon || { events: [], future_dates: [] };
  state.dataSource = data.data_source || 'sqlite_cache';
  state.compareOverlays = data.compare_overlays || null;
  state.blindReplay = { enabled: false, asOf: '', fullBars: state.bars.slice() };

  // Update pin filter counts
  const counts = { E: 0, S: 0, D: 0, '!': 0 };
  for (const p of state.pins) counts[p.category] = (counts[p.category] || 0) + 1;
  if ($('cntE')) $('cntE').textContent = String(counts.E);
  if ($('cntS')) $('cntS').textContent = String(counts.S);
  if ($('cntD')) $('cntD').textContent = String(counts.D);
  if ($('cntBang')) $('cntBang').textContent = String(counts['!']);

  resetVisibleWindowToDefault();
  updateOmniboxHeader();
  updateLiveSessionBadge();
  updateChartToolbarState();
  renderBaseChart();
  updateDrawerContent();
  if (state.chartMode === 'intraday') await loadIntraday(state.symbol);
  fetchLiveSessionStatus();
}

function renderSheetTabs() {
  const bar = $('sheetTabsBar');
  if (!bar) return;
  bar.innerHTML = '';
  for (const sh of state.sheets || []) {
    const tab = el('button', `chrome-tab${sh.sheet_id === state.activeSheetId ? ' active' : ''}`);
    tab.type = 'button';
    tab.textContent = sh.name || sh.symbol;
    tab.addEventListener('click', () => activateSheet(sh));
    bar.appendChild(tab);
  }
  const addBtn = el('button', 'chrome-tab-add', '+');
  addBtn.type = 'button';
  addBtn.title = '新建分析标签页';
  addBtn.addEventListener('click', async () => {
    const res = await fetch('/api/workspace/sheets', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name: '新分析表', symbol: 'US:NVDA', timeframe: '1D' }),
    });
    if (res.ok) {
      const data = await res.json();
      state.sheets.push(data.sheet);
      await activateSheet(data.sheet);
    }
  });
  bar.appendChild(addBtn);
}

async function activateSheet(sh) {
  state.activeSheetId = sh.sheet_id;
  state.activeSheetName = sh.name || '工作表';
  state.activeThreadId = sh.active_thread_id || '';
  const st = sh.state || {};
  state.chartMode = st.chartMode === 'intraday' ? 'intraday' : 'daily';
  state.tf = sh.timeframe || '1D';
  state.chartStyle = st.chartStyle || 'line_only';
  state.maPeriods = Array.isArray(st.maPeriods) ? st.maPeriods : [];
  state.compareSymbols = Array.isArray(st.compareSymbols) ? st.compareSymbols : [];
  state.aiDrawings = Array.isArray(st.aiDrawings) ? st.aiDrawings : [];
  state.riskPlan = st.riskPlan || { enabled: false, entry: null, stop: null, target: null, eval: null };

  renderSheetTabs();
  if (state.activeThreadId) {
    const tRes = await fetch(`/api/agent/threads/${encodeURIComponent(state.activeThreadId)}`);
    if (tRes.ok) {
      const tData = await tRes.json();
      renderChatMessages(tData.messages || []);
    }
  }
  await loadBars(sh.symbol || 'US:NVDA', state.tf);
}

function bindToolbarAndMenus() {
  document.querySelectorAll('#tfGroup .btn').forEach((btn) => {
    btn.addEventListener('click', async () => {
      if (btn.dataset.mode === 'intraday') {
        state.chartMode = 'intraday';
        updateChartToolbarState();
        await loadIntraday(state.symbol);
        scheduleSaveSheet();
      } else if (btn.dataset.tf) {
        state.chartMode = 'daily';
        state.tf = btn.dataset.tf;
        updateChartToolbarState();
        await loadBars(state.symbol, state.tf);
        scheduleSaveSheet();
      }
    });
  });

  $('btnChartStyle')?.addEventListener('click', () => {
    state.chartStyle = state.chartStyle === 'line_only' ? 'candles' : 'line_only';
    updateChartToolbarState();
    renderBaseChart();
    scheduleSaveSheet();
  });

  $('btnThemeToggle')?.addEventListener('click', () => {
    applyTheme(state.theme === 'light' ? 'dark' : 'light');
    renderBaseChart();
  });

  const bindDropdown = (btnId, menuId) => {
    $(btnId)?.addEventListener('click', (e) => {
      e.stopPropagation();
      const menu = $(menuId);
      if (!menu) return;
      const shown = menu.style.display === 'block';
      document.querySelectorAll('.popover-menu').forEach((m) => { m.style.display = 'none'; });
      menu.style.display = shown ? 'none' : 'block';
    });
  };
  bindDropdown('btnMaDropdown', 'maDropdownMenu');
  bindDropdown('btnPinDropdown', 'pinDropdownMenu');
  bindDropdown('btnGridToggle', 'gridPopover');
  bindDropdown('btnCompareToggle', 'comparePopover');
  document.addEventListener('click', (e) => {
    if (!e.target.closest('.dropdown-wrap')) {
      document.querySelectorAll('.popover-menu').forEach((m) => { m.style.display = 'none'; });
    }
  });

  // MA list
  const maBox = $('maListBox');
  if (maBox) {
    MA_PRESETS.forEach((p) => {
      const row = el('div', 'check-row');
      row.innerHTML = `<span class="check-left"><span class="color-dot" style="background:${p.color};"></span><span>${p.label}</span></span>`;
      row.addEventListener('click', () => {
        const idx = state.maPeriods.indexOf(p.period);
        if (idx >= 0) state.maPeriods.splice(idx, 1);
        else state.maPeriods.push(p.period);
        row.classList.toggle('checked', state.maPeriods.includes(p.period));
        updateChartToolbarState();
        renderBaseChart();
        scheduleSaveSheet();
      });
      maBox.appendChild(row);
    });
  }
  $('btnClearMa')?.addEventListener('click', () => {
    state.maPeriods = [];
    document.querySelectorAll('#maListBox .check-row').forEach((r) => r.classList.remove('checked'));
    updateChartToolbarState();
    renderBaseChart();
    scheduleSaveSheet();
  });

  // Pin filter rows
  document.querySelectorAll('#pinDropdownMenu .check-row').forEach((row) => {
    row.addEventListener('click', () => {
      if (!(state.customVisibleCats instanceof Set)) state.customVisibleCats = new Set(['E', 'S']);
      const cat = row.dataset.cat;
      if (state.customVisibleCats.has(cat)) state.customVisibleCats.delete(cat);
      else state.customVisibleCats.add(cat);
      row.classList.toggle('checked', state.customVisibleCats.has(cat));
      renderBaseChart();
    });
  });

  // Grid actions
  document.querySelectorAll('#gridPopover [data-grid-act]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const act = btn.dataset.gridAct;
      $('gridPopover').style.display = 'none';
      if (act === '1x1') {
        state.gridLayout = '1x1';
        renderPaneGrid();
        renderBaseChart();
      } else {
        const panes = act === '1x2'
          ? [{ symbol: state.symbol, timeframe: state.tf }, { symbol: 'US:QQQ', timeframe: state.tf }]
          : act === '2x2_tf'
            ? ['1D', '1W', '1M', '1Q'].map((tf) => ({ symbol: state.symbol, timeframe: tf }))
            : [state.symbol, 'US:AMD', 'US:SPY', 'US:QQQ'].map((s) => ({ symbol: s, timeframe: state.tf }));
        state.gridLayout = act === '1x2' ? '1x2' : '2x2';
        state.gridPanes = panes;
        Promise.all(panes.map(async (p) => {
          const r = await fetch(`/api/bars?symbol=${encodeURIComponent(p.symbol)}&tf=${encodeURIComponent(p.timeframe)}`);
          if (r.ok) state.paneDataMap[`${p.symbol}|${p.timeframe}`] = await r.json();
        })).then(renderPaneGrid);
      }
    });
  });

  // Risk toggle
  $('btnRiskToggle')?.addEventListener('click', () => {
    const enabled = !state.riskPlan?.enabled;
    const lastClose = state.bars.length ? Number(state.bars[state.bars.length - 1].close) : 100;
    state.riskPlan = {
      enabled,
      entry: state.riskPlan.entry || Math.round(lastClose * 100) / 100,
      stop: state.riskPlan.stop || Math.round(lastClose * 0.94 * 100) / 100,
      target: state.riskPlan.target || Math.round(lastClose * 1.14 * 100) / 100,
      eval: state.riskPlan.eval || null,
    };
    updateChartToolbarState();
    renderBaseChart();
    scheduleSaveSheet();
  });

  $('btnToggleAiLayer')?.addEventListener('click', () => {
    state.showAiLayer = !state.showAiLayer;
    renderBaseChart();
  });
  $('btnClearDrawings')?.addEventListener('click', () => {
    state.aiDrawings = [];
    updateChartToolbarState();
    renderBaseChart();
    scheduleSaveSheet();
  });

  // Omnibox autocomplete
  const bindSearchInput = (inputId, menuId) => {
    const inp = $(inputId);
    const menu = $(menuId);
    if (!inp || !menu) return;
    let timer = null;
    inp.addEventListener('focus', () => inp.select());
    inp.addEventListener('input', () => {
      clearTimeout(timer);
      const q = inp.value.trim();
      if (!q) { menu.style.display = 'none'; return; }
      timer = setTimeout(async () => {
        const res = await fetch(`/api/symbols/search?q=${encodeURIComponent(q)}`);
        if (!res.ok) return;
        const data = await res.json();
        menu.innerHTML = '';
        for (const it of data.items || []) {
          const row = el('div', 'suggest-item');
          row.innerHTML = `<b>${escHtml(it.ticker || it.symbol)}</b> <span>${escHtml(it.name_zh || it.name_en || '')}</span>`;
          row.addEventListener('click', () => {
            menu.style.display = 'none';
            loadBars(it.symbol, state.tf);
            scheduleSaveSheet();
          });
          menu.appendChild(row);
        }
        menu.style.display = (data.items || []).length ? 'block' : 'none';
      }, 120);
    });
    inp.addEventListener('keydown', (e) => {
      if (e.key === 'Enter') {
        e.preventDefault();
        menu.style.display = 'none';
        const q = inp.value.split('·')[0].trim();
        if (q) { loadBars(q, state.tf); scheduleSaveSheet(); }
      }
    });
  };
  bindSearchInput('symbolOmnibox', 'omniboxMenu');
  bindSearchInput('landingSearchInput', 'landingSuggestMenu');

  // Compare search
  const cmpInp = $('compareSearchInput');
  const cmpList = $('compareSuggestList');
  if (cmpInp && cmpList) {
    cmpInp.addEventListener('input', async () => {
      const q = cmpInp.value.trim();
      if (!q) { cmpList.innerHTML = ''; return; }
      const res = await fetch(`/api/symbols/search?q=${encodeURIComponent(q)}`);
      if (!res.ok) return;
      const data = await res.json();
      cmpList.innerHTML = '';
      for (const it of (data.items || []).slice(0, 6)) {
        const row = el('button', 'check-row');
        row.type = 'button';
        row.textContent = `${it.symbol} · ${it.name_zh || ''}`;
        row.addEventListener('click', () => {
          const idx = state.compareSymbols.indexOf(it.symbol);
          if (idx >= 0) state.compareSymbols.splice(idx, 1);
          else if (state.compareSymbols.length < 4) state.compareSymbols.push(it.symbol);
          $('comparePopover').style.display = 'none';
          loadBars(state.symbol, state.tf);
          scheduleSaveSheet();
        });
        cmpList.appendChild(row);
      }
    });
  }

  // Quick-launch chips on landing
  const qRow = $('landingQuickRow');
  if (qRow) {
    QUICK_LAUNCH.forEach((it) => {
      const b = el('button', 'btn btn-sm', `${it.ticker} · ${it.name_zh}`);
      b.type = 'button';
      b.addEventListener('click', () => loadBars(it.ticker, '1D'));
      qRow.appendChild(b);
    });
  }

  // Verify Drawer & Splitter collapse
  $('btnToggleDrawer')?.addEventListener('click', () => {
    state.drawerOpen = !state.drawerOpen;
    const d = $('verifyDrawer');
    if (d) d.style.display = state.drawerOpen ? 'flex' : 'none';
    updateDrawerContent();
  });
  $('btnCloseDrawer')?.addEventListener('click', () => {
    state.drawerOpen = false;
    const d = $('verifyDrawer');
    if (d) d.style.display = 'none';
  });
  [['tabPinFacts', 'pin'], ['tabBarAudit', 'bar'], ['tabCaliperAudit', 'caliper'], ['tabDevDiag', 'diag']].forEach(([id, tab]) => {
    $(id)?.addEventListener('click', () => {
      state.drawerTab = tab;
      document.querySelectorAll('.verify-drawer .tab-pill').forEach((p) => p.classList.remove('active'));
      $(id)?.classList.add('active');
      updateDrawerContent();
    });
  });

  $('btnMidCollapse')?.addEventListener('click', () => {
    state.rightPaneCollapsed = !state.rightPaneCollapsed;
    const pane = $('copilotPane');
    if (pane) pane.style.display = state.rightPaneCollapsed ? 'none' : 'flex';
    const btn = $('btnMidCollapse');
    if (btn) btn.innerHTML = ico(state.rightPaneCollapsed ? 'chevronLeft' : 'chevronRight');
  });
}

async function bootstrap() {
  Object.assign(callbacks, {
    renderBaseChart,
    renderCrosshairOverlay,
    renderPaneGrid,
    syncRiskBarDelta,
    scheduleSaveSheet,
    loadBars,
    explainPinStream,
    renderChatMessages,
    updateChartToolbarState,
    updateDrawerContent,
  });

  applyTheme(state.theme);
  hydrateStaticIcons();
  bindToolbarAndMenus();
  bindChartInteractions();
  bindCopilotControls();
  setupChartResizeObserver();

  try {
    const res = await fetch('/api/workspace/sheets');
    if (res.ok) {
      const data = await res.json();
      state.sheets = data.sheets || [];
      if (data.initial_thread && Array.isArray(data.initial_thread.messages)) {
        renderChatMessages(data.initial_thread.messages);
      }
      if (state.sheets.length) {
        await activateSheet(state.sheets[0]);
      } else {
        await loadBars('US:NVDA', '1D');
      }
    } else {
      await loadBars('US:NVDA', '1D');
    }
  } catch {
    await loadBars('US:NVDA', '1D');
  }

  connectMarketStream();
}

bootstrap();
