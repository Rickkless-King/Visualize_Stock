/* Visualize_Stock · 地区语言层（非中国访客：简体中文 → English）
 *
 * 为什么是运行时词典而不是两套 HTML：
 *   被验收过的 index.html 一个字节都不能改。这里只在 lang=en 时，
 *   把 DOM 文本节点 / 属性 / canvas 文字 / 弹窗里的中文按词典换掉；
 *   lang=zh 时本文件直接返回，中文用户体验零变化。
 *
 * 覆盖范围：静态文案、JS 动态生成的文案、MutationObserver 捕获的新节点、
 * fillText 画布文字（时段底色标签、空态）、alert/confirm/prompt、document.title。
 * 不覆盖：用户输入的标的中文名、Agent 正文（Agent 侧已有英文提示词）。
 */
(() => {
  'use strict';
  if (window.__SITE_LANG__ !== 'en') return;

  // 精确整串替换：key 必须是 index.html 里出现的完整中文片段。
  const DICT = {
    // ---- 品牌 / 标题 ----
    'Visualize_Stock · 人机共执一笔投研与风控工作台': 'Visualize_Stock · Human-AI Research & Risk Workbench',
    '你想要实现的，AI都能帮到你': 'Whatever you want to achieve, AI can help you get there',
    'Visualize_Stock': 'Visualize_Stock',
    'Agent 协同台': 'Agent Desk',
    '历史对话': 'Conversation History',
    '历史': 'History',
    '当前标的': 'Current symbol',
    '全部标的': 'All symbols',
    '新对话': 'New conversation',
    '新标签页': 'New tab',
    '空白': 'Blank',
    // ---- 顶栏 ----
    '已实时保存': 'Saved just now',
    '美东时间 --:--:--': 'ET --:--:--',
    '切换深色 / 浅色研报主题': 'Toggle dark / light research theme',
    '配置模型连接与 API Key': 'Configure model connection & API key',
    '浅色': 'Light',
    '深色': 'Dark',
    '内置免费 · 打开即用': 'Built-in free models · ready to use',
    '自带 API Key 直连': 'Bring your own API key',
    ' · 演示模式': ' · Demo mode',
    ' · 离线样例': ' · Offline sample',
    // ---- 搜索 / 周期 ----
    '代码或简称 (NVDA / 英伟达 / BTC-USDT)...': 'Ticker or name (NVDA / NVIDIA / BTC-USDT)...',
    '输入代码或简称（NVDA / 英伟达 / BTC-USDT / 比特币）回车打开...': 'Type a ticker or name (NVDA / NVIDIA / BTC-USDT / Bitcoin) then press Enter...',
    '输入 AMD / QQQ / SPY / BTC-USDT...': 'Type AMD / QQQ / SPY / BTC-USDT...',
    '分时': 'Intraday',
    '1D': '1D', '1W': '1W', '1M': '1M', '1Q': '1Q',
    '同图叠加对比标的（自动切换 0% 收益率对齐）': 'Overlay comparison symbols (auto 0% return alignment)',
    '同图叠加对比（最多 4 只 · 0% 左端对齐）': 'Overlay comparison (up to 4 · 0% left-aligned)',
    '对比': 'Compare',
    '切换单图 / 双图 / 四宫格对比视图': 'Switch single / dual / 2x2 comparison view',
    '1×1 单图主视图': '1x1 single chart',
    '1×2 左右双图对比': '1x2 side-by-side comparison',
    '2×2 当前股四周期共振': '2x2 four timeframes of this symbol',
    '2×2 同业四股共振': '2x2 peer symbols',
    '分屏': 'Split view', '双图': 'Dual chart', '四宫格': '2x2 grid', '视图': 'View',
    '切换「纯折线」与「已收盘K线 + 实时线」': 'Toggle pure line vs. closed candles + live line',
    '纯折线': 'Pure line', 'K线+实时': 'Candles + live',
    '多选移动平均线周期 (MA5/10/20/50/60/120/200)': 'Select moving-average periods (MA5/10/20/50/60/120/200)',
    '移动均线 (可多选)': 'Moving averages (multi-select)',
    '均线 MA': 'MA lines',
    '清空': 'Clear',
    'MA5 · 周线': 'MA5 · weekly', 'MA10 · 双周': 'MA10 · biweekly', 'MA20 · 月均线': 'MA20 · monthly',
    'MA50 · 机构季线': 'MA50 · quarterly', 'MA60 · 生命线': 'MA60 · lifeline',
    'MA120 · 半年线': 'MA120 · half-year', 'MA200 · 牛熊年线': 'MA200 · yearly',
    '开启画布可拖拽『入场 / 止损 / 止盈』三线风控尺': 'Enable draggable Entry / Stop / Target risk ruler',
    '风控尺': 'Risk ruler', '入场': 'Entry', '止损': 'Stop', '止盈': 'Target',
    '过滤事件图钉类别': 'Filter event-pin categories',
    '[E] 财报披露': '[E] Earnings release',
    '[S] 拆股除权': '[S] Split / ex-rights',
    '[D] 现金派息': '[D] Dividend',
    '[!] 跳空/放量异动': '[!] Gap / volume spike',
    '图钉': 'Pins',
    '一键显隐 L2 AI 复盘画线层': 'Show / hide L2 AI replay drawing layer',
    '清空当前 AI 复盘与分叉画线（底图毫发无损）': 'Clear AI replay & fork drawings (base chart untouched)',
    '清空图层': 'Clear layers',
    'AI图层': 'AI layer',
    '展开/收起底层数据与卡尺核验抽屉': 'Expand / collapse the data & caliper audit drawer',
    '图钉/催化事实卡': 'Pins / catalyst fact cards',
    'K线底层合成核对': 'Underlying bar composition audit',
    '拐点几何卡尺': 'Pivot geometry caliper',
    '数据源与API体检': 'Data source & API health check',
    '正在加载 Python 拐点卡尺...': 'Loading Python pivot caliper...',
    // ---- 画布 / 时段 ----
    '盘前交易中': 'Pre-market · live', '盘中交易中': 'Regular hours · live',
    '盘后交易中': 'After-hours · live', '夜盘交易中': 'Overnight · live',
    '休市中': 'Market closed', '交易中': 'Live',
    '盘前': 'Pre-market', '盘中': 'Regular hours', '盘后': 'After-hours', '夜盘': 'Overnight',
    '今日': 'Today', '现在': 'Now', '休市': 'Closed', '美东': 'ET',
    '美东时间': 'ET', '离线样例': 'offline sample',
    '前复权': 'Forward-adjusted', '现货实时': 'Spot live',
    '收盘→现价': 'Close → live',
    '暂无分时数据（该标的可能不支持盘中分时）': 'No intraday data (this symbol may not support intraday)',
    '请先选择标的': 'Select a symbol first',
    '请先选择一只标的后再发起分析。': 'Select a symbol before starting an analysis.',
    '正在跳': 'Ticking',
    '最高 $360.83': 'High $360.83',
    '现货': 'Spot',
    // ---- 左侧 landing ----
    'NVDA分析': 'NVDA analysis',
    '英伟达': 'NVIDIA', '苹果': 'Apple', '特斯拉': 'Tesla', '超威半导体': 'AMD',
    '比特币': 'Bitcoin', '纳指100ETF': 'Nasdaq 100 ETF',
    '同图叠加 ETH-USDT 对比近期强弱': 'Overlay ETH-USDT to compare recent strength',
    '帮我在图上设一组盈亏比大于 2 的参考止损止盈线': 'Set reference stop / target lines with R:R above 2',
    '现在多少钱': 'What is the price now',
    '请解读上传附件': 'Analyze the uploaded attachment',
    '请评估当前止盈止损三线设置': 'Evaluate my current stop / target lines',
    '已经在手边': 'already at hand',
    // ---- 右侧 Agent ----
    '查看、搜索、重命名或删除历史对话': 'View, search, rename or delete conversations',
    '开启全新隔离对话': 'Start a new isolated conversation',
    '清理空会话': 'Prune empty conversations',
    '搜标题或内容关键词...': 'Search titles or content...',
    '无': 'None',
    '暂无匹配的对话记录。': 'No matching conversations.',
    '重命名当前工作表标签：': 'Rename this worksheet tab:',
    '确认删除?': 'Delete?',
    '工具调用': 'Tool calls',
    '思考链': 'Reasoning trace',
    '该模型本轮没有返回思考链，也没有调用工具。': 'The model returned neither a reasoning trace nor tool calls this turn.',
    '过程': 'Process',
    '正在思考…': 'Thinking…',
    '正在感知画布上下文...': 'Sensing canvas context...',
    '点击高亮这一句对应的图层': 'Click to highlight the layer for this line',
    '展开 Agent 推演 ▸': 'Expand Agent walkthrough ▸',
    'Agent 实时感知当前折线/K线、均线系统、四宫格与风控线：': 'Agent senses the current line / candles, moving averages, 2x2 grid and risk lines:',
    '未知模型': 'Unknown model',
    '未配置（本地规则预览）': 'Not configured (local rule preview)',
    '上传图片、音视频，或 Ctrl+V 粘贴截图': 'Upload images, audio, video, or Ctrl+V paste a screenshot',
    '展开/收起长文本编辑区': 'Expand / collapse the editor',
    'Ctrl+V 贴图 · @表名 跨表': 'Ctrl+V paste image · @sheet to cross-reference',
    '发送': 'Send',
    '输入分析指令（如：叠 AMD 与 QQQ 对比 / 切四宫格看四周期共振 / 设盈亏比>2止损线）... Enter 发送，Shift+Enter 换行':
      'Ask an analysis question (e.g. overlay AMD vs QQQ / 2x2 four timeframes / set a stop line with R:R>2)... Enter to send, Shift+Enter for newline',
    '设盈亏比>2止损线': 'set a stop line with R:R>2',
    '叠 AMD 与 QQQ 对比': 'overlay AMD vs QQQ',
    '切四宫格看四周期共振': '2x2 four timeframes',
    // ---- 风控 / 事件 ----
    '盈亏比<2R': 'R:R < 2',
    '盈亏比达标': 'R:R on target',
    '点此让 Agent 评估': 'Click to have the Agent evaluate',
    '当下 ▸ 未来事件催化 (': 'Now ▸ Upcoming catalysts (',
    '查看事件信源': 'View event sources',
    '· 距今约': ' · about',
    '个交易日': ' trading days away',
    '收起右侧 Agent · 展开未来事件催化时间轴': 'Collapse the Agent · expand the catalyst timeline',
    '左右拖动调整宽度': 'Drag left / right to resize',
    // ---- 模型连接中心 ----
    '模型连接中心 (本地密钥隔离)': 'Model Connection Center (local key isolation)',
    '「内置免费」打开网站即可使用，无需配置；「自带 API Key」填你自己的密钥即可直连。密钥仅保存在本地 ':
      'Built-in free models work out of the box; bring your own API key to connect directly. Keys stay local in ',
    ' 中，公网演示模式下服务端保险箱自动锁定。':
      ' only. In public demo mode the server-side vault is locked.',
    '模型路由预设': 'Model routing preset',
    '模型名称 (Model)': 'Model name',
    'API Base URL': 'API base URL',
    'API Key ': 'API key ',
    '粘贴 sk-...（留空则沿用现有 Key）': 'Paste sk-... (leave blank to keep the current key)',
    '清空本地 Key': 'Clear local key',
    '保存配置': 'Save configuration',
    '连接中心': 'Connection center',
    // ---- toast / 错误 ----
    '保存失败': 'Save failed',
    '公网模式下保险箱已锁定': 'Vault is locked in public mode',
    '加载行情失败': 'Failed to load quotes',
    '加载行情超时，请稍后重试': 'Quote loading timed out, please retry',
    '请求失败': 'Request failed',
    '调用出错': 'Tool call failed',
    '最多同时打开 10 个标签页（每个标签都在拉实时行情）。请先关掉一个再新建。':
      'You can open at most 10 tabs (each streams live quotes). Close one before opening another.',
    '已切换至': 'Switched to',
    '已切至分时': 'Switched to intraday',
    '已开启全新隔离会话': 'Started a new isolated conversation',
    '已开启可拖拽三线风控尺': 'Enabled the draggable three-line risk ruler',
    '已更新对比序列': 'Updated the comparison series',
    '已移除对比序列': 'Removed the comparison series',
    '已清空本地 Key': 'Cleared the local key',
    '已清空画线层': 'Cleared the drawing layer',
    '已自动保存当前研究工作表': 'Auto-saved the current worksheet',
    '已重置视图缩放': 'Reset the view zoom',
    '已隐藏AI层': 'Hid the AI layer',
    '模型配置已更新': 'Model configuration updated',
    // ---- 过程面板动态 ----
    '过程 · ': 'Process · ',
    ' 轮': ' rounds',
    ' 次工具': ' tool calls',
    '轮工具': ' tool calls',
    '次工具': ' tool calls',
    '低': 'Low', '开': 'Open', '高': 'High', '量': 'Vol',
    '收': 'Close',
    '日期：': 'Date: ',
    '主图涨幅:': 'Chart change:',
  };

  // K 线悬停 tooltip 用单字 OHLCV 拼价（"开 $1 · 高 $2"）。单字不进通用词典，
  // 只在这里按「独立 token」替换，避免把正常中文句子里的开/高/低/收/量也翻掉。
  const OHLCV_TOKEN = { '开': 'Open', '高': 'High', '低': 'Low', '收': 'Close', '量': 'Vol' };

  // 含 ${label} 变量的整句（示例问题 / 会话提示）：先整体翻译，避免逐词替换留下"把 … 给我"这种残句。
  const SENTENCE_PATTERNS = [
    [/^工作表「(.+)」专属会话已就绪$/, (m) => `Worksheet "${m[1]}" is ready`],
    [/^已物理隔离切换至「(.+)」独立会话。$/, (m) => `Switched to the isolated session for "${m[1]}".`],
    [/^把 (.+?) 近三个月走势分三步边讲边画给我$/, (m) => `Walk me through ${m[1]}'s last 3 months in three steps, drawing as you go`],
    [/^帮我看看 (.+?) 现在是趋势还是震荡，反转信号是什么$/, (m) => `Is ${m[1]} trending or ranging now, and what are the reversal signals?`],
    [/^帮我看看 (.+?) 现在是趋势还是震荡$/, (m) => `Is ${m[1]} trending or ranging now?`],
    // 兜底：若节点先被逐词替换成"Now是趋势"，整句仍要救回来（观察到浏览器里发生过）。
    [/^帮我看看 (.+?) Now是趋势还是震荡，反转信号是什么$/, (m) => `Is ${m[1]} trending or ranging now, and what are the reversal signals?`],
    [/^帮我看看 (.+?) Now是趋势还是震荡$/, (m) => `Is ${m[1]} trending or ranging now?`],
    [/^把 QQQ 叠加到当前图上，看 (.+?) 相对大盘的强弱$/, (m) => `Overlay QQQ on the chart and show ${m[1]}'s strength vs. the market`],
  ];

  // 仅对"整串等于 key"或"以 key 开头/结尾"的节点做替换；避免误伤数字与代码。
  const PREFIX_KEYS = Object.keys(DICT).filter((k) => k.length >= 2);

  const seen = new WeakSet();

  function translateText(raw) {
    if (typeof raw !== 'string' || !/[^\x00-\x7f]/.test(raw)) return raw;
    let out = raw;
    // 1) 整串精确命中优先
    if (Object.prototype.hasOwnProperty.call(DICT, out.trim())) {
      const key = out.trim();
      const lead = out.slice(0, out.indexOf(key));
      const tail = out.slice(out.indexOf(key) + key.length);
      return lead + DICT[key] + tail;
    }
    // 2) 含变量的整句（先于分词替换，保住语义）
    for (const [pattern, build] of SENTENCE_PATTERNS) {
      const match = out.match(pattern);
      if (match) {
        // 捕获组里是标的名（英伟达/特斯拉…）：同样过一遍词典，翻成 NVIDIA/Tesla。
        const cleaned = match.slice();
        for (let i = 1; i < cleaned.length; i++) cleaned[i] = translateText(cleaned[i]);
        return build(cleaned);
      }
    }
    // 3) 时间格式：03时11分06秒 → 03:11:06（只动这条固定模式，不碰单字"时/分/秒"）
    out = out.replace(/(\d{1,2})时(\d{1,2})分(\d{1,2})秒/g, '$1:$2:$3');
    // 4) OHLCV 单字标签：仅在「行首/·后 + 单字 + 空格」的独立 token 位置替换。
    out = out.replace(/(^|·\s*)([开高低收量])(?=\s)/g, (full, lead, ch) => lead + (OHLCV_TOKEN[ch] || ch));
    // 3) 前缀/子串（长 key 优先，避免"分时"抢先替换掉更长词条）
    const sorted = PREFIX_KEYS.slice().sort((a, b) => b.length - a.length);
    for (const k of sorted) {
      if (out.includes(k)) out = out.split(k).join(DICT[k]);
    }
    return out;
  }

  function translateNode(node) {
    if (!node || seen.has(node)) return;
    seen.add(node);
    if (node.nodeType === Node.TEXT_NODE) {
      const original = node.nodeValue || '';
      const next = translateText(original);
      if (next !== original) node.nodeValue = next;
      return;
    }
    if (node.nodeType !== Node.ELEMENT_NODE) return;
    for (const attr of ['title', 'placeholder', 'aria-label', 'alt']) {
      const val = node.getAttribute && node.getAttribute(attr);
      if (!val) continue;
      const next = translateText(val);
      if (next !== val) node.setAttribute(attr, next);
    }
  }

  function walk(root) {
    if (!root || root.nodeType === Node.TEXT_NODE) { translateNode(root); return; }
    translateNode(root);
    const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    let n;
    while ((n = walker.nextNode())) translateNode(n);
  }

  document.title = translateText(document.title);
  document.documentElement.setAttribute('lang', 'en');

  walk(document.body || document.documentElement);

  // 搜索框的 value 是 JS 属性赋值，不是 DOM 文本节点；只在"代码 · 中文名"展示态翻译，
  // 用户输入过程（输入框获得焦点）绝不改动，避免破坏搜索。
  function patchOmniboxDisplayValue() {
    const el = document.getElementById('symbolOmnibox');
    if (!el || el.__i18nValuePatched) return;
    el.__i18nValuePatched = true;
    const desc = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value');
    Object.defineProperty(el, 'value', {
      configurable: true,
      get() { return desc.get.call(this); },
      set(v) {
        const text = typeof v === 'string' ? v : '';
        const display = document.activeElement !== this && /^[A-Z]{1,8}(?:[.:-][A-Z0-9]+)* · /.test(text);
        desc.set.call(this, display ? translateText(text) : text);
      },
    });
  }
  // 脚本在 <head> 加载，DOM 尚未就绪：DOMContentLoaded 后再挂 value 拦截器。
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', patchOmniboxDisplayValue, { once: true });
  } else {
    patchOmniboxDisplayValue();
  }

  // 动态渲染：MutationObserver 捕获 innerHTML / textContent 之后新增的节点与属性变化。
  const observer = new MutationObserver((records) => {
    patchOmniboxDisplayValue();
    for (const rec of records) {
      if (rec.type === 'childList') {
        rec.addedNodes.forEach(walk);
      } else if (rec.type === 'characterData') {
        translateNode(rec.target);
      } else if (rec.type === 'attributes') {
        translateNode(rec.target);
      }
    }
  });
  observer.observe(document.documentElement, {
    subtree: true, childList: true, characterData: true, attributes: true,
  });

  // 画布文字：时段标签、空态等由 Canvas 直接绘制，DOM 观察不到。
  const proto = window.CanvasRenderingContext2D && window.CanvasRenderingContext2D.prototype;
  if (proto && !proto.__i18nPatched) {
    const origFill = proto.fillText;
    proto.fillText = function (text, ...rest) {
      return origFill.call(this, translateText(text), ...rest);
    };
    proto.__i18nPatched = true;
  }

  // 原生弹窗
  const origAlert = window.alert;
  window.alert = (msg) => origAlert.call(window, translateText(msg));
  const origConfirm = window.confirm;
  window.confirm = (msg) => origConfirm.call(window, translateText(msg));
  const origPrompt = window.prompt;
  window.prompt = (msg, def) => origPrompt.call(window, translateText(msg), def);

  window.__I18N_READY__ = true;
})();
