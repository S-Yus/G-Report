"""④ 大学課題（ScombZ / Teams 等）タスク一覧。

プロバイダ方式で実装しています。新しい取得元を追加するときは
`TaskProvider` を継承して `fetch()` を実装し、`PROVIDERS` に登録するだけです。

    class MyProvider(TaskProvider):
        name = "my"
        def fetch(self, now): return [Task(...), ...]
    PROVIDERS["my"] = MyProvider

config.yaml の tasks.providers に "my" を追加すれば有効化されます。
"""
from __future__ import annotations

import json
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from .utils import JST, WEEKDAYS_JA, env, log

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Task:
    title: str
    course: str
    due: datetime            # JST aware
    source: str = ""
    url: str | None = None


class TaskProvider(ABC):
    name: str = "base"

    def __init__(self, cfg: dict[str, Any]):
        self.cfg = cfg

    @abstractmethod
    def fetch(self, now: datetime) -> list[Task]:
        ...


def _parse_due(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt.replace(tzinfo=JST) if dt.tzinfo is None else dt.astimezone(JST)


class JsonFileTaskProvider(TaskProvider):
    """data/tasks.json を読む。GitHub の Web UI から編集すれば翌朝反映されます。"""
    name = "json"

    def fetch(self, now: datetime) -> list[Task]:
        path = ROOT / self.cfg.get("json_path", "data/tasks.json")
        if not path.exists():
            return []
        raw = json.loads(path.read_text(encoding="utf-8"))
        return [
            Task(
                title=t["title"],
                course=t.get("course", ""),
                due=_parse_due(t["due"]),
                source=t.get("source", "手動登録"),
                url=t.get("url"),
            )
            for t in raw.get("tasks", [])
        ]


class SampleTaskProvider(TaskProvider):
    """実行日時に対する相対締切のデモデータ（デザイン確認用）。"""
    name = "sample"

    def fetch(self, now: datetime) -> list[Task]:
        base = now.replace(minute=0, second=0, microsecond=0)
        tomorrow = (now + timedelta(days=1)).replace(hour=23, minute=59, second=0, microsecond=0)
        return [
            Task("第10回 演習レポート", "アルゴリズムとデータ構造", base.replace(hour=23, minute=59), "ScombZ"),
            Task("小テスト（確率分布）", "確率統計", tomorrow, "ScombZ"),
            Task("グループ課題 中間発表スライド", "プロジェクト演習", base + timedelta(days=4), "Teams"),
        ]


class ScombZTaskProvider(TaskProvider):
    """ScombZ（芝浦工業大学 LMS）用スタブ。

    実装方針の例:
      1. Playwright でログイン（SSO + MFA のため、初回にブラウザでログインした
         storage_state.json を Secret に Base64 で保存しておき再利用する）
      2. 課題一覧ページ（/lms/task 等）を取得し、BeautifulSoup で
         タイトル・科目・締切をパースして Task を返す
    必要な環境変数例: SCOMBZ_STORAGE_STATE_B64
    """
    name = "scombz"

    def fetch(self, now: datetime) -> list[Task]:
        if not env("SCOMBZ_STORAGE_STATE_B64"):
            raise NotImplementedError("ScombZ 連携は未実装です（SCOMBZ_STORAGE_STATE_B64 未設定）")
        raise NotImplementedError("ScombZ スクレイピング処理をここに実装してください")


class MicrosoftGraphTaskProvider(TaskProvider):
    """Microsoft Teams 課題（Graph API Education Assignments）用スタブ。

    実装方針の例:
      1. Azure AD にアプリ登録し、委任権限 EduAssignments.ReadBasic を付与
      2. 初回だけデバイスコードフローで refresh_token を取得し Secret に保存
         （MS_GRAPH_CLIENT_ID / MS_GRAPH_TENANT_ID / MS_GRAPH_REFRESH_TOKEN）
      3. 実行時に refresh_token → access_token を取得し、
         GET https://graph.microsoft.com/v1.0/education/me/assignments
         の dueDateTime / displayName / classId から Task を作る
    ※ 大学テナントの管理者同意が必要な場合があります。
    """
    name = "msgraph"

    def fetch(self, now: datetime) -> list[Task]:
        if not env("MS_GRAPH_REFRESH_TOKEN"):
            raise NotImplementedError("Teams(Graph) 連携は未実装です（MS_GRAPH_REFRESH_TOKEN 未設定）")
        raise NotImplementedError("Graph API 呼び出し処理をここに実装してください")


PROVIDERS: dict[str, type[TaskProvider]] = {
    p.name: p
    for p in (JsonFileTaskProvider, SampleTaskProvider, ScombZTaskProvider, MicrosoftGraphTaskProvider)
}


def _badge(due: datetime, now: datetime) -> dict[str, str]:
    remaining = due - now
    if due.date() == now.date() or remaining <= timedelta(hours=24):
        text = "本日締切" if due.date() == now.date() else "24時間以内"
        return {"level": "danger", "text": text}
    if due.date() == (now + timedelta(days=1)).date():
        return {"level": "warn", "text": "明日締切"}
    return {"level": "normal", "text": f"あと{(due.date() - now.date()).days}日"}


def get_tasks(cfg: dict, now: datetime) -> dict[str, Any]:
    tasks: list[Task] = []
    errors: list[str] = []
    for key in cfg.get("providers", ["json"]):
        cls = PROVIDERS.get(key)
        if cls is None:
            errors.append(f"不明なプロバイダ: {key}")
            continue
        try:
            tasks.extend(cls(cfg).fetch(now))
        except Exception as e:  # プロバイダ単位で失敗を隔離
            log.warning("課題プロバイダ %s 失敗: %s", key, e)
            errors.append(f"{key}: {e}")

    horizon = now + timedelta(days=int(cfg.get("horizon_days", 14)))
    upcoming = sorted((t for t in tasks if now <= t.due <= horizon), key=lambda t: t.due)
    upcoming = upcoming[: int(cfg.get("max_items", 8))]

    return {
        "items": [
            {
                "title": t.title,
                "course": t.course,
                "source": t.source,
                "url": t.url,
                "due_text": f"{t.due.month}/{t.due.day}（{WEEKDAYS_JA[t.due.weekday()]}）{t.due:%H:%M}",
                "badge": _badge(t.due, now),
            }
            for t in upcoming
        ],
        "errors": errors,
    }
