"""朝刊パーソナルブリーフィング — メインオーケストレーター。

各モジュールを独立して実行し、どれが失敗しても代替表示でメール送信まで完走します。

    python main.py             # 取得 → HTML生成 → メール送信
    python main.py --dry-run   # 送信せず out/briefing.html に保存
"""
from __future__ import annotations

import argparse
import logging
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import yaml
from jinja2 import Environment, FileSystemLoader, select_autoescape

from modules.utils import ModuleSkipped, format_date_ja, log, now_jst

ROOT = Path(__file__).resolve().parent
OUT_DIR = ROOT / "out"


@dataclass
class ModuleResult:
    name: str
    ok: bool
    data: Any = None
    error: str | None = None
    skipped: bool = False          # 設定不足などによる意図的スキップ
    elapsed: float = 0.0
    meta: dict = field(default_factory=dict)


def run_module(name: str, fn: Callable[..., Any], *args: Any) -> ModuleResult:
    """モジュールを例外隔離して実行する（ここが耐障害性の要）。"""
    t0 = time.perf_counter()
    try:
        data = fn(*args)
        res = ModuleResult(name, True, data)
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


def collect(cfg: dict) -> dict[str, ModuleResult]:
    # モジュールの import 自体の失敗（依存ライブラリ欠如など）も隔離する
    def lazy(module: str, func: str) -> Callable[..., Any]:
        def call(*args: Any) -> Any:
            mod = __import__(f"modules.{module}", fromlist=[func])
            return getattr(mod, func)(*args)
        return call

    now = now_jst()
    return {
        "weather": run_module("天気", lazy("weather", "get_weather"), cfg["weather"]),
        "calendar": run_module("カレンダー", lazy("calendar", "get_today_events"), cfg["calendar"]),
        "tasks": run_module("課題", lazy("tasks", "get_tasks"), cfg["tasks"], now),
        "news": run_module("ニュース", lazy("news", "get_news"), cfg["news"]),
        "stocks": run_module("株価", lazy("stocks", "get_stocks"), cfg["stocks"]),
        "trivia": run_module("小ネタ", lazy("trivia", "get_trivia"), cfg["trivia"], now.date()),
    }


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
    lines = [f"■ {context['date_text']} の朝刊ブリーフィング", ""]

    w = r["weather"]
    if w.ok:
        u = w.data["umbrella"]
        lines.append(f"{u['icon']} {u['text']} / {w.data['temp_advice']}")
        for loc in w.data["locations"]:
            if loc["ok"]:
                lines.append(f"  {loc['name']}: {loc['label']} {loc['t_max']:.0f}/{loc['t_min']:.0f}℃ 降水{loc['pop']}%")
            else:
                lines.append(f"  {loc['name']}: 取得失敗")
    else:
        lines.append("天気: 取得失敗")

    lines += ["", "【今日の予定】"]
    c = r["calendar"]
    if c.ok:
        lines += [f"  {e['label']} {e['summary']}" for e in c.data["items"]] or ["  本日の予定はありません"]
    else:
        lines.append(f"  {c.error}" if c.skipped else "  取得失敗")

    lines += ["", "【課題】"]
    t = r["tasks"]
    if t.ok:
        lines += [f"  [{i['badge']['text']}] {i['due_text']} {i['title']}" for i in t.data["items"]] or ["  直近の締切はありません"]
    else:
        lines.append("  取得失敗")

    s = r["stocks"]
    lines += ["", "【マーケット】"]
    if s.ok:
        lines += [f"  {x['name']}: {x['price']} ({x['change']})" if x["ok"] else f"  {x['name']}: 取得失敗" for x in s.data["rows"]]
    else:
        lines.append("  取得失敗")

    n = r["news"]
    if n.ok:
        for cat in n.data.values():
            lines += ["", f"【{cat['label']}】"]
            lines += [f"  ・{i['title']}\n    {i['link']}" for i in cat["items"]] or ["  取得失敗"]

    tv = r["trivia"]
    if tv.ok:
        lines += ["", f"【1分小ネタ】{tv.data['title']}", f"  {tv.data['body']}"]
    return "\n".join(lines)


def fallback_html(text: str) -> str:
    """テンプレート描画自体が失敗したときの最終手段。"""
    from html import escape
    return f"<html><body><pre style='font-family:sans-serif;white-space:pre-wrap'>{escape(text)}</pre></body></html>"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dry-run", action="store_true", help="送信せず out/briefing.html に保存")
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
    results = collect(cfg)

    failures = [r for r in results.values() if not r.ok and not r.skipped]
    context = {
        "r": results,
        "now": now,
        "date_text": format_date_ja(now.date()),
        "generated_at": now.strftime("%H:%M"),
        "failures": failures,
        "skipped": [r for r in results.values() if r.skipped],
    }

    text = render_text(context)
    try:
        html = render_html(context)
    except Exception:
        log.error("テンプレート描画失敗。プレーン版で送信します\n%s", traceback.format_exc())
        html = fallback_html(text)

    subject = f"{cfg['mail']['subject_prefix']} {now:%m/%d}（{format_date_ja(now.date())[-2]}）"
    if results["weather"].ok:
        u = results["weather"].data["umbrella"]
        subject += f" {u['icon']}{u['text']}"
    if failures:
        subject += f" ⚠️{len(failures)}件取得失敗"

    OUT_DIR.mkdir(exist_ok=True)
    (OUT_DIR / "briefing.html").write_text(html, encoding="utf-8")
    (OUT_DIR / "briefing.txt").write_text(text, encoding="utf-8")

    if args.dry_run:
        log.info("ドライラン: %s を出力しました（件名: %s）", OUT_DIR / "briefing.html", subject)
        return 0

    from modules.mailer import send_mail
    try:
        send_mail(subject, html, text, sender_name=cfg["mail"].get("sender_name", "Morning Briefing"))
    except Exception as e:
        log.error("メール送信に失敗しました: %s", e)
        return 1  # 送信失敗だけは Actions を赤くして気付けるようにする
    return 0


if __name__ == "__main__":
    sys.exit(main())
