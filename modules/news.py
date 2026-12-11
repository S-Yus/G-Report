"""⑤ 注目ニュース & 経済ニュース（RSS）。"""
from __future__ import annotations

import calendar  # 標準ライブラリ（modules.calendar とは別物）
import time
import re
from itertools import zip_longest
from typing import Any

import feedparser

from .utils import http_session, log


def _fetch_feed(session, feed: dict[str, str], timeout: int, max_age_hours: float) -> list[dict[str, str]]:
    # feedparser 自体はタイムアウト指定できないため requests で取得してから解析
    r = session.get(feed["url"], timeout=timeout)
    r.raise_for_status()
    parsed = feedparser.parse(r.content)
    cutoff = time.time() - max_age_hours * 3600
    items = []
    for e in parsed.entries:
        title = (e.get("title") or "").strip()
        link = (e.get("link") or "").strip()
        if not title or not link:
            continue
        ts = e.get("published_parsed") or e.get("updated_parsed")
        if ts and calendar.timegm(ts) < cutoff:
            continue  # 古い記事は除外
        # Google News は「見出し - 媒体名」形式なので媒体名を分離
        source = feed["name"]
        if "news.google.com" in feed["url"] and " - " in title:
            title, source = title.rsplit(" - ", 1)
        items.append({"title": title, "link": link, "source": source})
    return items


def _dedupe_key(title: str) -> str:
    """【速報】や記号を除いた先頭10文字で、同じ話題の見出しを同一視する。"""
    t = re.sub(r"【[^】]*】|［[^］]*］|\[[^\]]*\]", "", title)
    t = re.sub(r"[^\w]", "", t)
    return t[:10]


def _collect(session, category: dict[str, Any], max_items: int, timeout: int, max_age: float,
             seen: set[str]) -> dict[str, Any]:
    per_feed: list[list[dict[str, str]]] = []
    failed: list[str] = []
    for feed in category.get("feeds", []):
        try:
            per_feed.append(_fetch_feed(session, feed, timeout, max_age))
        except Exception as e:  # フィード単位で失敗を隔離
            log.warning("RSS取得失敗 %s: %s", feed.get("name"), e)
            failed.append(feed.get("name", feed.get("url", "")))

    # 各フィードから交互に取り出し、媒体の偏りを防ぐ
    picked: list[dict[str, str]] = []
    for row in zip_longest(*per_feed):
        for item in row:
            if item is None:
                continue
            key = _dedupe_key(item["title"])
            if key in seen:
                continue
            seen.add(key)
            picked.append(item)
            if len(picked) >= max_items:
                break
        if len(picked) >= max_items:
            break

    if not picked:
        raise RuntimeError(f"新しい記事なし（失敗: {', '.join(failed) or 'なし'}）")
    return {"label": category.get("label", ""), "items": picked, "failed": failed}


def get_news(cfg: dict) -> dict[str, Any]:
    session = http_session()
    max_items = int(cfg.get("max_items", 5))
    timeout = int(cfg.get("timeout", 10))
    max_age = float(cfg.get("max_age_hours", 36))
    result: dict[str, Any] = {}
    seen: set[str] = set()  # カテゴリ間でも重複させない
    for key, category in cfg["categories"].items():
        try:
            result[key] = {"ok": True, **_collect(session, category, max_items, timeout, max_age, seen)}
        except Exception as e:  # カテゴリ単位でも失敗を隔離
            result[key] = {"ok": False, "label": category.get("label", key), "items": [], "error": str(e)}
    if not any(c["ok"] for c in result.values()):
        raise RuntimeError("ニュースを1件も取得できませんでした")
    return result
