"""ScombZ（芝浦工業大学 LMS）の課題・テスト・アンケート一覧を取得する読み取り専用クライアント。

認証の流れ（公式アプリ ScombApp と同じ Mobile API を使用、SSO/MFA 画面を経由しない）:
  1. POST smob/api/login   学籍番号+パスワード → Bearer token
  2. GET  smob/api/otkey   Bearer → ワンタイムキー（OTKEY）
  3. GET  mobile.scombz.../{OTKEY}/lms/task → リダイレクトで Web 用 SESSION Cookie を取得
  4. GET  scombz.../lms/task を SESSION 付きで取得し HTML を解析

参考: https://github.com/atuy1219/Scombz_Connector （認証経路・ページ構造）

秘密情報の扱い:
  - パスワード・token・OTKEY・SESSION はログや例外メッセージに一切含めない
    （requests の例外は URL を含むため、型名だけに置き換えて送出する）
  - 通信は許可したホストへの GET/POST のみ、リダイレクトは手動で追跡しホストを検証
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote, urljoin, urlparse

import requests

from .utils import JST

API_BASE = "https://smob.sic.shibaura-it.ac.jp/smob/api/"
MOBILE_HOST = "mobile.scombz.shibaura-it.ac.jp"
WEB_HOST = "scombz.shibaura-it.ac.jp"
WEB_BASE = f"https://{WEB_HOST}"
ALLOWED_HOSTS = {MOBILE_HOST, WEB_HOST}
BRIDGE_PATHS = ["/lms/task", "/portal/home"]

# Python 既定の UA だと有効な SESSION でも 403 になる事例があるため、一般的なブラウザ形式を使う
WEB_HEADERS = {
    "User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml",
    "Accept-Language": "ja,en;q=0.8",
}
API_HEADERS = {"Accept": "application/json", "User-Agent": "DailyBriefing/1.0"}
TIMEOUT = 25


class ScombZError(RuntimeError):
    """秘密情報を含まないメッセージだけを持つ例外。"""


@dataclass
class ScombZTask:
    title: str
    course: str
    kind: str
    due: datetime | None
    url: str | None


def _safe(call, what: str):
    try:
        return call()
    except requests.RequestException as e:
        # 例外文字列には URL（OTKEY を含む場合あり）が入るため型名のみ
        raise ScombZError(f"{what}に失敗しました（{type(e).__name__}）") from None


def _secret_ok(value) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 8192 and re.fullmatch(r"[\x21-\x7e]+", value) is not None


class ScombZClient:
    def __init__(self, user: str | None = None, password: str | None = None, token: str | None = None):
        self.user = user
        self.password = password
        self.token = token
        self.http = requests.Session()

    # ---------- Mobile API ----------
    @staticmethod
    def _user_candidates(user: str) -> list[str]:
        """入力ゆれ（前後空白・@ドメイン付き・大文字）を吸収したログイン ID 候補。"""
        raw = user.strip()
        local = raw.split("@", 1)[0]
        out: list[str] = []
        for c in (raw, local, local.lower(), local.upper()):
            if c and c not in out:
                out.append(c)
        return out

    @staticmethod
    def _format_hint(user: str, password: str) -> str:
        """値そのものは出さず、よくある入力ミスの有無だけを示す。"""
        hints = []
        if "@" in user:
            hints.append("ID に @ を含む")
        if user != user.strip():
            hints.append("ID の前後に空白")
        if password != password.strip():
            hints.append("パスワードの前後に空白")
        return "・".join(hints) or "形式上の問題は見当たりません"

    def _login_once(self, user: str, password: str) -> dict:
        r = _safe(lambda: self.http.post(
            urljoin(API_BASE, "login"),
            json={"user": user, "pass": password},
            headers={**API_HEADERS, "Content-Type": "application/json"},
            timeout=TIMEOUT, allow_redirects=False,
        ), "ScombZ ログイン")
        if r.status_code in (401, 403):
            return {"status": "BAD"}
        if not r.ok:
            raise ScombZError(f"ScombZ ログインで HTTP {r.status_code}")
        try:
            return r.json()
        except ValueError:
            raise ScombZError("ScombZ ログインの応答を解析できません") from None

    def login(self) -> str:
        if not self.user or not self.password:
            raise ScombZError("SCOMBZ_USER / SCOMBZ_PASSWORD が未設定です")
        # 改行はコピー時の混入とみなして除去（パスワード内部の文字は変えない）
        password = self.password.strip("\r\n")
        status = None
        for user in self._user_candidates(self.user):
            body = self._login_once(user, password)
            status = body.get("status")
            if status == "OK" and _secret_ok(body.get("token")):
                self.token = body["token"]
                return self.token
            if status != "BAD":
                break
        raise ScombZError(
            f"ScombZ ログインに失敗しました（status={status!s:.10}、"
            f"学籍番号またはパスワードを確認: {self._format_hint(self.user, self.password)}）"
        )

    def _api_get(self, path: str) -> dict:
        r = _safe(lambda: self.http.get(
            urljoin(API_BASE, path),
            headers={**API_HEADERS, "Authorization": f"Bearer {self.token}"},
            timeout=TIMEOUT, allow_redirects=False,
        ), "ScombZ API 呼び出し")
        if r.status_code in (401, 403):
            raise ScombZError("ScombZ の認証が切れています")
        if not r.ok:
            raise ScombZError(f"ScombZ API が HTTP {r.status_code}")
        return r.json()

    def _otkey(self) -> str:
        body = self._api_get("otkey")
        if body.get("status") != "OK" or not _secret_ok(body.get("otkey")):
            raise ScombZError("ScombZ のワンタイムキーを取得できませんでした")
        return body["otkey"]

    # ---------- Web session ----------
    def _web_session(self) -> None:
        """OTKEY 経由で Web 用 SESSION Cookie を self.http に格納する。"""
        otkey = self._otkey()
        for path in BRIDGE_PATHS:
            url = f"https://{MOBILE_HOST}/{quote(otkey, safe='')}{path}"
            for _ in range(6):
                host = urlparse(url).hostname
                if host not in ALLOWED_HOSTS:
                    raise ScombZError("ScombZ の認証経路が想定外のホストへ遷移しました")
                r = _safe(lambda u=url: self.http.get(u, headers=WEB_HEADERS, timeout=TIMEOUT,
                                                       allow_redirects=False), "ScombZ セッション取得")
                if any(c.name == "SESSION" for c in self.http.cookies):
                    return
                loc = r.headers.get("Location")
                if not (300 <= r.status_code < 400 and loc):
                    break
                url = urljoin(url, loc)
        raise ScombZError("ScombZ の Web セッションを取得できませんでした")

    def _get_html(self, path: str) -> str:
        r = _safe(lambda: self.http.get(WEB_BASE + path, headers=WEB_HEADERS, timeout=TIMEOUT,
                                        allow_redirects=False), "ScombZ ページ取得")
        if 300 <= r.status_code < 400 or r.status_code == 401:
            raise ScombZError("ScombZ の Web セッションが無効です（ログイン画面へ遷移）")
        if r.status_code == 403:
            raise ScombZError("ScombZ が HTTP 403 を返しました（接続元制限の可能性）")
        if not r.ok:
            raise ScombZError(f"ScombZ が HTTP {r.status_code}")
        return r.text

    # ---------- public ----------
    def fetch_tasks(self) -> list[ScombZTask]:
        if not self.token:
            self.login()
        try:
            self._web_session()
        except ScombZError:
            # 保存済み token が失効している場合はパスワードで取り直して1回だけ再試行
            if self.user and self.password:
                self.login()
                self._web_session()
            else:
                raise
        return parse_task_list(self._get_html("/lms/task"))


_DEADLINE = re.compile(r"(\d{4})[/\-.年]\s*(\d{1,2})[/\-.月]\s*(\d{1,2})日?(?:\s*(?:\([^)]*\)|（[^）]*）))?\s*(\d{1,2}):(\d{2})")


def parse_deadline(text: str) -> datetime | None:
    m = _DEADLINE.search(text or "")
    if not m:
        return None
    y, mo, d, h, mi = map(int, m.groups())
    if h == 24:  # 「24:00」表記への備え
        h, mi = 23, 59
    return datetime(y, mo, d, h, mi, tzinfo=JST)


def parse_task_list(html: str) -> list[ScombZTask]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, "html.parser")
    if soup.select_one("#taskList") is None:
        raise ScombZError("ScombZ の課題一覧ページの構造を認識できません（仕様変更の可能性）")

    def text(el) -> str:
        return re.sub(r"\s+", " ", el.get_text(" ", strip=True)).strip() if el else ""

    tasks: list[ScombZTask] = []
    for row in soup.select("#taskList .result_list_line"):
        link = row.select_one(".tasklist-title.online-mobile-hide a") or row.select_one(".tasklist-title a")
        title = text(link) or text(row.select_one(".tasklist-title"))
        if not title:
            continue
        href = link.get("href") if link else None
        url = urljoin(WEB_BASE, href) if href else None
        if url and urlparse(url).hostname != WEB_HOST:
            url = None
        tasks.append(ScombZTask(
            title=title,
            course=text(row.select_one(".tasklist-course")),
            kind=text(row.select_one(".tasklist-contents.online-mobile-hide")) or text(row.select_one(".tasklist-contents")),
            due=parse_deadline(text(row.select_one(".tasklist-deadline .deadline")) or text(row.select_one(".tasklist-deadline"))),
            url=url,
        ))
    return tasks
