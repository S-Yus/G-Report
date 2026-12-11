"""⑦ 朝礼で使える1分小ネタ。

優先順位: Gemini API → OpenAI API → Wikipedia（今日は何の日）→ 静的フォールバック
APIキーが未設定・エラーの場合は自動で次の手段に切り替わります。
"""
from __future__ import annotations

import json
import re
from datetime import date
from typing import Any

from .utils import env, http_session, log

PROMPT = """今日は{month}月{day}日です。
朝礼の1分間スピーチで使える小ネタを作ってください。
- 「今日は何の日」（記念日・歴史的出来事・雑学）から事実として確かなものを1つ選ぶ
- そこから得られる、仕事や日常に活かせるポジティブな教訓を添える
- 本文は日本語で150文字程度、話し言葉で親しみやすく
- 出力は次のJSONのみ: {{"title": "（20文字以内の見出し）", "body": "（本文）"}}"""

NEGATIVE = re.compile(
    r"事件|事故|爆破|爆発|テロ|殺|死|災|墜落|沈没|戦争|戦闘|襲撃|暗殺|侵攻|虐|処刑|インシデント|地震|噴火|空襲|逮捕"
)

LESSONS = [
    "小さな一歩の積み重ねが、やがて大きな成果につながります。今日も目の前の一つを丁寧に進めましょう。",
    "歴史に残る出来事も、最初は誰かの「やってみよう」から始まりました。新しい挑戦を恐れずにいきましょう。",
    "続けることは才能です。昨日の自分より少しだけ前へ、を意識してみましょう。",
    "周りの人の支えがあってこそ前に進めます。今日は誰かに「ありがとう」を伝えてみませんか。",
    "準備が整った人にチャンスは訪れます。今日の準備が、明日の自分を助けてくれます。",
]


def _parse_json(text: str) -> dict[str, str]:
    m = re.search(r"\{.*\}", text, re.S)
    data = json.loads(m.group(0) if m else text)
    title, body = str(data.get("title", "")).strip(), str(data.get("body", "")).strip()
    if not body:
        raise ValueError("本文が空です")
    return {"title": title or "今日の小ネタ", "body": body}


GEMINI_BASE = "https://generativelanguage.googleapis.com/v1beta"


def _latest_gemini_flash(session, headers) -> str:
    """ListModels から generateContent 対応の最新 Flash（lite/preview 等を除く）を選ぶ。"""
    names: list[str] = []
    page = None
    while True:
        r = session.get(f"{GEMINI_BASE}/models", headers=headers,
                        params={"pageSize": 1000, **({"pageToken": page} if page else {})}, timeout=15)
        r.raise_for_status()
        data = r.json()
        names += [m["name"].removeprefix("models/") for m in data.get("models", [])
                  if "generateContent" in m.get("supportedGenerationMethods", [])]
        page = data.get("nextPageToken")
        if not page:
            break

    def version(n: str) -> tuple:
        m = re.match(r"gemini-(\d+(?:\.\d+)?)-flash$", n)
        return (float(m.group(1)),) if m else (-1.0,)

    stable = sorted((n for n in names if version(n)[0] >= 0), key=version, reverse=True)
    if stable:
        return stable[0]
    if "gemini-flash-latest" in names:
        return "gemini-flash-latest"
    raise RuntimeError("利用可能な Gemini Flash モデルが見つかりません")


