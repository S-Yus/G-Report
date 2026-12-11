"""⑥ 株価・為替サマリー（yfinance）。"""
from __future__ import annotations

import math
from typing import Any

from .utils import log

COLORS = {
    # 日本式: 上昇=赤 / 下落=緑
    "jp": {"up": "up-red", "down": "down-green"},
    # 米国式: 上昇=緑 / 下落=赤
    "us": {"up": "up-green", "down": "down-red"},
}


def _fmt(value: float, decimals: int) -> str:
    return f"{value:,.{decimals}f}"


def _fetch_quote(symbol: str) -> dict[str, Any]:
    import yfinance as yf

    hist = yf.Ticker(symbol).history(period="10d", interval="1d", auto_adjust=False)
    if hist is None or hist.empty:
        raise ValueError("データなし（ティッカー誤りまたは取得制限）")
    closes = hist["Close"].dropna()
    closes = closes[closes.map(lambda v: not math.isnan(v) and v > 0)]
    if len(closes) < 2:
        raise ValueError("前日比を計算できるデータが不足")
    last, prev = float(closes.iloc[-1]), float(closes.iloc[-2])
    return {"last": last, "prev": prev, "as_of": closes.index[-1].strftime("%m/%d")}


def get_stocks(cfg: dict) -> dict[str, Any]:
    palette = COLORS.get(cfg.get("color_style", "jp"), COLORS["jp"])
    rows: list[dict[str, Any]] = []
    for s in cfg.get("symbols", []):
        symbol, name = s["symbol"], s.get("name", s["symbol"])
        decimals = int(s.get("decimals", 2))
        unit = s.get("unit", "")
        try:
            q = _fetch_quote(symbol)
            diff = q["last"] - q["prev"]
            pct = diff / q["prev"] * 100
            if abs(pct) < 0.005:
                cls, arrow = "flat", "→"
            elif diff > 0:
                cls, arrow = palette["up"], "▲"
            else:
                cls, arrow = palette["down"], "▼"
            price = _fmt(q["last"], decimals)
            rows.append({
                "ok": True,
                "symbol": symbol,
                "name": name,
                "price": f"{unit}{price}" if unit == "$" else f"{price}{unit}",
                "change": f"{arrow} {pct:+.2f}%",
                "change_abs": f"{diff:+,.{decimals}f}",
                "class": cls,
                "as_of": q["as_of"],
            })
        except Exception as e:  # 銘柄単位で失敗を隔離
            log.warning("株価取得失敗 %s: %s", symbol, e)
            rows.append({"ok": False, "symbol": symbol, "name": name, "error": str(e)})

    if rows and not any(r["ok"] for r in rows):
        raise RuntimeError("全銘柄の取得に失敗しました")
    return {"rows": rows}
