"""② 天気（Open-Meteo / APIキー不要）+ ① 傘・気温アドバイス。"""
from __future__ import annotations

from datetime import date
from typing import Any

from .utils import http_session, log, today_jst

API_URL = "https://api.open-meteo.com/v1/forecast"

# WMO Weather interpretation codes → (アイコン, 日本語)
WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("☀️", "快晴"),
    1: ("🌤️", "晴れ"),
    2: ("⛅", "晴れ時々曇り"),
    3: ("☁️", "曇り"),
    45: ("🌫️", "霧"),
    48: ("🌫️", "霧氷"),
    51: ("🌦️", "弱い霧雨"),
    53: ("🌦️", "霧雨"),
    55: ("🌧️", "強い霧雨"),
    56: ("🌧️", "着氷性の霧雨"),
    57: ("🌧️", "強い着氷性の霧雨"),
    61: ("🌦️", "小雨"),
    63: ("🌧️", "雨"),
    65: ("🌧️", "大雨"),
    66: ("🌧️", "着氷性の雨"),
    67: ("🌧️", "強い着氷性の雨"),
    71: ("🌨️", "小雪"),
    73: ("🌨️", "雪"),
    75: ("❄️", "大雪"),
    77: ("🌨️", "霧雪"),
    80: ("🌦️", "にわか雨"),
    81: ("🌧️", "強いにわか雨"),
    82: ("⛈️", "激しいにわか雨"),
    85: ("🌨️", "にわか雪"),
    86: ("❄️", "強いにわか雪"),
    95: ("⛈️", "雷雨"),
    96: ("⛈️", "雷雨（ひょう）"),
    99: ("⛈️", "激しい雷雨（ひょう）"),
}


def describe(code: int | None) -> tuple[str, str]:
    if code is None:
        return ("❔", "不明")
    return WMO_CODES.get(int(code), ("❔", f"コード{code}"))


def _hourly(data: dict, target: date, start: int, end: int) -> list[dict[str, Any]]:
    """target 日の start 時〜end 時の1時間ごとの予報。"""
    hourly = data.get("hourly") or {}
    out = []
    for i, ts in enumerate(hourly.get("time", [])):
        # ts 例: "2026-12-11T06:00"
        if not ts.startswith(target.isoformat()):
            continue
        hour = int(ts[11:13])
        if not (start <= hour <= end):
            continue
        icon, label = describe(hourly["weather_code"][i])
        pop = hourly["precipitation_probability"][i]
        temp = hourly["temperature_2m"][i]
        out.append({
            "hour": hour,
            "code": hourly["weather_code"][i],
            "icon": icon,
            "label": label,
            "temp": round(temp) if temp is not None else None,
            "pop": int(pop) if pop is not None else 0,
        })
    return out


def _fetch_location(loc: dict[str, Any], session, target: date, hourly_cfg: dict) -> dict[str, Any]:
    params = {
        "latitude": loc["latitude"],
        "longitude": loc["longitude"],
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_probability_max",
        "hourly": "temperature_2m,precipitation_probability,weather_code",
        "timezone": "Asia/Tokyo",
        "past_days": 1,      # 前日比のため昨日分も取得
        "forecast_days": 2,  # 夕刊では明日分を使う
    }
    r = session.get(API_URL, params=params, timeout=15)
    r.raise_for_status()
    data = r.json()
    daily = data["daily"]

    dates: list[str] = daily["time"]
    key = target.isoformat()
    if key not in dates:
        raise ValueError(f"{key} のデータがありません: {dates}")
    i = dates.index(key)

    code = daily["weather_code"][i]
    icon, label = describe(code)
    yesterday_max = daily["temperature_2m_max"][i - 1] if i > 0 else None
    pop = daily["precipitation_probability_max"][i]
    hours = _hourly(data, target, int(hourly_cfg.get("start", 6)), int(hourly_cfg.get("end", 23)))
    # 日別の最大値は深夜の雨も含むため、活動時間帯（表示する時間帯）の最大値を優先して傘判定に使う
    if hours:
        pop = max(h["pop"] for h in hours)
        # 天気も同様に時間帯内で最も悪い（WMOコードが大きい）ものを代表値にする
        code = max(h["code"] for h in hours)
        icon, label = describe(code)
    return {
        "name": loc["name"],
        "area": loc.get("area", ""),
        "ok": True,
        "code": code,
        "icon": icon,
        "label": label,
        "t_max": daily["temperature_2m_max"][i],
        "t_min": daily["temperature_2m_min"][i],
        "pop": int(pop) if pop is not None else 0,
        "prev_max": yesterday_max,
        "hourly": hours,
    }


def _is_duplicate(a: dict, b: dict, rules: dict) -> bool:
    return (
        a["code"] == b["code"]
        and abs(a["t_max"] - b["t_max"]) <= float(rules.get("max_temp_diff", 1.0))
        and abs(a["pop"] - b["pop"]) <= int(rules.get("pop_diff", 10))
    )


def _umbrella(max_pop: int, cfg: dict) -> dict[str, str]:
    if max_pop >= int(cfg.get("required_from", 60)):
        return {"level": "required", "icon": "☔", "text": "雨具必須"}
    if max_pop >= int(cfg.get("foldable_from", 30)):
        return {"level": "foldable", "icon": "🌂", "text": "折りたたみ推奨"}
    return {"level": "none", "icon": "🙆", "text": "傘不要"}


def _temp_advice(home: dict, prev_label: str) -> str:
    y = home.get("prev_max")
    if y is None:
        return "前日の気温データなし"
    diff = round(home["t_max"] - y, 1)
    if abs(diff) < 1.0:
        return f"最高気温は{prev_label}とほぼ同じ"
    if diff > 0:
        tip = "薄手の服装で" if diff >= 3 else "やや軽めの服装で"
        return f"{prev_label}より{diff:.1f}℃高い・{tip}"
    tip = "しっかり防寒を" if diff <= -3 else "一枚多めに"
    return f"{prev_label}より{abs(diff):.1f}℃低い・{tip}"


def get_weather(cfg: dict, target: date | None = None) -> dict[str, Any]:
    target = target or today_jst()
    prev_label = "昨日" if target == today_jst() else "今日"
    session = http_session()
    results: list[dict[str, Any]] = []
    for loc in cfg["locations"]:
        try:
            results.append(_fetch_location(loc, session, target, cfg.get("hourly", {})))
        except Exception as e:  # 1地点の失敗で他地点を巻き込まない
            log.warning("天気取得失敗 %s: %s", loc.get("name"), e)
            results.append({"name": loc["name"], "area": loc.get("area", ""), "ok": False, "error": str(e)})

    ok = [r for r in results if r["ok"]]
    if not ok:
        raise RuntimeError("全地点の天気取得に失敗しました")

    merged = (
        len(results) == 2
        and len(ok) == 2
        and _is_duplicate(ok[0], ok[1], cfg.get("merge_rules", {}))
    )
    if merged:
        merged_entry = dict(ok[0])
        merged_entry["name"] = "・".join(r["name"] for r in ok)
        merged_entry["area"] = " / ".join(r["area"] for r in ok if r["area"])
        display = [merged_entry]
    else:
        display = results

    home = results[0] if results[0]["ok"] else ok[0]
    return {
        "merged": merged,
        "locations": display,
        "umbrella": _umbrella(max(r["pop"] for r in ok), cfg.get("umbrella", {})),
        "temp_advice": _temp_advice(home, prev_label),
    }
