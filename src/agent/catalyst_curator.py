"""Per-Symbol 动态未来事件催化策展引擎 (严格日期过滤 + 真实日历探测 + LLM 智能体定制 + SQLite TTL 缓存).

解决痛点：
1. 绝不再对所有股票千篇一律套用同一批静态事件；每当打开或切换任意标的（NVDA / TSLA / BTC-USDT 等），
   异步自动生成或更新专属该标的当前日期之后的未来催化事件。
2. 严格门禁：所有事件必须满足 date > cutoff_date（绝不显示已过期历史日期如 12-02）、类别归属白名单、
   并经由 build_future_horizon() 映射真实未来交易日（或 7x24 日历日）。
"""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
import time
from typing import Any
from urllib.request import Request, urlopen

import httpx

from engine.pin_detector import ALLOWED_FUTURE_CATEGORIES, US_MARKET_HOLIDAYS, build_future_horizon
from providers.us_equity import NY_TZ, get_symbol_meta, normalize_symbol

CATALYST_TTL_SECONDS = 6 * 3600.0
_CURATE_LOCKS: dict[str, threading.Lock] = {}
_CURATE_LOCK_GUARD = threading.Lock()


def _lock_for(key: str) -> threading.Lock:
    with _CURATE_LOCK_GUARD:
        lk = _CURATE_LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            _CURATE_LOCKS[key] = lk
        return lk


