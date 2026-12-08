// Copilot Desk 2.0: SSE token streaming, ReAct step spotlight, interactive paper order ticket, history & vault.
import { $, callbacks, el, escHtml, formatPrice, ico, state } from './state.js';

export function renderMarkdown(raw) {
  const text = String(raw || '');
  const escaped = escHtml(text)
    .replace(/```([\s\S]*?)```/g, (_, code) => `<pre class="md-pre"><code>${code.trim()}</code></pre>`)
    .replace(/`([^`\n]+)`/g, '<code class="md-inline">$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>')
    .replace(/^### (.+)$/gm, '<h4 class="md-h4">$1</h4>')
    .replace(/^## (.+)$/gm, '<h3 class="md-h3">$1</h3>')
    .replace(/^[-*] (.+)$/gm, '<div class="md-li">• $1</div>')
    .replace(/\n/g, '<br/>');
  return escaped;
}

export function appendReplayStepsCard(parent, steps) {
  if (!Array.isArray(steps) || !steps.length) return;
  const wrap = el('div', 'replay-steps-card');
  steps.forEach((step) => {
    const row = el('div', 'replay-step-item');
    row.innerHTML = `<div class="replay-step-title">Step ${step.step_index} · ${escHtml(step.title || '')}</div><div class="replay-step-body">${renderMarkdown(step.summary || step.markdown || '')}</div>`;
    row.addEventListener('mouseenter', () => {
      state.spotlightIds = step.linked_ids || [];
      callbacks.renderBaseChart();
    });
    row.addEventListener('mouseleave', () => {
      state.spotlightIds = null;
      callbacks.renderBaseChart();
    });
    wrap.appendChild(row);
  });
  parent.appendChild(wrap);
}

export function applyWorkspaceAction(action) {
  if (!action || !action.type) return;
  if (action.type === 'overlay_compare') {
    state.compareSymbols = action.symbols || [];
    callbacks.loadBars(state.symbol, state.tf);
  } else if (action.type === 'set_grid') {
    state.gridLayout = action.layout || '1x1';
    state.gridPanes = action.panes || [];
    if (state.gridLayout === '1x1') {
      callbacks.renderPaneGrid();
      callbacks.renderBaseChart();
    } else {
      Promise.all(
        state.gridPanes.map(async (p) => {
          const r = await fetch(`/api/bars?symbol=${encodeURIComponent(p.symbol)}&tf=${encodeURIComponent(p.timeframe || '1D')}`);
          if (r.ok) state.paneDataMap[`${p.symbol}|${p.timeframe || '1D'}`] = await r.json();
        }),
      ).then(() => callbacks.renderPaneGrid());
    }
  } else if (action.type === 'set_risk_plan' && action.risk_plan) {
    state.riskPlan = action.risk_plan;
    callbacks.updateChartToolbarState();
    callbacks.renderBaseChart();
  } else if (action.type === 'replay_layer_visibility') {
    if (action.action === 'clear') state.aiDrawings = [];
    else state.showAiLayer = action.action === 'show';
    callbacks.updateChartToolbarState();
    callbacks.renderBaseChart();
  } else if (action.type === 'strategy_signals') {
    state.strategySignals = action.signals || [];
    callbacks.renderBaseChart();
  } else if (action.type === 'set_blind_replay') {
    state.blindReplay = {
      enabled: Boolean(action.enabled),
      asOf: action.as_of || '',
      fullBars: state.blindReplay.fullBars || state.bars.slice(),
    };
    if (state.blindReplay.enabled && action.as_of) {
      state.bars = (state.blindReplay.fullBars || []).filter((b) => String(b.time) <= String(action.as_of));
    } else if (!state.blindReplay.enabled && state.blindReplay.fullBars) {
      state.bars = state.blindReplay.fullBars.slice();
    }
    callbacks.renderBaseChart();
  }
}

export async function readSseEndpoint(url, payload, handlers) {
  const res = await fetch(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) {
    const errText = await res.text();
    throw new Error(`HTTP ${res.status}: ${errText}`);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const dispatch = (rawEvent) => {
    const lines = rawEvent.split('\n');
    let evt = 'message';
    const dataLines = [];
    for (const line of lines) {
      if (line.startsWith('event:')) evt = line.slice(6).trim();
      else if (line.startsWith('data:')) dataLines.push(line.slice(5).trim());
    }
    if (!dataLines.length) return;
    let parsed = {};
    try { parsed = JSON.parse(dataLines.join('\n')); } catch { parsed = { text: dataLines.join('\n') }; }
    if (handlers[evt]) handlers[evt](parsed);
  };

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let sep;
    while ((sep = buffer.indexOf('\n\n')) >= 0) {
      const chunk = buffer.slice(0, sep);
      buffer = buffer.slice(sep + 2);
      if (chunk.trim()) dispatch(chunk);
    }
  }
  if (buffer.trim()) dispatch(buffer);
}

export function renderChatMessages(messages) {
  const stream = $('chatStream');
  if (!stream) return;
  stream.innerHTML = '';
  if (!messages || !messages.length) {
    // 为什么这么写：新用户打开右侧栏时不知道该问什么，空面板等于浪费一半屏幕。
    // 这里放三句「可以直接点」的示例，用大白话描述真实用法，点一下就等于自己输入并发送，
    // 比列一堆功能名词更能让人上手。
    const empty = el('div', 'chat-empty-card chat-empty-hint');
    const rawSym = String(state.symbol || '').replace(/^US:|^OKX:/, '');
    const name = (state.symbolMeta && state.symbolMeta.name_zh) || rawSym || '这只股票';
    empty.appendChild(el('div', 'chat-hint-title', `想了解${name}？可以直接点下面的问题，也可以自己输入`));
    const list = el('div', 'chat-hint-list');
    const guides = [
      `帮我分析最近 5 个交易日${name}的股价走势`,
      `${name}目前处于什么趋势中？`,
      `就${name}现在的走势而言，反转信号是什么？`,
    ];
    for (const q of guides) {
      const chip = el('button', 'chat-hint-chip', q);
      chip.type = 'button';
      chip.addEventListener('click', () => sendChatMessage(q));
      list.appendChild(chip);
    }
    empty.appendChild(list);
    stream.appendChild(empty);
    return;
  }
  for (const m of messages) {
    const row = el('div', `chat-msg ${m.role === 'user' ? 'msg-user' : 'msg-ai'}`);
    const body = el('div', 'msg-body');
    body.innerHTML = m.role === 'user' ? escHtml(m.content || '') : renderMarkdown(m.content || '');
    row.appendChild(body);
    if (m.anchor && Array.isArray(m.anchor.replay_steps) && m.anchor.replay_steps.length) {
      appendReplayStepsCard(row, m.anchor.replay_steps);
    }
    stream.appendChild(row);
  }
  stream.scrollTop = stream.scrollHeight;
}

export async function sendChatMessage(rawText) {
  if (state.isStreaming) return;
  const text = String(rawText || '').trim();
  if (!text && !(state.attachments || []).length) return;

  const stream = $('chatStream');
  if (!stream) return;
  const emptyHint = stream.querySelector('.chat-empty-hint');
  if (emptyHint) emptyHint.remove();

  const uRow = el('div', 'chat-msg msg-user');
  uRow.appendChild(el('div', 'msg-body', text));
  stream.appendChild(uRow);

  const aRow = el('div', 'chat-msg msg-ai');
  const tracePill = el('div', 'msg-trace-pill', '思考与工具准备中...');
  const aBody = el('div', 'msg-body');
  aRow.appendChild(tracePill);
  aRow.appendChild(aBody);
  stream.appendChild(aRow);
  stream.scrollTop = stream.scrollHeight;

  state.isStreaming = true;
  let fullText = '';
  let rafPending = false;
  const scheduleRenderMd = () => {
    if (rafPending) return;
    rafPending = true;
    requestAnimationFrame(() => {
      rafPending = false;
      aBody.innerHTML = renderMarkdown(fullText);
      stream.scrollTop = stream.scrollHeight;
    });
  };

  try {
    await readSseEndpoint('/api/chat/stream', {
      thread_id: state.activeThreadId,
      sheet_id: state.activeSheetId,
      sheet_name: state.activeSheetName,
      symbol: state.symbol,
      timeframe: state.tf,
      message: text,
      selected_pin: state.selectedPinObj,
      action_deltas: state.actionDeltas,
      attachments: state.attachments || [],
      workspace_context: {
        liveSession: state.liveSession,
        compareSymbols: state.compareSymbols,
        gridLayout: state.gridLayout,
        riskPlan: state.riskPlan,
      },
    }, {
      trace: (d) => {
        tracePill.textContent = `${d.mode || 'react'} · ${d.model || 'desk'} · ${d.react_rounds ?? 0} 轮工具`;
      },
      workspace_action: (d) => {
        applyWorkspaceAction(d);
      },
      canvas_action: (d) => {
        if (d && d.primitive) {
          const idx = state.aiDrawings.findIndex((p) => p.id === d.primitive.id);
          if (idx >= 0) state.aiDrawings[idx] = d.primitive;
          else state.aiDrawings.push(d.primitive);
          state.showAiLayer = true;
          callbacks.updateChartToolbarState();
          callbacks.renderBaseChart();
        }
      },
      replay_plan: (d) => {
        if (d && Array.isArray(d.steps)) appendReplayStepsCard(aRow, d.steps);
      },
      token: (d) => {
        fullText += String(d.text || '');
        scheduleRenderMd();
      },
      error: (d) => {
        fullText += `\n\n> 错误: ${d.message || '请求失败'}`;
        scheduleRenderMd();
      },
      done: () => {
        aBody.innerHTML = renderMarkdown(fullText);
        state.actionDeltas = [];
        state.attachments = [];
        const strip = $('attachStrip');
        if (strip) strip.innerHTML = '';
        callbacks.syncRiskBarDelta('');
      },
    });
  } catch (err) {
    aBody.innerHTML = renderMarkdown(`请求异常: ${err.message || err}`);
  } finally {
    state.isStreaming = false;
    callbacks.scheduleSaveSheet();
  }
}

export async function explainPinStream(pin) {
  const key = `${pin.time}|${pin.category}|${pin.title}`;
  if (state._pinExplainLock === key || state.isStreaming) return;
  state._pinExplainLock = key;
  const stream = $('chatStream');
  if (!stream) return;
  const aRow = el('div', 'chat-msg msg-ai');
  const tracePill = el('div', 'msg-trace-pill', `图钉归因: [${pin.category}] ${pin.time}`);
  const aBody = el('div', 'msg-body');
  aRow.appendChild(tracePill);
  aRow.appendChild(aBody);
  stream.appendChild(aRow);
  let fullText = '';
  try {
    await readSseEndpoint('/api/agent/pin-stream', { pin, sheet_id: state.activeSheetId, thread_id: state.activeThreadId }, {
      token: (d) => {
        fullText += String(d.text || '');
        aBody.innerHTML = renderMarkdown(fullText);
        stream.scrollTop = stream.scrollHeight;
      },
    });
  } catch {
    // Fallback silent
  } finally {
    state._pinExplainLock = '';
  }
}

export async function openVaultModal() {
  const modal = $('vaultModal');
  if (!modal) return;
  try {
    const res = await fetch('/api/llm/config');
    if (res.ok) {
      const data = await res.json();
      state.vaultPresets = data.presets || {};
      state.vaultConfig = data.config || {};
      const sel = $('cfgProvider');
      sel.innerHTML = '';
      for (const [k, v] of Object.entries(state.vaultPresets)) {
        const opt = document.createElement('option');
        opt.value = k;
        opt.textContent = v.label || k;
        sel.appendChild(opt);
      }
      sel.value = state.vaultConfig.provider || 'deepseek';
      $('cfgBaseUrl').value = state.vaultConfig.base_url || '';
      $('cfgModel').value = state.vaultConfig.model || '';
      $('maskedHint').textContent = state.vaultConfig.has_key ? `已存 (${state.vaultConfig.masked_key})` : '未设置';
      $('cfgApiKey').value = '';
    }
  } catch {
    // Ignore
  }
  modal.style.display = 'flex';
}

// 为什么单独抽一个函数：输入框在「打字 / 发送后清空 / 点示例按钮填充」三种时机都要重算高度，
// 只有一处置 auto 再读 scrollHeight 才不会出现越撑越大的经典坑，并统一封顶 160px。
function autoGrowComposer(input) {
  if (!input) return;
  input.style.height = 'auto';
  input.style.height = `${Math.min(input.scrollHeight, 160)}px`;
  input.style.overflowY = input.scrollHeight > 160 ? 'auto' : 'hidden';
}

export function bindCopilotControls() {
  const form = $('chatForm');
  const input = $('chatInput');
  if (form && input) {
    form.addEventListener('submit', (e) => {
      e.preventDefault();
      const val = input.value;
      input.value = '';
      autoGrowComposer(input);
      sendChatMessage(val);
    });
    input.addEventListener('keydown', (e) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        const val = input.value;
        input.value = '';
        autoGrowComposer(input);
        sendChatMessage(val);
      }
    });
    input.addEventListener('input', () => autoGrowComposer(input));
    input.addEventListener('focus', () => autoGrowComposer(input));
    autoGrowComposer(input);
  }

  $('btnOpenVault')?.addEventListener('click', openVaultModal);
  $('btnCloseVault')?.addEventListener('click', () => { const m = $('vaultModal'); if (m) m.style.display = 'none'; });
  $('cfgProvider')?.addEventListener('change', (e) => {
    const p = state.vaultPresets[e.target.value];
    if (p) {
      $('cfgBaseUrl').value = p.base_url || '';
      $('cfgModel').value = p.model || '';
    }
  });
  $('btnSaveVault')?.addEventListener('click', async () => {
    const res = await fetch('/api/llm/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        provider: $('cfgProvider').value,
        base_url: $('cfgBaseUrl').value,
        model: $('cfgModel').value,
        api_key: $('cfgApiKey').value,
      }),
    });
    const m = $('vaultModal');
    if (res.ok && m) m.style.display = 'none';
    else if (!res.ok) alert((await res.json().catch(() => ({}))).detail || '保存失败');
  });
  $('btnClearKey')?.addEventListener('click', async () => {
    await fetch('/api/llm/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ provider: $('cfgProvider').value, clear_key: true }),
    });
    openVaultModal();
  });

  $('btnHistoryToggle')?.addEventListener('click', async () => {
    const panel = $('historyPanel');
    if (!panel) return;
    const open = panel.style.display !== 'flex';
    panel.style.display = open ? 'flex' : 'none';
    if (!open) return;
    const res = await fetch(`/api/agent/threads?symbol=${encodeURIComponent(state.symbol)}`);
    if (!res.ok) return;
    const data = await res.json();
    const list = $('historyList');
    if (!list) return;
    list.innerHTML = '';
    for (const th of data.threads || []) {
      const card = el('div', 'history-item');
      card.innerHTML = `<b>${escHtml(th.title || '新对话')}</b><span style="font-size:11px;color:var(--text-muted);">${th.symbol || ''} · ${th.message_count || 0} 条</span>`;
      card.addEventListener('click', async () => {
        const dRes = await fetch(`/api/agent/threads/${encodeURIComponent(th.thread_id)}`);
        if (dRes.ok) {
          const detail = await dRes.json();
          state.activeThreadId = th.thread_id;
          renderChatMessages(detail.messages || []);
          panel.style.display = 'none';
        }
      });
      list.appendChild(card);
    }
  });
  $('btnCloseHistory')?.addEventListener('click', () => { const p = $('historyPanel'); if (p) p.style.display = 'none'; });
  $('btnNewThread')?.addEventListener('click', async () => {
    const res = await fetch('/api/agent/threads', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sheet_id: state.activeSheetId, symbol: state.symbol, title: `${state.symbol} 新对话` }),
    });
    if (res.ok) {
      const data = await res.json();
      state.activeThreadId = data.thread.thread_id;
      renderChatMessages([]);
    }
  });
  $('btnAttachMedia')?.addEventListener('click', () => $('mediaInput')?.click());
  $('mediaInput')?.addEventListener('change', (e) => {
    for (const file of e.target.files || []) {
      const reader = new FileReader();
      reader.onload = () => {
        state.attachments.push({ name: file.name, mime_type: file.type, data_url: String(reader.result || '') });
        const strip = $('attachStrip');
        if (strip) strip.appendChild(el('span', 'attach-chip', file.name));
      };
      reader.readAsDataURL(file);
    }
  });
  $('btnExpandComposer')?.addEventListener('click', () => {
    const inp = $('chatInput');
    if (inp) inp.rows = inp.rows === 1 ? 5 : 1;
  });
  $('btnEvalRiskDelta')?.addEventListener('click', () => {
    sendChatMessage('请结合我刚刚在图上拖动修改的风控止盈/止损线或趋势线锚点，量化评估结构变化与盈亏比。');
  });
  $('btnDismissDelta')?.addEventListener('click', () => {
    state.actionDeltas = [];
    callbacks.syncRiskBarDelta('');
  });
}
