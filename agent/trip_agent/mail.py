"""trip_agent.mail — 邮件发送抽象（2026-12-28 Task 4）。

MailSender 接口 + 首版 SMTP 实现（标准库 smtplib，零新依赖）。
环境变量：SMTP_HOST / SMTP_PORT / SMTP_USER / SMTP_PASS / MAIL_FROM。
SMTP_HOST 未配置 → get_mail_sender() 返回 None（调用方 503 降级）。
将来换 Resend 等 API：新增一个 MailSender 实现类即可，业务代码不动。
"""
from __future__ import annotations

import os
import smtplib
from email.mime.text import MIMEText
from typing import Protocol


class MailSender(Protocol):
    def send(self, to: str, subject: str, html: str) -> None: ...


class SmtpMailSender:
    """标准库 SMTP：465 端口走 SMTP_SSL，其余走 SMTP + STARTTLS。"""

    def __init__(
        self, host: str, port: int, user: str, password: str, mail_from: str
    ) -> None:
        self.host = host
        self.port = int(port)
        self.user = user
        self.password = password
        self.mail_from = mail_from

    def send(self, to: str, subject: str, html: str) -> None:
        msg = MIMEText(html, "html", "utf-8")
        msg["Subject"] = subject
        msg["From"] = self.mail_from
        msg["To"] = to
        raw = msg.as_string()
        if self.port == 465:
            with smtplib.SMTP_SSL(self.host, self.port) as client:
                client.login(self.user, self.password)
                client.sendmail(self.mail_from, [to], raw)
        else:
            with smtplib.SMTP(self.host, self.port) as client:
                client.starttls()
                client.login(self.user, self.password)
                client.sendmail(self.mail_from, [to], raw)


def get_mail_sender() -> MailSender | None:
    """从环境变量构建发送器；SMTP_HOST 未配置 → None（绑定/找回端点 503 降级）。"""
    host = os.environ.get("SMTP_HOST")
    if not host:
        return None
    return SmtpMailSender(
        host=host,
        port=int(os.environ.get("SMTP_PORT", "465")),
        user=os.environ.get("SMTP_USER", ""),
        password=os.environ.get("SMTP_PASS", ""),
        mail_from=os.environ.get("MAIL_FROM", ""),
    )