def _from_gemini(d: date, cfg: dict) -> dict[str, str]:
    key = env("GEMINI_API_KEY")
    if not key:
        raise RuntimeError("GEMINI_API_KEY 未設定")
    model = env("GEMINI_MODEL", cfg.get("gemini_model", "gemini-flash-latest"))
    payload = {
        "contents": [{"parts": [{"text": PROMPT.format(month=d.month, day=d.day)}]}],
        "generationConfig": {"temperature": 0.9, "responseMimeType": "application/json"},
    }
    # キーはURLではなくヘッダーで渡す（エラーメッセージ経由でログに漏れないように）
    session = http_session()
    headers = {"x-goog-api-key": key}
    timeout = int(cfg.get("timeout", 30))

    def call(m: str):
        return session.post(f"{GEMINI_BASE}/models/{m}:generateContent",
                            headers=headers, json=payload, timeout=timeout)

    r = call(model)
    if r.status_code == 404:  # モデル廃止時は利用可能な最新 Flash に自動切替
        fallback = _latest_gemini_flash(session, headers)
        log.info("Gemini モデル %s は利用不可 → %s に切替", model, fallback)
        model = fallback
        r = call(model)
    r.raise_for_status()
    text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
    return {**_parse_json(text), "source": f"Gemini ({model})"}


def _from_openai(d: date, cfg: dict) -> dict[str, str]:
    key = env("OPENAI_API_KEY")
    if not key:
        raise RuntimeError("OPENAI_API_KEY 未設定")
    model = env("OPENAI_MODEL", cfg.get("openai_model", "gpt-4o-mini"))
    r = http_session().post(
        "https://api.openai.com/v1/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": PROMPT.format(month=d.month, day=d.day)}],
            "response_format": {"type": "json_object"},
            "temperature": 0.9,
        },
        timeout=int(cfg.get("timeout", 30)),
    )
    r.raise_for_status()
    text = r.json()["choices"][0]["message"]["content"]
    return {**_parse_json(text), "source": f"OpenAI ({model})"}


def _section(text: str, heading: str) -> list[str]:
    m = re.search(rf"^==+\s*{heading}\s*==+\s*$(.*?)(?=^==\s|\Z)", text, re.S | re.M)
    if not m:
        return []
    return [ln.strip() for ln in m.group(1).splitlines() if ln.strip() and not ln.startswith("=")]


def _from_wikipedia(d: date, cfg: dict) -> dict[str, str]:
    r = http_session().get(
        "https://ja.wikipedia.org/w/api.php",
        params={
            "action": "query", "prop": "extracts", "explaintext": 1,
            "titles": f"{d.month}月{d.day}日", "format": "json", "formatversion": 2,
        },
        timeout=15,
    )
    r.raise_for_status()
    text = r.json()["query"]["pages"][0]["extract"]

    events = [ln for ln in _section(text, "できごと") if re.match(r"^\d{3,4}年", ln)]
    # 朝礼向けに短い項目を優先（長い解説付きの項目は見出し部分だけ使う）
    events = [re.split(r"[：。]", ln)[0] for ln in events]
    events = [ln for ln in events if len(ln) <= 60] or events
    # 朝礼にふさわしくない暗い話題は除外
    positive = [ln for ln in events if not NEGATIVE.search(ln)]
    events = positive or events
    if not events:
        raise ValueError("できごとセクションが見つかりません")
    # 日付で決まる擬似ランダム選択（同じ日に再実行しても同じネタ）
    pick = events[(d.toordinal() * 7) % len(events)]
    pick = re.sub(r"\s*-\s*", " ── ", pick, count=1)
    lesson = LESSONS[d.toordinal() % len(LESSONS)]
    return {
        "title": f"{d.month}月{d.day}日は何の日？",
        "body": f"{pick.rstrip('。')}。{lesson}",
        "source": "Wikipedia",
    }


def _static(d: date) -> dict[str, str]:
    return {
        "title": f"{d.month}月{d.day}日の一言",
        "body": LESSONS[d.toordinal() % len(LESSONS)],
        "source": "静的フォールバック",
    }


def get_trivia(cfg: dict, d: date) -> dict[str, Any]:
    tried: list[str] = []
    for fn in (_from_gemini, _from_openai, _from_wikipedia):
        try:
            return {**fn(d, cfg), "tried": tried}
        except Exception as e:
            log.info("小ネタ %s スキップ: %s", fn.__name__, e)
            tried.append(f"{fn.__name__.removeprefix('_from_')}: {e}")
    return {**_static(d), "tried": tried}
