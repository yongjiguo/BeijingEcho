"""Task 4 mail 模块测试：MailSender 抽象、SMTP 组装、465/587 分流、未配置降级。"""
import pytest

from trip_agent import mail
from trip_agent.mail import SmtpMailSender, get_mail_sender

ENV = {
    "SMTP_HOST": "smtp.example.com",
    "SMTP_PORT": "465",
    "SMTP_USER": "u@example.com",
    "SMTP_PASS": "secret",
    "MAIL_FROM": "noreply@example.com",
}


class FakeSMTP:
    """捕获 sendmail 的假 SMTP（SSL 与 starttls 共用）。"""
    calls: list[dict] = []
    kind = "ssl"

    def __init__(self, host, port):
        self.host, self.port = host, port
        FakeSMTP.calls.append({"kind": FakeSMTP.kind, "host": host, "port": port})

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self):
        self.tls = True

    def login(self, u, p):
        self.login_args = (u, p)

    def sendmail(self, frm, tos, raw):
        self.last_raw = raw
        self.last_from, self.last_tos = frm, tos


@pytest.fixture
def clean_env(monkeypatch):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    return monkeypatch


def test_get_mail_sender_none_when_unconfigured(clean_env):
    assert get_mail_sender() is None


def test_get_mail_sender_from_env(clean_env):
    for k, v in ENV.items():
        clean_env.setenv(k, v)
    sender = get_mail_sender()
    assert isinstance(sender, SmtpMailSender)
    assert sender.host == "smtp.example.com" and sender.port == 465
    assert sender.mail_from == "noreply@example.com"


def test_send_465_uses_ssl_587_uses_starttls(clean_env, monkeypatch):
    captured = []

    class Recorder(FakeSMTP):
        def __init__(self, host, port):
            super().__init__(host, port)
            captured.append(self)

    for k, v in ENV.items():
        clean_env.setenv(k, v)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", Recorder)
    get_mail_sender().send("t@u.com", "s", "<p>1</p>")
    assert captured[-1].port == 465

    clean_env.setenv("SMTP_PORT", "587")
    monkeypatch.setattr(mail.smtplib, "SMTP", Recorder)
    get_mail_sender().send("t@u.com", "s", "<p>1</p>")
    assert captured[-1].port == 587
    assert hasattr(captured[-1], "tls")  # 587 走了 starttls


def test_sendmail_payload_has_from_to_subject_html(clean_env, monkeypatch):
    sent = {}

    class Spy(FakeSMTP):
        def sendmail(self, frm, tos, raw):
            sent["from"], sent["to"], sent["raw"] = frm, tos, raw

    for k, v in ENV.items():
        clean_env.setenv(k, v)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", Spy)
    get_mail_sender().send("to@user.com", "邮箱验证", "<b>链接</b>")
    assert sent["from"] == "noreply@example.com"
    assert sent["to"] == ["to@user.com"]
    assert "Subject: =?utf-8?" in sent["raw"]  # 中文主题按 RFC2047 编码传输
    from email.header import decode_header
    enc = sent["raw"].split("Subject: ")[1].split("\n")[0]
    assert decode_header(enc)[0][0].decode("utf-8") == "邮箱验证"
    assert 'charset="utf-8"' in sent["raw"]
    import base64
    body_b64 = sent["raw"].split("\n\n", 1)[1].strip()
    assert base64.b64decode(body_b64).decode("utf-8") == "<b>链接</b>"
