"""Gmail SMTP (smtp.gmail.com:465 / SSL) でメール送信。"""
from __future__ import annotations

import smtplib
import ssl
import time
from email.header import Header
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid

from .utils import env, log

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT = 465


def send_mail(subject: str, html: str, text: str, sender_name: str = "Morning Briefing", retries: int = 3) -> None:
    user = env("GMAIL_USER")
    # Google のアプリパスワードは「abcd efgh ...」と空白入りで表示されるため除去
    password = (env("GMAIL_APP_PASSWORD") or "").replace(" ", "")
    to_raw = env("MAIL_TO") or user
    if not user or not password:
        raise RuntimeError("GMAIL_USER / GMAIL_APP_PASSWORD が未設定です")
    recipients = [a.strip() for a in (to_raw or "").split(",") if a.strip()]

    msg = MIMEMultipart("alternative")
    msg["Subject"] = str(Header(subject, "utf-8"))
    msg["From"] = formataddr((str(Header(sender_name, "utf-8")), user))
    msg["To"] = ", ".join(recipients)
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="briefing.local")
    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))  # 最後のパートが優先表示される

    context = ssl.create_default_context()
    last_err: Exception | None = None
    if len(password) != 16:
        log.warning("GMAIL_APP_PASSWORD が %d 文字です（アプリパスワードは空白を除いて16文字）", len(password))

    for attempt in range(1, retries + 1):
        try:
            with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=context, timeout=30) as smtp:
                try:
                    smtp.login(user, password)
                except (smtplib.SMTPAuthenticationError, smtplib.SMTPServerDisconnected) as e:
                    # Gmail は認証失敗時に 535 を返さず接続を切ることがあるため両方を認証失敗とみなす
                    raise RuntimeError(
                        f"Gmail ログイン失敗（{type(e).__name__}）: GMAIL_USER と、その同じアカウントで発行した"
                        "アプリパスワード（16文字）が GMAIL_APP_PASSWORD に設定されているか確認してください"
                    ) from e
                smtp.sendmail(user, recipients, msg.as_string())
            log.info("メール送信成功 → %d 件", len(recipients))
            return
        except RuntimeError:
            raise  # 認証エラーはリトライしても無駄
        except Exception as e:
            last_err = e
            log.warning("メール送信失敗 (%d/%d): %s", attempt, retries, e)
            time.sleep(5 * attempt)
    raise RuntimeError(f"メール送信に{retries}回失敗しました: {last_err}")
