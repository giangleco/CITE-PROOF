"""Gửi email (đặt lại mật khẩu, chức năng #5): SMTP và file .eml cho máy local."""

import email
import email.policy
import logging
import smtplib
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import ValidationError

from citeproof.core.settings import Settings
from citeproof.integrations.mail import FileMailer, MailMessage, SmtpMailer, make_mailer
from tests.pilot import PILOT_REQUIRED

MESSAGE = MailMessage(
    to="nguoi.dung@b.vn",
    subject="Đặt lại mật khẩu CiteProof",
    text="Mở liên kết sau để đặt lại mật khẩu: https://citeproof.example.org/password/reset?token=x",
)


def _mail_settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "mail_backend": "smtp",
        "mail_from": "CiteProof <no-reply@citeproof.example.org>",
        "smtp_host": "smtp.example.org",
        **overrides,
    }
    return Settings(_env_file=None, **values)


async def test_file_mailer_writes_eml(tmp_path: Path) -> None:
    await FileMailer(tmp_path / "mail", sender="no-reply@local").send(MESSAGE)
    [path] = list((tmp_path / "mail").glob("*.eml"))
    parsed = email.message_from_bytes(path.read_bytes(), policy=email.policy.default)
    assert parsed["To"] == MESSAGE.to
    assert parsed["Subject"] == MESSAGE.subject
    assert parsed["From"] == "no-reply@local"
    body = parsed.get_body(preferencelist=("plain",))
    assert body is not None and MESSAGE.text in body.get_content()


class _FakeSmtp:
    instances: ClassVar[list["_FakeSmtp"]] = []

    def __init__(self, host: str, port: int, timeout: float, **_: Any) -> None:
        self.host, self.port, self.timeout = host, port, timeout
        self.calls: list[str] = []
        self.sent: list[Any] = []
        _FakeSmtp.instances.append(self)

    def __enter__(self) -> "_FakeSmtp":
        return self

    def __exit__(self, *_: object) -> None:
        self.calls.append("quit")

    def starttls(self, **_: Any) -> None:
        self.calls.append("starttls")

    def login(self, user: str, password: str) -> None:
        self.calls.append(f"login:{user}:{password}")

    def send_message(self, message: Any, **_: Any) -> None:
        self.calls.append("send")
        self.sent.append(message)


@pytest.fixture
def fake_smtp(monkeypatch: pytest.MonkeyPatch) -> type[_FakeSmtp]:
    _FakeSmtp.instances = []
    monkeypatch.setattr(smtplib, "SMTP", _FakeSmtp)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSmtp)
    return _FakeSmtp


async def test_smtp_starttls_login_send(fake_smtp: type[_FakeSmtp]) -> None:
    settings = _mail_settings(smtp_username="mailer", smtp_password="s3cret", smtp_port=2525)
    await SmtpMailer(settings).send(MESSAGE)
    [smtp] = fake_smtp.instances
    assert (smtp.host, smtp.port, smtp.timeout) == ("smtp.example.org", 2525, 10.0)
    assert smtp.calls == ["starttls", "login:mailer:s3cret", "send", "quit"]
    sent = smtp.sent[0]
    assert sent["To"] == MESSAGE.to and sent["From"] == settings.mail_from


async def test_smtp_without_username_does_not_login(fake_smtp: type[_FakeSmtp]) -> None:
    await SmtpMailer(_mail_settings(smtp_security="none")).send(MESSAGE)
    assert fake_smtp.instances[0].calls == ["send", "quit"]


async def test_smtp_ssl_uses_smtp_ssl(monkeypatch: pytest.MonkeyPatch) -> None:
    used: list[str] = []

    class _Plain(_FakeSmtp):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            used.append("SMTP")
            super().__init__(*args, **kwargs)

    class _Ssl(_FakeSmtp):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            used.append("SMTP_SSL")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr(smtplib, "SMTP", _Plain)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _Ssl)
    await SmtpMailer(_mail_settings(smtp_security="ssl", smtp_port=465)).send(MESSAGE)
    assert used == ["SMTP_SSL"]


async def test_smtp_failure_is_logged_without_address(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    class _Broken(_FakeSmtp):
        def send_message(self, message: Any, **_: Any) -> None:
            raise smtplib.SMTPRecipientsRefused({MESSAGE.to: (550, b"no")})

    monkeypatch.setattr(smtplib, "SMTP", _Broken)
    with caplog.at_level(logging.WARNING):
        await SmtpMailer(_mail_settings()).send(MESSAGE)
    assert any(getattr(r, "error_type", None) == "SMTPRecipientsRefused" for r in caplog.records)
    assert MESSAGE.to not in caplog.text


def test_smtp_backend_requires_host_and_from() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_SMTP_HOST"):
        _mail_settings(smtp_host=None)
    with pytest.raises(ValidationError, match="CITEPROOF_MAIL_FROM"):
        _mail_settings(mail_from=None)


def test_pilot_rejects_file_mail_backend() -> None:
    with pytest.raises(ValidationError, match="CITEPROOF_MAIL_BACKEND"):
        Settings(_env_file=None, env="pilot", mail_backend="file", **PILOT_REQUIRED)


def test_make_mailer_by_backend(tmp_path: Path) -> None:
    assert make_mailer(Settings(_env_file=None)) is None
    file_settings = Settings(_env_file=None, mail_backend="file", mail_dir=tmp_path)
    assert isinstance(make_mailer(file_settings), FileMailer)
    assert isinstance(make_mailer(_mail_settings()), SmtpMailer)


def test_public_url_prefers_base_url_then_domain() -> None:
    assert (
        Settings(
            _env_file=None, public_base_url="https://cp.example.org/", domain="x.org"
        ).public_url()
        == "https://cp.example.org"
    )
    assert Settings(_env_file=None, domain="citeproof.example.org").public_url() == (
        "https://citeproof.example.org"
    )
    assert Settings(_env_file=None).public_url() == "http://localhost:8000"


@pytest.mark.parametrize(
    "address", ["a@b.vn, nan-nhan@x.vn", "a@b.vn\r\nBcc: x@y.vn", "Tên <a@b.vn>", ""]
)
async def test_mailers_refuse_anything_but_one_plain_address(
    fake_smtp: type[_FakeSmtp], tmp_path: Path, address: str
) -> None:
    message = MailMessage(to=address, subject="s", text="t")
    await SmtpMailer(_mail_settings()).send(message)
    await FileMailer(tmp_path / "mail", sender="no-reply@local").send(message)
    assert all(not smtp.sent for smtp in fake_smtp.instances)
    assert not list((tmp_path / "mail").glob("*.eml")) if (tmp_path / "mail").exists() else True


async def test_smtp_sends_to_exactly_the_one_recipient(fake_smtp: type[_FakeSmtp]) -> None:
    calls: list[Any] = []

    class _Recording(_FakeSmtp):
        def send_message(self, message: Any, from_addr: Any = None, to_addrs: Any = None) -> None:
            calls.append(to_addrs)
            super().send_message(message)

    smtplib.SMTP = _Recording  # type: ignore[misc]
    await SmtpMailer(_mail_settings()).send(MESSAGE)
    assert calls == [[MESSAGE.to]]