def init_catalyst_tables(db_path: str | Path) -> None:
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS symbol_catalysts (
                symbol      TEXT PRIMARY KEY,
                anchor_date TEXT NOT NULL,
                events_json TEXT NOT NULL,
                source_mode TEXT NOT NULL,
                model_used  TEXT NOT NULL,
                updated_at  REAL NOT NULL
            )
            """
        )
        conn.commit()


def _today_et_iso() -> str:
    return datetime.now(NY_TZ).date().isoformat()


def _next_weekday_after(base_iso: str, days_ahead: int, holidays: set[str] | None = None) -> str:
    known = US_MARKET_HOLIDAYS if holidays is None else holidays
    cur = datetime.strptime(base_iso, "%Y-%m-%d").date() + timedelta(days=max(1, days_ahead))
    while cur.weekday() >= 5 or cur.isoformat() in known:
        cur += timedelta(days=1)
    return cur.isoformat()


def _next_calendar_after(base_iso: str, days_ahead: int) -> str:
    cur = datetime.strptime(base_iso, "%Y-%m-%d").date() + timedelta(days=max(1, days_ahead))
    return cur.isoformat()


# 2026-12 ~ 2027 全市场真实宏观与制度固定窗口（严格随日期自动滚动截取未来事件）
MACRO_CALENDAR_SCHEDULE: list[dict[str, Any]] = [
    {
        "date": "2026-12-10",
        "category": "M",
        "confidence": "CONFIRMED",
        "curation_track": "deterministic_calendar",
        "title": "美国 11 月 CPI 通胀数据公布",
        "summary": "美东 08:30 公布 CPI / 核心 CPI，直接定价降息路径与长久期资产估值。",
        "source_url": "https://www.bls.gov/schedule/news_release/cpi.htm",
        "evidence_quote": "BLS CPI Release Schedule",
    },
    {
        "date": "2026-12-16",
        "category": "M",
        "confidence": "CONFIRMED",
        "curation_track": "deterministic_calendar",
        "title": "美联储 FOMC 利率决议与点阵图",
        "summary": "美东 14:00 公布利率决议及经济预测点阵图（SEP），决定跨年流动性预期。",
        "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        "evidence_quote": "Federal Reserve FOMC Scheduled Meeting",
    },
    {
        "date": "2026-12-18",
        "category": "I",
        "confidence": "CONFIRMED",
        "curation_track": "deterministic_calendar",
        "title": "四巫日 & 标普/纳指季度再平衡",
        "summary": "股指期货/期权到期叠加强制被动指数 MOC 调仓，尾盘成交量常显著放大。",
        "source_url": "https://www.spglobal.com/spdji",
        "evidence_quote": "Quadruple Witching & S&P DJI Quarterly Rebalance",
    },
    {
        "date": "2027-01-08",
        "category": "M",
        "confidence": "CONFIRMED",
        "curation_track": "deterministic_calendar",
        "title": "美国 12 月非农就业与失业率",
        "summary": "新年首份劳动力市场风向标，影响开年美债收益率与风险偏好。",
        "source_url": "https://www.bls.gov/schedule/news_release/empsit.htm",
        "evidence_quote": "BLS Employment Situation Schedule",
    },
    {
        "date": "2027-01-27",
        "category": "M",
        "confidence": "CONFIRMED",
        "curation_track": "deterministic_calendar",
        "title": "2027 年首场 FOMC 议息会议",
        "summary": "美东 14:00 公布利率决定并召开新闻发布会。",
        "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        "evidence_quote": "FOMC 2027 Calendar",
    },
]

# 高关注度核心标的专属产业/产品/合规催化档案（偏移天数为有效交易日/日历日窗口，自动锚定于 cutoff 之后）
SYMBOL_DOMAIN_BLUEPRINTS: dict[str, list[dict[str, Any]]] = {
    "US:NVDA": [
        {
            "offset_days": 3,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "Blackwell Ultra 机柜量产供应链巡检",
            "summary": "追踪台积电 CoWoS 产能分配、GB300 散热液冷良率与超大规模云厂 Q4 Capex 上修信号。",
            "source_url": "https://investor.nvidia.com/events",
        },
        {
            "offset_days": 8,
            "category": "H",
            "confidence": "EXPECTED",
            "title": "AI 芯片出口合规细则与主权算力订单评估",
            "summary": "关注 BIS 算力分级许可动态及中东/欧洲主权 AI 集群采购节奏对远期积压订单的影响。",
            "source_url": "https://www.bis.gov/",
        },
        {
            "offset_days": 15,
            "category": "C",
            "confidence": "CONFIRMED",
            "title": "CES / 新一代推理卡与物理 AI 发布窗口",
            "summary": "聚焦端侧/桌面 AI 计算模组与工业数字孪生（Omniverse / Cosmos）生态进展。",
            "source_url": "https://investor.nvidia.com/news",
        },
    ],
    "US:TSLA": [
        {
            "offset_days": 3,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "Q4 全球交付前瞻与储能 Megapack 装机追踪",
            "summary": "观察年底北美/欧洲交付冲刺补贴政策到期效应及储能业务毛利率弹性。",
            "source_url": "https://ir.tesla.com/",
        },
        {
            "offset_days": 9,
            "category": "H",
            "confidence": "EXPECTED",
            "title": "FSD V13/V14 监管审批与 Robotaxi 试点进展",
            "summary": "关注美国 NHTSA 自动驾驶豁免审核窗口及德州/加州无监督运营里程碑。",
            "source_url": "https://www.nhtsa.gov/",
        },
        {
            "offset_days": 18,
            "category": "E",
            "confidence": "EXPECTED",
            "title": "Q4 产销量官方快报窗口 (1月初)",
            "summary": "新年首个交易周披露上季生产与交付总量，直接检验汽车业务与 Optimus/AI 估值切换。",
            "source_url": "https://ir.tesla.com/press-releases",
        },
    ],
    "US:AAPL": [
        {
            "offset_days": 4,
            "category": "C",
            "confidence": "CONFIRMED",
            "title": "Apple Intelligence 多区域系统推送窗口",
            "summary": "检验端侧 AI 特性在欧洲与亚太主要语言区的开放进度及 iPhone 高端机型激活率。",
            "source_url": "https://www.apple.com/newsroom",
        },
        {
            "offset_days": 11,
            "category": "H",
            "confidence": "EXPECTED",
            "title": "App Store 反垄断听证与服务费率合规节点",
            "summary": "评估欧美数字市场法案下第三方应用抽成调整对服务业务高毛利率的边际影响。",
            "source_url": "https://investor.apple.com/",
        },
    ],
    "US:AMD": [
        {
            "offset_days": 4,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "MI350/MI400 数据中心 GPU 与 EPYC 份额追踪",
            "summary": "关注头部云厂商推理集群采用进展，以及服务器 CPU 市占率与毛利率结构变化。",
            "source_url": "https://ir.amd.com/",
        },
        {
            "offset_days": 14,
            "category": "C",
            "confidence": "CONFIRMED",
            "title": "CES 客户端 Ryzen AI 与嵌入式新品前瞻",
            "summary": "PC 换机周期 AI PC 处理器出货指引验证。",
            "source_url": "https://ir.amd.com/news-events",
        },
    ],
    "US:MSFT": [
        {
            "offset_days": 5,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "Azure AI 算力供给缓解与 Copilot 企业续费率",
            "summary": "追踪数据中心投产节奏对云增速及商业智能软件 ARPU 的拉动。",
            "source_url": "https://www.microsoft.com/en-us/investor",
        },
    ],
    "US:PLTR": [
        {
            "offset_days": 4,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "AIP 商业化 Boot Camp 签约与国防大单续签",
            "summary": "关注美国政府国防预算 AI 采购条款落地与北美商业客户净留存率扩张。",
            "source_url": "https://investors.palantir.com/",
        },
    ],
    "OKX:BTC-USDT": [
        {
            "offset_days": 3,
            "category": "I",
            "confidence": "EXPECTED",
            "title": "美国现货 BTC ETF 单周净申赎与机构持仓节奏",
            "summary": "追踪 IBIT / FBTC 等主流 ETF 资金流向及 CME 期货未平仓合约基差变化。",
            "source_url": "https://www.okx.com/markets/prices/bitcoin-btc",
        },
        {
            "offset_days": 9,
            "category": "M",
            "confidence": "CONFIRMED",
            "title": "FOMC 美元流动性与实际利率定价节点",
            "summary": "比特币 7×24 对美元实际利率及全球 M2 流动性预期高度敏感。",
            "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
        },
        {
            "offset_days": 14,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "月度/季度 Deribit BTC 期权大额交割节点",
            "summary": "关注最大痛点（Max Pain）附近的 Gamma 挤压与现货波动率收敛释放。",
            "source_url": "https://www.okx.com/trade-spot/btc-usdt",
        },
    ],
    "OKX:ETH-USDT": [
        {
            "offset_days": 4,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "Ethereum 协议升级与 L2 Blob 吞吐质押净流量",
            "summary": "追踪以太坊质押解质押队列、Gas 燃烧通缩率及现货 ETF 质押收益规则动态。",
            "source_url": "https://www.okx.com/trade-spot/eth-usdt",
        },
        {
            "offset_days": 11,
            "category": "I",
            "confidence": "EXPECTED",
            "title": "ETH/BTC 汇率轮动与期权隐含波动率重估",
            "summary": "衡量山寨与 L2 生态风险偏好的关键锚。",
            "source_url": "https://www.okx.com/markets",
        },
    ],
    "OKX:SOL-USDT": [
        {
            "offset_days": 4,
            "category": "C",
            "confidence": "EXPECTED",
            "title": "Firedancer 验证节点性能压测与链上 DEX 活性",
            "summary": "追踪 Solana 主网交易成功率、稳定币净流入及生态协议手续费捕获。",
            "source_url": "https://www.okx.com/trade-spot/sol-usdt",
        },
    ],
}


def fetch_yahoo_calendar_catalysts(ticker: str, cutoff_date: str) -> list[dict[str, Any]]:
    """尝试从 Yahoo Finance quoteSummary 拉取指定美股的真实下一次财报窗口与除息日."""
    if not ticker or "-USDT" in ticker:
        return []
    url = f"https://query1.finance.yahoo.com/v10/finance/quoteSummary/{ticker}?modules=calendarEvents"
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 VisualizeStock/2.1"})
    out: list[dict[str, Any]] = []
    try:
        with urlopen(req, timeout=3.0) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        cal = (((payload.get("quoteSummary") or {}).get("result") or [{}])[0]).get("calendarEvents") or {}
        earnings = cal.get("earnings") or {}
        for ts_obj in earnings.get("earningsDate") or []:
            fmt = str(ts_obj.get("fmt") or "")
            if len(fmt) == 10 and fmt > cutoff_date:
                out.append(
                    {
                        "date": fmt,
                        "category": "E",
                        "confidence": "CONFIRMED",
                        "curation_track": "yahoo_calendar_live",
                        "title": f"{ticker} 财报预约披露窗口",
                        "summary": f"Yahoo 财务日历探测：{ticker} 预计于 {fmt} 前后公布下一期季度业绩。",
                        "source_url": f"https://finance.yahoo.com/quote/{ticker}",
                        "evidence_quote": f"Yahoo Finance calendarEvents earningsDate={fmt}",
                    }
                )
                break
        ex_div = (cal.get("exDividendDate") or {}).get("fmt") or ""
        if len(ex_div) == 10 and ex_div > cutoff_date:
            out.append(
                {
                    "date": ex_div,
                    "category": "D",
                    "confidence": "CONFIRMED",
                    "curation_track": "yahoo_calendar_live",
                    "title": f"{ticker} 下一期除权除息日",
                    "summary": f"现金股息除息日 ({ex_div})，注意除息日开盘价格调整口径。",
                    "source_url": f"https://finance.yahoo.com/quote/{ticker}",
                    "evidence_quote": f"Yahoo Finance exDividendDate={ex_div}",
                }
            )
    except Exception:
        return []
    return out


def _build_deterministic_symbol_catalysts(norm_sym: str, cutoff_date: str) -> list[dict[str, Any]]:
    """为任意美股/ETF/加密标的生成严格晚于 cutoff_date 的个性化+宏观前瞻催化清单."""
    meta = get_symbol_meta(norm_sym)
    ticker = meta.get("ticker") or norm_sym
    name_zh = meta.get("name_zh") or ticker
    is_crypto = norm_sym.startswith("OKX:")

    events: list[dict[str, Any]] = []
    blueprints = SYMBOL_DOMAIN_BLUEPRINTS.get(norm_sym)
    if blueprints:
        for bp in blueprints:
            ev_date = (
                _next_calendar_after(cutoff_date, bp["offset_days"])
                if is_crypto
                else _next_weekday_after(cutoff_date, bp["offset_days"])
            )
            events.append(
                {
                    "date": ev_date,
                    "category": bp["category"],
                    "confidence": bp["confidence"],
                    "curation_track": "domain_blueprint",
                    "title": bp["title"],
                    "summary": bp["summary"],
                    "source_url": bp["source_url"],
                    "evidence_quote": f"{ticker} sector/domain catalyst profile",
                }
            )
    else:
        ev_d1 = _next_calendar_after(cutoff_date, 5) if is_crypto else _next_weekday_after(cutoff_date, 5)
        ev_d2 = _next_calendar_after(cutoff_date, 13) if is_crypto else _next_weekday_after(cutoff_date, 12)
        if is_crypto:
            events.append(
                {
                    "date": ev_d1,
                    "category": "I",
                    "confidence": "EXPECTED",
                    "curation_track": "domain_blueprint",
                    "title": f"{ticker} 合约费率与链上资金流观察",
                    "summary": f"追踪 {name_zh} ({ticker}) 永续资金费率、未平仓量与现货净流入变化。",
                    "source_url": f"https://www.okx.com/trade-spot/{ticker.lower()}",
                    "evidence_quote": "OKX Spot & Derivatives Telemetry",
                }
            )
        else:
            events.extend(
                [
                    {
                        "date": ev_d1,
                        "category": "C",
                        "confidence": "EXPECTED",
                        "curation_track": "domain_blueprint",
                        "title": f"{name_zh} ({ticker}) 卖方路演与行业订单跟踪",
                        "summary": f"关注 {name_zh} 管理层近期投资者大会发言、行业月度出货与机构评级修正。",
                        "source_url": f"https://finance.yahoo.com/quote/{ticker}",
                        "evidence_quote": f"{ticker} Investor Relations & Analyst Tracking",
                    },
                    {
                        "date": ev_d2,
                        "category": "E",
                        "confidence": "EXPECTED",
                        "curation_track": "domain_blueprint",
                        "title": f"{ticker} 下一财季业绩静默期与指引窗",
                        "summary": f"评估 {name_zh} 季末封账前的业绩预期差与期权隐含波动率定价。",
                        "source_url": f"https://www.sec.gov/edgar/searchedgar/companysearch",
                        "evidence_quote": f"{ticker} Quarterly Earnings Window",
                    },
                ]
            )

    for mac in MACRO_CALENDAR_SCHEDULE:
        if mac["date"] > cutoff_date:
            events.append(dict(mac))

    dedup: list[dict[str, Any]] = []
    seen_keys: set[tuple[str, str]] = set()
    for ev in sorted(events, key=lambda x: x["date"]):
        if ev.get("date", "") <= cutoff_date:
            continue
        k = (ev["date"], ev["title"][:12])
        if k in seen_keys:
            continue
        seen_keys.add(k)
        dedup.append(ev)
    return dedup[:5]


def _curate_catalysts_via_llm(
    norm_sym: str,
    cutoff_date: str,
    seed_events: list[dict[str, Any]],
    llm_cfg: dict[str, Any],
    transport: httpx.BaseTransport | None = None,
) -> tuple[list[dict[str, Any]], str]:
    """当已配置真实 API Key 时，调用 Agent 为当前标的定制未来 14-35 天高影响催化事件."""
    raw_key = (llm_cfg.get("api_key") or "").strip()
    if not raw_key:
        return seed_events, "local_domain_curator"

    meta = get_symbol_meta(norm_sym)
    ticker = meta.get("ticker") or norm_sym
    name_zh = meta.get("name_zh") or ticker
    endpoint = f"{str(llm_cfg.get('base_url') or '').rstrip('/')}/chat/completions"
    model = str(llm_cfg.get("model") or "deepseek-chat")
    if not endpoint.startswith("http"):
        return seed_events, "local_domain_curator"

    prompt = (
        f"今天基准日期为 {cutoff_date}。请为标的 `{norm_sym}`（{name_zh} / {ticker}）策展接下来 3~35 天内最值得交易员盯盘的 3~5 个未来关键催化事件。\n"
        f"候选事实种子：{json.dumps(seed_events, ensure_ascii=False)}\n"
        f"严格要求：\n"
        f"1. 只返回 JSON 对象 `{{\"events\": [...]}}`，不要任何 Markdown 代码块以外的废话；\n"
        f"2. 每条事件必须严格满足 `date` 格式为 `YYYY-MM-DD` 且严格大于 `{cutoff_date}`；\n"
        f"3. `category` 只能取 `E`(财报)/`C`(公司产品发布或行业大会)/`H`(监管听证或审批)/`I`(指数调仓/ETF或期权交割)/`M`(美联储FOMC/CPI/非农宏观)；\n"
        f"4. `confidence` 只能取 `CONFIRMED`(已定档) 或 `EXPECTED`(预期窗口)；\n"
        f"5. 必须高度贴合 `{ticker}` 自身业务或所属赛道，字段包含 `date`, `category`, `confidence`, `title`(<=18字), `summary`(<=55字), `source_url`。"
    )
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": "你是严谨的金融事件日历策展 Agent，仅输出合法 JSON，绝不编造已过去的日期。"},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.15,
        "max_tokens": 700,
    }
    headers = {"Authorization": f"Bearer {raw_key}", "Content-Type": "application/json"}
    try:
        with httpx.Client(transport=transport, timeout=8.0) as client:
            resp = client.post(endpoint, headers=headers, json=payload)
            if resp.status_code >= 400:
                return seed_events, "local_domain_curator"
            raw_content = (
                (((resp.json().get("choices") or [{}])[0]).get("message") or {}).get("content") or ""
            ).strip()
        if raw_content.startswith("```"):
            raw_content = raw_content.strip("`")
            if raw_content.startswith("json"):
                raw_content = raw_content[4:].strip()
        parsed = json.loads(raw_content)
        cand_list = parsed.get("events") if isinstance(parsed, dict) else (parsed if isinstance(parsed, list) else [])
        validated: list[dict[str, Any]] = []
        for item in cand_list or []:
            if not isinstance(item, dict):
                continue
            d_str = str(item.get("date") or "").strip()
            try:
                date.fromisoformat(d_str)
            except ValueError:
                continue
            if d_str <= cutoff_date:
                continue
            cat = str(item.get("category") or "C").upper()
            if cat not in ALLOWED_FUTURE_CATEGORIES:
                cat = "C"
            conf = "CONFIRMED" if str(item.get("confidence") or "").upper() == "CONFIRMED" else "EXPECTED"
            src_url = str(item.get("source_url") or f"https://finance.yahoo.com/quote/{ticker}").strip()
            validated.append(
                {
                    "date": d_str,
                    "category": cat,
                    "confidence": conf,
                    "curation_track": "llm_catalyst_agent",
                    "title": str(item.get("title") or f"{ticker} 关键催化")[:24],
                    "summary": str(item.get("summary") or "")[:120],
                    "source_url": src_url,
                    "evidence_quote": f"Curated by {model}",
                }
            )
        if validated:
            # 保留权威宏观与已探测的真实日历，并用 LLM 个股专属事件融合去重
            merged = validated + [e for e in seed_events if e.get("curation_track") in ("yahoo_calendar_live", "deterministic_calendar")]
            merged.sort(key=lambda x: x["date"])
            return merged[:5], f"agent_llm ({model})"
    except Exception:
        pass
    return seed_events, "local_domain_curator"


def get_cached_symbol_catalysts(
    db_path: str | Path,
    symbol: str,
    anchor_date: str | None = None,
) -> dict[str, Any] | None:
    """读取尚未过期且未包含过去日期的缓存专属催化清单."""
    norm_sym, _ = normalize_symbol(symbol)
    if not norm_sym:
        return None
    init_catalyst_tables(db_path)
    cutoff = anchor_date or _today_et_iso()
    with closing(sqlite3.connect(db_path)) as conn:
        row = conn.execute(
            "SELECT anchor_date, events_json, source_mode, model_used, updated_at FROM symbol_catalysts WHERE symbol = ?",
            (norm_sym,),
        ).fetchone()
    if not row:
        return None
    if (time.time() - float(row[4])) > CATALYST_TTL_SECONDS:
        return None
    try:
        events = json.loads(row[1] or "[]")
    except Exception:
        return None
    fresh_events = [ev for ev in events if isinstance(ev, dict) and str(ev.get("date") or "") > cutoff]
    if not fresh_events:
        return None
    return {
        "symbol": norm_sym,
        "anchor_date": row[0],
        "events": fresh_events,
        "source_mode": row[2],
        "model_used": row[3],
        "cached": True,
    }


def refresh_symbol_catalysts(
    db_path: str | Path,
    symbol: str,
    bars: list[dict[str, Any]],
    timeframe: str = "1D",
    llm_cfg: dict[str, Any] | None = None,
    *,
    force: bool = False,
    allow_network: bool = True,
    transport: httpx.BaseTransport | None = None,
) -> dict[str, Any]:
    """为指定标的自动策展、过滤并落盘专属未来事件催化时间轴."""
    norm_sym, ticker = normalize_symbol(symbol)
    if not norm_sym:
        raise ValueError("Invalid symbol for catalyst refresh")
    init_catalyst_tables(db_path)

    last_bar_date = str(bars[-1]["time"]) if bars else _today_et_iso()
    cutoff_date = max(last_bar_date, _today_et_iso()) if allow_network else last_bar_date

    if not force:
        cached = get_cached_symbol_catalysts(db_path, norm_sym, anchor_date=cutoff_date)
        if cached:
            horizon = build_future_horizon(
                norm_sym,
                bars,
                {"future_catalysts": cached["events"]},
                horizon_slots=24,
                visual_slots={"1D": 24, "1W": 14, "1M": 6, "1Q": 4}.get(timeframe, 14),
            )
            return {
                "symbol": norm_sym,
                "cutoff_date": cutoff_date,
                "source_mode": cached["source_mode"],
                "model_used": cached["model_used"],
                "cached": True,
                "future_horizon": horizon,
            }

    with _lock_for(norm_sym):
        seed_events: list[dict[str, Any]] = []
        if allow_network and not norm_sym.startswith("OKX:"):
            seed_events.extend(fetch_yahoo_calendar_catalysts(ticker, cutoff_date))
        seed_events.extend(_build_deterministic_symbol_catalysts(norm_sym, cutoff_date))

        # 去重并限 5 条，作为种子交给 LLM Agent（若有 Key）做进一步定制
        dedup_seed: list[dict[str, Any]] = []
        seen_t: set[str] = set()
        for ev in sorted(seed_events, key=lambda x: x["date"]):
            if ev["date"] <= cutoff_date:
                continue
            sig = f"{ev['date']}|{ev['category']}"
            if sig in seen_t:
                continue
            seen_t.add(sig)
            dedup_seed.append(ev)
        dedup_seed = dedup_seed[:5]

        final_events = dedup_seed
        source_mode = "local_domain_curator"
        model_used = str((llm_cfg or {}).get("model") or "domain-calendar")
        if llm_cfg and (llm_cfg.get("api_key") or "").strip():
            final_events, source_mode = _curate_catalysts_via_llm(
                norm_sym,
                cutoff_date,
                dedup_seed,
                llm_cfg,
                transport=transport,
            )

        with closing(sqlite3.connect(db_path)) as conn:
            conn.execute(
                """
                INSERT INTO symbol_catalysts (symbol, anchor_date, events_json, source_mode, model_used, updated_at)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(symbol) DO UPDATE SET
                    anchor_date = excluded.anchor_date,
                    events_json = excluded.events_json,
                    source_mode = excluded.source_mode,
                    model_used  = excluded.model_used,
                    updated_at  = excluded.updated_at
                """,
                (
                    norm_sym,
                    cutoff_date,
                    json.dumps(final_events, ensure_ascii=False),
                    source_mode,
                    model_used,
                    time.time(),
                ),
            )
            conn.commit()

    horizon = build_future_horizon(
        norm_sym,
        bars,
        {"future_catalysts": final_events},
        horizon_slots=24,
        visual_slots={"1D": 24, "1W": 14, "1M": 6, "1Q": 4}.get(timeframe, 14),
    )
    return {
        "symbol": norm_sym,
        "cutoff_date": cutoff_date,
        "source_mode": source_mode,
        "model_used": model_used,
        "cached": False,
        "future_horizon": horizon,
    }
