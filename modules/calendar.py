"""③ 今日のカレンダー予定（iCloud CalDAV）。"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from .utils import JST, ModuleSkipped, day_bounds, env, log, today_jst


def _to_jst(value: date | datetime) -> date | datetime:
    """datetime は JST aware に正規化。date（終日）はそのまま。"""
    if isinstance(value, datetime):
        if value.tzinfo is None:  # floating time は JST とみなす
            return value.replace(tzinfo=JST)
        return value.astimezone(JST)
    return value


def _parse_vevent(comp) -> dict[str, Any] | None:
    if str(comp.get("STATUS", "")).upper() == "CANCELLED":
        return None
    if "DTSTART" not in comp:
        return None

    start = _to_jst(comp.decoded("DTSTART"))
    if "DTEND" in comp:
        end = _to_jst(comp.decoded("DTEND"))
    elif "DURATION" in comp:
        end = start + comp.decoded("DURATION")
    else:
        end = start if isinstance(start, datetime) else start + timedelta(days=1)

    return {
        "uid": str(comp.get("UID", "")),
        "summary": str(comp.get("SUMMARY", "（無題）")).strip() or "（無題）",
        "location": str(comp.get("LOCATION", "")).strip(),
        "start": start,
        "end": end,
        "all_day": not isinstance(start, datetime),
    }


def _classify(ev: dict[str, Any], today: date) -> dict[str, Any] | None:
    """当日に被る予定だけを残し、表示用ラベルを付与。"""
    day_start, day_end = day_bounds(today)

    if ev["all_day"]:
        s = ev["start"]
        e = ev["end"]
        if isinstance(e, datetime):
            e = e.date()
        e = max(e, s + timedelta(days=1))  # DTEND は排他的
        if not (s <= today < e):
            return None
        return {**ev, "label": "終日", "sub": "", "sort": (0, day_start)}

    s, e = ev["start"], ev["end"]
    overlaps = (s < day_end and e > day_start) or (s == e and day_start <= s < day_end)
    if not overlaps:
        return None

    end_txt = f"〜{e:%H:%M}" if e < day_end else "〜翌日以降"
    if s < day_start:
        return {**ev, "label": "継続中", "sub": end_txt, "sort": (1, s)}
    return {**ev, "label": f"{s:%H:%M}〜", "sub": end_txt if e > s else "", "sort": (2, s)}


def get_events(cfg: dict, target: date | None = None) -> dict[str, Any]:
    """target 日（JST 00:00〜24:00）に被る予定を返す。"""
    user = env("ICLOUD_USER")
    password = env("ICLOUD_APP_PASSWORD")
    if not user or not password:
        raise ModuleSkipped("iCloud の認証情報（ICLOUD_USER / ICLOUD_APP_PASSWORD）が未設定です")

    import caldav  # 遅延 import（未インストールでも他モジュールに影響させない）

    today = target or today_jst()
    start, end = day_bounds(today)
    exclude = set(cfg.get("exclude_calendars", []))

    client = caldav.DAVClient(
        url=cfg.get("url", "https://caldav.icloud.com/"),
        username=user,
        password=password,
        timeout=int(cfg.get("timeout", 20)),
    )
    calendars = client.principal().calendars()

    events: dict[tuple, dict[str, Any]] = {}
    failed: list[str] = []
    for cal in calendars:
        try:
            name = cal.name or ""
        except Exception:
            name = ""
        if name in exclude:
            continue
        try:
            results = cal.search(start=start, end=end, event=True, expand=True)
        except Exception as e:  # カレンダー単位で失敗を隔離
            log.warning("カレンダー '%s' の検索に失敗: %s", name, e)
            failed.append(name or "(名称不明)")
            continue

        for obj in results:
            try:
                for comp in obj.icalendar_instance.walk("VEVENT"):
                    ev = _parse_vevent(comp)
                    if not ev:
                        continue
                    ev = _classify(ev, today)
                    if not ev:
                        continue
                    ev["calendar"] = name
                    events[(ev["uid"], str(ev["start"]), ev["summary"])] = ev
            except Exception as e:
                log.warning("予定のパースに失敗: %s", e)

    items = sorted(events.values(), key=lambda x: x["sort"])
    return {
        "items": [
            {k: ev[k] for k in ("label", "sub", "summary", "location", "calendar")}
            for ev in items
        ],
        "failed_calendars": failed,
    }
