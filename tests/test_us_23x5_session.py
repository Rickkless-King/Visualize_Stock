"""美股 Nasdaq / NYSE Arca 23/5 交易制度（2026-12-06 生效）时段切分与交易日归属专项测试."""

from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from providers.us_equity import classify_us_session, resolve_us_trade_date

NY_TZ = ZoneInfo("America/New_York")
BJ_TZ = ZoneInfo("Asia/Shanghai")


def test_23x5_launch_night_beijing_monday_10am_maps_to_monday_trade_date() -> None:
    """2026-12-07 北京时间周一上午 10:00（即美东 2026-12-06 周日晚 21:00）首航夜盘：
    必须识别为 night 夜盘，且法定交易日归属周一 '2026-12-07'（绝不生成周日 K 线）。
    """
    launch_bj = datetime(2026, 12, 7, 10, 0, tzinfo=BJ_TZ)
    ts = launch_bj.timestamp()

    dt_et = datetime.fromtimestamp(ts, tz=NY_TZ)
    assert dt_et.strftime("%Y-%m-%d %H:%M") == "2026-12-06 21:00"
    assert classify_us_session(ts) == "night"
    assert resolve_us_trade_date(ts) == "2026-12-07"


def test_23x5_five_daily_windows_and_clearing_pause() -> None:
    """验证周一晚 20:00–21:00 ET 清算停盘窗，以及 21:00 ET 后夜盘自动跨入周二交易日."""
    # 周一 15:59 ET -> 常规盘，归属周一 2026-12-07
    ts_reg = datetime(2026, 12, 7, 15, 59, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(ts_reg) == "regular"
    assert resolve_us_trade_date(ts_reg) == "2026-12-07"

    # 周一 18:30 ET -> 盘后，归属周一 2026-12-07
    ts_after = datetime(2026, 12, 7, 18, 30, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(ts_after) == "after_hours"
    assert resolve_us_trade_date(ts_after) == "2026-12-07"

    # 周一 20:30 ET -> 每日 1 小时强制清算/除权维护停盘窗
    ts_pause = datetime(2026, 12, 7, 20, 30, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(ts_pause) == "clearing_pause"
    assert resolve_us_trade_date(ts_pause) == "2026-12-08"

    # 周一 21:30 ET -> 新一轮夜盘开启，法定交易日已切换为周二 2026-12-08！
    ts_mon_night = datetime(2026, 12, 7, 21, 30, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(ts_mon_night) == "night"
    assert resolve_us_trade_date(ts_mon_night) == "2026-12-08"

    # 周二凌晨 02:15 ET -> 夜盘下半场，仍归属周二 2026-12-08
    ts_tue_early = datetime(2026, 12, 8, 2, 15, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(ts_tue_early) == "night"
    assert resolve_us_trade_date(ts_tue_early) == "2026-12-08"


def test_23x5_monday_holiday_suspends_sunday_night_and_resumes_monday_night() -> None:
    """遇到周一法定假日（如 2027-01-18 马丁路德金日）：
    周日晚 21:30 ET 夜盘不开市，直到周一晚 21:30 ET 才开市并归属周二 '2027-01-19'。
    """
    sun_before_mlk = datetime(2027, 1, 17, 21, 30, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(sun_before_mlk) == "clearing_pause"
    assert resolve_us_trade_date(sun_before_mlk) == "2027-01-19"

    mon_night_mlk = datetime(2027, 1, 18, 21, 30, tzinfo=NY_TZ).timestamp()
    assert classify_us_session(mon_night_mlk) == "night"
    assert resolve_us_trade_date(mon_night_mlk) == "2027-01-19"


def test_dst_summer_vs_winter_auto_switch() -> None:
    """验证夏令时（UTC-4，美东 21:00 = 北京次日 09:00）与冬令时自动切换零偏差."""
    # 2027-06-06 周日晚 21:00 EDT (UTC-4) == 2027-06-07 UTC 01:00 == 北京周一早上 09:00
    ts_summer_utc = datetime(2027, 6, 7, 1, 0, tzinfo=timezone.utc).timestamp()
    assert classify_us_session(ts_summer_utc) == "night"
    assert resolve_us_trade_date(ts_summer_utc) == "2027-06-07"
