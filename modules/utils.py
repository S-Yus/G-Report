"""共通ユーティリティ（タイムゾーン、日付表記、HTTP、環境変数）。"""
from __future__ import annotations

import logging
import os
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import requests

JST = ZoneInfo("Asia/Tokyo")
WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]
USER_AGENT = "MorningBriefingBot/1.0 (+https://github.com/; personal use)"

log = logging.getLogger("briefing")


def now_jst() -> datetime:
    return datetime.now(JST)


def today_jst() -> date:
    return now_jst().date()


def day_bounds(d: date) -> tuple[datetime, datetime]:
    """JST の d 日 00:00 と翌日 00:00 を返す。"""
    start = datetime.combine(d, time.min, tzinfo=JST)
    return start, start + timedelta(days=1)


def format_date_ja(d: date) -> str:
    """2026年12月11日（金）"""
    return f"{d.year}年{d.month}月{d.day}日（{WEEKDAYS_JA[d.weekday()]}）"


def env(name: str, default: str | None = None) -> str | None:
    """未設定の GitHub Secret は空文字になるため、空文字を None 扱いにする。"""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def http_session() -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": USER_AGENT})
    return s


class ModuleSkipped(Exception):
    """設定不足などで意図的にスキップする場合に送出（エラーではなく案内表示）。"""
