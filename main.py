"""パーソナルブリーフィング（朝刊・夕刊）— メインオーケストレーター。

各モジュールを独立して実行し、どれが失敗しても代替表示でメール送信まで完走します。

    python main.py                         # 時刻から自動判定（12時前=朝刊 / 以降=夕刊）
    python main.py --edition morning       # 朝刊: 今日の天気・予定・課題・市況・ニュース・小ネタ
    python main.py --edition evening       # 夕刊: 明日の天気・予定・課題・本日の市況・ニュース
    python main.py --edition evening --dry-run   # 送信せず out/ に保存
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from modules.utils import WEEKDAYS_JA, ModuleSkipped, log, now_jst

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"

EDITIONS: dict[str, dict[str, str]] = {
    "morning": {
        "key": "morning",
        "name": "朝刊",
        "name_en": "Morning Edition",
        "day_word": "今日",
        "weather_title": "今日の天気",
        "calendar_title": "今日の予定",
        "market_title": "マーケット",
        "news_title": "ニュース",
    },
    "evening": {
        "key": "evening",
        "name": "夕刊",
        "name_en": "Evening Edition",
        "day_word": "明日",
        "weather_title": "明日の天気",
        "calendar_title": "明日の予定",
        "market_title": "本日のマーケット",
        "news_title": "今日のニュース",
    },
}


@dataclass
class ModuleResult:
    name: str
    ok: bool
    data: Any = None
    error: str | None = None
    skipped: bool = False          # 設定不足などによる意図的スキップ
    elapsed: float = 0.0


def run_module(name: str, fn: Callable[..., Any], *args: Any) -> ModuleResult:
    """モジュールを例外隔離して実行する（ここが耐障害性の要）。"""
    t0 = time.perf_counter()
    try:
        res = ModuleResult(name, True, fn(*args))
    except ModuleSkipped as e:
        log.info("[%s] スキップ: %s", name, e)
        res = ModuleResult(name, False, error=str(e), skipped=True)
    except BaseException as e:  # noqa: BLE001 — SystemExit 等も含めて絶対に止めない
        if isinstance(e, KeyboardInterrupt):
            raise
        log.error("[%s] 失敗: %s\n%s", name, e, traceback.format_exc())
        res = ModuleResult(name, False, error=f"{type(e).__name__}: {e}")
    res.elapsed = time.perf_counter() - t0
    log.info("[%s] %s (%.1fs)", name, "OK" if res.ok else "NG", res.elapsed)
    return res


def load_config() -> dict:
    with open(ROOT / "config.yaml", encoding="utf-8") as f:
        return yaml.safe_load(f)


def short_date(d: date) -> str:
    return f"{d.month}/{d.day}（{WEEKDAYS_JA[d.weekday()]}）"


def collect(cfg: dict, edition: str) -> dict[str, ModuleResult]:
    # モジュールの import 自体の失敗（依存ライブラリ欠如など）も隔離する
    def lazy(module: str, func: str) -> Callable[..., Any]:
        def call(*args: Any) -> Any:
            mod = __import__(f"modules.{module}", fromlist=[func])
            return getattr(mod, func)(*args)
        return call

    now = now_jst()
    target = now.date() if edition == "morning" else now.date() + timedelta(days=1)
    results = {
        "weather": run_module("天気", lazy("weather", "get_weather"), cfg["weather"], target),
        "calendar": run_module("カレンダー", lazy("calendar", "get_events"), cfg["calendar"], target),
        "tasks": run_module("課題", lazy("tasks", "get_tasks"), cfg["tasks"], now),
        "stocks": run_module("株価", lazy("stocks", "get_stocks"), cfg["stocks"]),
        "news": run_module("ニュース", lazy("news", "get_news"), cfg["news"]),
    }
    if edition == "morning":
        results["trivia"] = run_module("小ネタ", lazy("trivia", "get_trivia"), cfg["trivia"], now.date())
    return results


def render_html(context: dict) -> str:
    env = Environment(
        loader=FileSystemLoader(ROOT / "templates"),
        autoescape=select_autoescape(["html", "j2"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )
    return env.get_template("briefing.html.j2").render(**context)


def render_text(context: dict) -> str:
    """HTML非対応クライアント・プレビュー用のプレーンテキスト版。"""
    r: dict[str, ModuleResult] = context["r"]
    ed = context["edition"]
    lines = [f"{ed['name']}　{context['date_text']}", ""]

    w = r["weather"]
    lines.append(f"■ {ed['weather_title']}（{context['target_text']}）")
    if w.ok:
        u = w.data["umbrella"]
        lines.append(f"  {u['text']} / {w.data['temp_advice']}")
        for loc in w.data["locations"]:
            if loc["ok"]:
                lines.append(f"  {loc['name']}: {loc['label']} {loc['t_max']:.0f}°/{loc['t_min']:.0f}° 降水{loc['pop']}%")
            else:
                lines.append(f"  {loc['name']}: 取得失敗")
    else:
        lines.append("  取得失敗")

    lines += ["", f"■ {ed['calendar_title']}"]
    c = r["calendar"]
    if c.ok:
        lines += [f"  {e['label']} {e['summary']}" for e in c.data["items"]] or ["  予定はありません"]
    else:
        lines.append(f"  {c.error}" if c.skipped else "  取得失敗")

    lines += ["", "■ 課題・締切"]
    t = r["tasks"]
    if t.ok:
        lines += [f"  [{i['badge']['text']}] {i['due_text']} {i['title']}" for i in t.data["items"]] or ["  直近の締切はありません"]
    else:
        lines.append("  取得失敗")

    s = r["stocks"]
    lines += ["", f"■ {ed['market_title']}"]
    if s.ok:
        lines += [f"  {x['name']}: {x['price']} ({x['change']})" if x["ok"] else f"  {x['name']}: 取得失敗" for x in s.data["rows"]]
    else:
        lines.append("  取得失敗")

    n = r["news"]
    if n.ok:
        for cat in n.data.values():
            lines += ["", f"■ {cat['label']}"]
            lines += [f"  ・{i['title']}\n    {i['link']}" for i in cat["items"]] or ["  取得失敗"]

    tv = r.get("trivia")
    if tv and tv.ok:
        lines += ["", f"■ 朝礼の1分小ネタ：{tv.data['title']}", f"  {tv.data['body']}"]
    return "\n".join(lines)


def fallback_html(text: str) -> str:
    """テンプレート描画自体が失敗したときの最終手段。"""
    from html import escape
    return f"<html><body><pre style='font-family:sans-serif;white-space:pre-wrap'>{escape(text)}</pre></body></html>"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--edition", choices=["auto", "morning", "evening"], default="auto")
    parser.add_argument("--dry-run", action="store_true", help="送信せず out/ に保存")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", stream=sys.stdout)
    for noisy in ("yfinance", "urllib3", "caldav", "peewee"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    # dotenv はローカル実行用（GitHub Actions では Secrets が環境変数で渡る）
    try:
        from dotenv import load_dotenv
        load_dotenv(ROOT / ".env")
    except ImportError:
        pass

    cfg = load_config()
    now = now_jst()
    key = args.edition if args.edition != "auto" else ("morning" if now.hour < 12 else "evening")
    edition = EDITIONS[key]
    target = now.date() if key == "morning" else now.date() + timedelta(days=1)
    log.info("%s を作成します（対象日 %s）", edition["name"], target)

    results = collect(cfg, key)
    failures = [r for r in results.values() if not r.ok and not r.skipped]
    context = {
        "r": results,
        "edition": edition,
        "date_text": f"{now.month}月{now.day}日（{WEEKDAYS_JA[now.weekday()]}）",
        "year": now.year,
        "target_text": short_date(target),
        "generated_at": now.strftime("%H:%M"),
        "failures": failures,
    }

    text = render_text(context)
    try:
        html = render_html(context)
    except Exception:
        log.error("テンプレート描画失敗。プレーン版で送信します\n%s", traceback.format_exc())
        html = fallback_html(text)

    subject = f"{edition['name']}｜{short_date(now.date())}"
    if results["weather"].ok:
        prefix = "" if key == "morning" else "明日 "
        subject += f"　{prefix}{results['weather'].data['umbrella']['text']}"
    if failures:
        subject += f"（{len(failures)}件取得失敗）"

    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / f"{key}.html").write_text(html, encoding="utf-8")
    (OUT_DIR / f"{key}.txt").write_text(text, encoding="utf-8")

    if args.dry_run:
        log.info("ドライラン: %s を出力しました（件名: %s）", OUT_DIR / f"{key}.html", subject)
        return 0

    from modules.mailer import send_mail
    try:
        send_mail(subject, html, text, sender_name=cfg["mail"].get("sender_name", "Daily Briefing"))
    except Exception as e:
        log.error("メール送信に失敗しました: %s", e)
        return 1  # 送信失敗だけは Actions を赤くして気付けるようにする
    return 0


if __name__ == "__main__":
    sys.exit(main())
