"""Stage 01 · 第 1 站：美股日线行情取数器与 23/5 交易时段归属器.

全链路位置说明：
    [外部数据源 / 本地 CSV] ──▶ fetch_daily_bars() ──▶ 交给第 2 站 bars_store.py 存入 SQLite

美股 23/5 交易制度对齐说明（自美东 2026-12-06 周日晚 21:00 / 北京 12-07 周一 10:00 正式生效）：
    • 全周运行：美东周日 21:00 ET 至周五 20:00 ET（自动按 America/New_York 切换冬/夏令时）。
    • 每日五段切分：
        1) night          : 21:00–24:00 ET 及 00:00–04:00 ET（夜盘 Night Session）
        2) pre_market     : 04:00–09:30 ET（盘前）
        3) regular        : 09:30–16:00 ET（常规盘，含官方开/收盘集合竞价，日线默认权威口径）
        4) after_hours    : 16:00–20:00 ET（盘后）
        5) clearing_pause : 周一至周四 20:00–21:00 ET（1 小时强制清算、除权与交易日切换停盘窗）与周末闭市
    • 交易日归属铁律（SEC / DTCC 规则）：
        21:00–23:59:59 ET 成交归属【下一交易日】（例如周日晚 21:30 ET 归属周一交易日，绝不生成周日 K 线）；
        00:00–19:59:59 ET 成交归属【当日交易日】。
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import time
from typing import Any
import urllib.request
from zoneinfo import ZoneInfo

from engine.resampler import load_daily_csv
from storage.bars_store import US_MARKET_HOLIDAYS

BarDict = dict[str, Any]
DEFAULT_SAMPLE_DIR = Path(__file__).resolve().parents[2] / "data" / "sample"
NY_TZ = ZoneInfo("America/New_York")


def normalize_symbol(symbol: str) -> tuple[str, str]:
    """统一标的标识：把 'nvda' / 'NVDA' / 'US:NVDA' 规范化为 ('US:NVDA', 'NVDA')."""
    clean = symbol.strip().upper()
    if ":" in clean:
        market, ticker = clean.split(":", 1)
        return f"{market}:{ticker}", ticker
    return f"US:{clean}", clean


def classify_us_session(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """按 Nasdaq / NYSE Arca 23/5 美东挂钟与节假日日历，切分秒级时间戳所属子时段."""
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    minutes = dt_et.hour * 60 + dt_et.minute

    # 每日 20:00–21:00 ET 为全市场强制清算、除权与系统维护停盘窗
    if 20 * 60 <= minutes < 21 * 60:
        return "clearing_pause"

    # 21:00 ET 开启的夜盘在制度上隶属下一日历日；若该目标日为周末或全天法定假日，则对应时段闭市
    nominal_date = dt_et.date() + timedelta(days=1) if dt_et.hour >= 21 else dt_et.date()
    if nominal_date.weekday() >= 5 or nominal_date.strftime("%Y-%m-%d") in known_holidays:
        return "clearing_pause"

    if minutes >= 21 * 60 or minutes < 4 * 60:
        return "night"
    if minutes < 9 * 60 + 30:
        return "pre_market"
    if minutes < 16 * 60:
        return "regular"
    return "after_hours"


def resolve_us_trade_date(
    ts: int | float,
    holidays: set[str] | None = None,
) -> str:
    """将 UTC 秒级时间戳转换为美股法定交易日 (Trade Date, 'YYYY-MM-DD').

    严格遵循 Nasdaq / NYSE Arca 23/5 与 DTCC 清算归属规则：
    - 美东 21:00–23:59:59 的夜盘成交（如周日晚 21:30 或周一晚 21:30）归属下一日历交易日；
    - 美东 20:00–21:00 清算窗内或周末/法定假日的盘外事件时间戳，自动顺延至最近开市交易日。
    """
    known_holidays = US_MARKET_HOLIDAYS if holidays is None else holidays
    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    candidate = dt_et.date()

    # 20:00 ET 当日日间盘已彻底封账，20:00–24:00（含 21:00 开启的新一轮夜盘）归入下一日历日
    if dt_et.hour >= 20:
        candidate += timedelta(days=1)

    # 若落入周六、周日或美股全天法定休市日，顺延至下一个有效开市交易日
    while candidate.weekday() >= 5 or candidate.strftime("%Y-%m-%d") in known_holidays:
        candidate += timedelta(days=1)

    return candidate.strftime("%Y-%m-%d")


def parse_yahoo_chart_payload(payload: dict[str, Any]) -> list[BarDict]:
    """将 Yahoo Finance 图表接口返回的原始 JSON 字典，解析为项目标准日线字典列表."""
    result = payload["chart"]["result"][0]
    timestamps = result.get("timestamp") or []
    quote = result["indicators"]["quote"][0]

    bars: list[BarDict] = []
    for ts, o, h, l, c, v in zip(
        timestamps,
        quote["open"],
        quote["high"],
        quote["low"],
        quote["close"],
        quote["volume"],
    ):
        if None in (o, h, l, c, v):
            continue
        trade_date = resolve_us_trade_date(ts)
        bars.append(
            {
                "time": trade_date,
                "open": round(float(o), 2),
                "high": round(float(h), 2),
                "low": round(float(l), 2),
                "close": round(float(c), 2),
                "volume": int(v),
            }
        )
    return bars


def fetch_daily_bars(
    symbol: str,
    sample_dir: Path | None = None,
    prefer_offline: bool = True,
) -> list[BarDict]:
    """获取指定美股的日线序列（日常练习默认优先读本地真实样例，防断网或接口限流）."""
    _, ticker = normalize_symbol(symbol)
    base_dir = sample_dir or DEFAULT_SAMPLE_DIR
    csv_file = base_dir / f"{ticker.lower()}_daily.csv"

    if prefer_offline and csv_file.exists():
        return load_daily_csv(csv_file)

    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?interval=1d&range=1y"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    return parse_yahoo_chart_payload(payload)


# =====================================================================
# Stage 02 新增：美股关键公司行动 (E / S / D) 与带时间戳新闻台账
# =====================================================================
SAMPLE_CORPORATE_EVENTS: dict[str, dict[str, list[dict[str, Any]]]] = {
    "US:NVDA": {
        "earnings": [
            {
                "date": "2026-02-25",
                "after_close": True,
                "published_et": "2026-02-25 16:20 ET",
                "title": "FY26Q4 财报披露 (盘后)",
                "summary": "数据中心业务维持高增，盘后发布自动顺延锚定至次日 02-26。复权口径：前复权。",
            },
            {
                "date": "2026-08-26",
                "after_close": True,
                "published_et": "2026-08-26 16:20 ET",
                "title": "FY27Q2 财报超预期 (盘后)",
                "summary": "新一代机柜出货带动营收与指引双超预期，盘后发布顺延锚定至 08-27。复权口径：前复权。",
            },
            {
                "date": "2026-11-19",
                "after_close": True,
                "published_et": "2026-11-19 16:20 ET",
                "title": "FY27Q3 财报及毛利率指引 (盘后)",
                "summary": "单季营收达标但短期毛利率指引趋于审慎，盘后发布顺延锚定至 11-20。复权口径：前复权。",
            },
            {
                "date": "2026-12-20",
                "after_close": True,
                "published_et": "2026-12-20 16:20 ET",
                "title": "未来财报预告占位 (尚未发生)",
                "summary": "用于验证晚于最新 K 线的未来事件自动返回 None，绝不倒贴制造未来函数。",
            },
        ],
        "splits": [
            {
                "date": "2026-06-08",
                "after_close": False,
                "published_et": "2026-06-08 08:00 ET",
                "title": "拆股前复权连续性基准核验",
                "summary": "延续 10拆1 前复权价格轴核验，确认历史 K 线无除权断层伪缺口。",
            }
        ],
        "dividends": [
            {
                "date": "2026-01-16",
                "after_close": True,
                "published_et": "2026-01-16 17:10 ET",
                "title": "季度派息登记公告 $0.01/股 (跨休市顺延)",
                "summary": "周五盘后发布，跨越周末与 01-19 马丁路德金日休市，自动顺延锚定至周二 01-20。",
            },
            {
                "date": "2026-06-11",
                "after_close": False,
                "published_et": "2026-06-11 08:30 ET",
                "title": "季度现金除权除息 $0.01/股",
                "summary": "常规季度现金派息日，前复权序列已平滑处理。",
            },
        ],
        "news": [
            {
                "bar_time": "2026-08-27",
                "move_start_et": "2026-08-27 09:30 ET",
                "announcement_et": "2026-08-26 16:20 ET",
                "announcement_title": "NVIDIA Form 8-K：FY27Q2 财报正式新闻稿",
                "source": "SEC EDGAR 8-K",
            },
            {
                "bar_time": "2026-11-05",
                "move_start_et": "2026-11-05 09:30 ET",
                "announcement_et": "2026-11-05 14:45 ET",
                "announcement_title": "某机构午后简报称机柜散热组件排产节奏微调",
                "source": "盘中卖方快讯",
            },
        ],
        "future_catalysts": [
            {
                "date": "2026-12-02",
                "category": "C",
                "confidence": "CONFIRMED",
                "curation_track": "subagent_curator",
                "title": "召开 GTC AI 架构主题演讲",
                "summary": "CEO 主题演讲披露机柜互联与推理架构路线图（◆ 已官宣定档）。",
                "source_url": "https://investor.nvidia.com/events",
                "evidence_quote": "NVIDIA IR Events Calendar: Keynote Dec 2, 2026",
            },
            {
                "date": "2026-12-10",
                "category": "E",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "年度报告 / 业绩交流窗口",
                "summary": "固定财报与年报交流日程，留意云厂商资本开支指引。",
                "source_url": "https://www.sec.gov/edgar",
                "evidence_quote": "Scheduled Financial Calendar Window",
            },
            {
                "date": "2026-12-18",
                "category": "I",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "标普500/纳指100 季度权重再平衡生效",
                "summary": "周五盘尾 MOC 集合竞价百亿级被动指数基金强制权重调仓。",
                "source_url": "https://www.spglobal.com/spdji",
                "evidence_quote": "S&P DJI Quarterly Rebalance Effective After Market Close",
            },
            {
                "date": "2026-12-23",
                "category": "H",
                "confidence": "EXPECTED",
                "curation_track": "subagent_curator",
                "title": "参议院 AI 算力合规听证会 (预期窗口)",
                "summary": "行业代表拟出席国会听证，最终议程时刻待锁定（◇ 预期窗口）。",
                "source_url": "https://www.senate.gov/committees",
                "evidence_quote": "Tentative December Oversight Hearing Window",
            },
        ],
    },
    "US:AAPL": {
        "earnings": [
            {
                "date": "2026-04-29",
                "after_close": True,
                "published_et": "2026-04-29 16:30 ET",
                "title": "AAPL FY26Q2 财报披露 (盘后)",
                "summary": "服务业务收入稳健增长，盘后发布顺延锚定至 04-30。复权口径：前复权。",
            },
            {
                "date": "2026-07-30",
                "after_close": True,
                "published_et": "2026-07-30 16:30 ET",
                "title": "AAPL FY26Q3 财报及指引 (盘后)",
                "summary": "硬件换机节奏引发市场分歧，盘后发布顺延锚定至 07-31。复权口径：前复权。",
            },
        ],
        "splits": [
            {
                "date": "2026-06-08",
                "after_close": False,
                "published_et": "2026-06-08 08:00 ET",
                "title": "前复权价格轴连续性核验",
                "summary": "历史拆股前复权口径一致，无除权断层伪跳空。",
            }
        ],
        "dividends": [
            {
                "date": "2026-05-11",
                "after_close": False,
                "published_et": "2026-05-11 08:00 ET",
                "title": "季度现金除息 $0.26/股",
                "summary": "常规季度现金分红除息日。",
            }
        ],
        "news": [
            {
                "bar_time": "2026-11-03",
                "move_start_et": "2026-11-03 09:30 ET",
                "announcement_et": "2026-11-03 15:10 ET",
                "announcement_title": "尾盘渠道传闻称部分区域机型交付等待期缩短",
                "source": "渠道跟踪简讯",
            }
        ],
        "future_catalysts": [
            {
                "date": "2026-12-04",
                "category": "C",
                "confidence": "CONFIRMED",
                "curation_track": "subagent_curator",
                "title": "Apple AI 冬季系统特性推送",
                "summary": "端侧智能多语种特性正式推送节点（◆ 已官宣定档）。",
                "source_url": "https://www.apple.com/newsroom",
                "evidence_quote": "Official December Software Release Window",
            },
            {
                "date": "2026-12-16",
                "category": "M",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "美联储 FOMC 利率决议与点阵图",
                "summary": "美东 14:00 公布利率决议及经济预测摘要，影响科技股折现率。",
                "source_url": "https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm",
                "evidence_quote": "FOMC Scheduled Meeting Dec 15-16",
            },
            {
                "date": "2026-12-18",
                "category": "I",
                "confidence": "CONFIRMED",
                "curation_track": "deterministic_calendar",
                "title": "标普500 季度权重再平衡调仓",
                "summary": "周五收盘集合竞价被动指数基金调仓生效日。",
                "source_url": "https://www.spglobal.com/spdji",
                "evidence_quote": "Quarterly Index Rebalance Effective Date",
            },
        ],
    },
}

SESSION_LABELS_ZH = {
    "night": "🟢 23/5 夜盘交易中 (21:00–04:00 ET)",
    "pre_market": "🟢 盘前交易中 (04:00–09:30 ET)",
    "regular": "🟢 常规核心盘交易中 (09:30–16:00 ET)",
    "after_hours": "🟢 盘后交易中 (16:00–20:00 ET)",
    "clearing_pause": "⏸️ 清算停盘 / 休市窗 (非交易时段)",
}


def get_live_session_status(ts: float | None = None) -> dict[str, Any]:
    """实时返回美东当前所处的 Nasdaq / NYSE Arca 23/5 子时段状态（供画布竖向呼吸阴影带着色）."""
    now_ts = time.time() if ts is None else ts
    session_code = classify_us_session(now_ts)
    dt_et = datetime.fromtimestamp(now_ts, tz=NY_TZ)
    return {
        "session": session_code,
        "is_trading": session_code != "clearing_pause",
        "label_zh": SESSION_LABELS_ZH.get(session_code, session_code),
        "et_clock": dt_et.strftime("%Y-%m-%d %H:%M ET"),
    }


def get_corporate_events(symbol: str) -> dict[str, list[dict[str, Any]]]:
    """获取指定美股标的的财报(E)、拆股(S)、分红(D)、新闻时间戳及未来前瞻催化台账."""
    norm_sym, _ = normalize_symbol(symbol)
    raw = SAMPLE_CORPORATE_EVENTS.get(norm_sym)
    if not raw:
        return {"earnings": [], "splits": [], "dividends": [], "news": [], "future_catalysts": []}
    return {
        "earnings": [dict(item) for item in raw.get("earnings", [])],
        "splits": [dict(item) for item in raw.get("splits", [])],
        "dividends": [dict(item) for item in raw.get("dividends", [])],
        "news": [dict(item) for item in raw.get("news", [])],
        "future_catalysts": [dict(item) for item in raw.get("future_catalysts", [])],
    }
