"""Gửi email văn bản thuần (đặt lại mật khẩu, chức năng #5).

`SmtpMailer` dùng `smtplib` của thư viện chuẩn trong `asyncio.to_thread` (STARTTLS, SSL hoặc
không mã hóa; đăng nhập khi có tên người dùng). `FileMailer` ghi `.eml` vào thư mục, chỉ để
thử ở máy local. Lỗi gửi chỉ được ghi log loại lỗi, không bao giờ địa chỉ người nhận hay nội
dung (chứa token đặt lại); `send` không ném lỗi để route trả lời giống nhau dù gửi được hay không.
"""

import asyncio
import logging
import re
import smtplib
import ssl
import uuid
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path
from typing import Protocol

from citeproof.core.settings import Settings

logger = logging.getLogger(__name__)


# Đúng một hộp thư dạng `cục-bộ@miền`: không khoảng trắng, CR/LF, dấu phẩy, chấm phẩy, ngoặc nhọn
# hay nháy (một chuỗi như `a@b.vn, c@d.vn` sẽ thành nhiều người nhận, CR/LF thành header mới).
_ADDRESS = re.compile(r"[^\s@,;<>\"']+@[^\s@,;<>\"']+")


def is_single_address(value: str) -> bool:
    return _ADDRESS.fullmatch(value) is not None


@dataclass(frozen=True)
class MailMessage:
    to: str
    subject: str
    text: str


class Mailer(Protocol):
    async def send(self, message: MailMessage) -> None: ...


def _build(message: MailMessage, sender: str) -> EmailMessage:
    built = EmailMessage()
    built["From"] = sender
    built["To"] = message.to
    built["Subject"] = message.subject
    built["Date"] = formatdate(localtime=False)
    built["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1].strip("> ") or None)
    built.set_content(message.text)
    return built


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        assert settings.smtp_host is not None and settings.mail_from is not None
        self._host = settings.smtp_host
        self._port = settings.smtp_port
        self._security = settings.smtp_security
        self._timeout = settings.smtp_timeout_seconds
        self._username = settings.smtp_username
        self._password = settings.smtp_password.get_secret_value() if settings.smtp_password else ""
        self._sender = settings.mail_from

    def _send_blocking(self, message: MailMessage) -> None:
        built = _build(message, self._sender)
        context = ssl.create_default_context()
        if self._security == "ssl":
            client: smtplib.SMTP = smtplib.SMTP_SSL(
                self._host, self._port, timeout=self._timeout, context=context
            )
        else:
            client = smtplib.SMTP(self._host, self._port, timeout=self._timeout)
        with client as smtp:
            if self._security == "starttls":
                smtp.starttls(context=context)
            if self._username:
                smtp.login(self._username, self._password)
            smtp.send_message(built, to_addrs=[message.to])

    async def send(self, message: MailMessage) -> None:
        if not is_single_address(message.to):
            logger.warning("mail_send_failed", extra={"error_type": "InvalidRecipient"})
            return
        try:
            await asyncio.to_thread(self._send_blocking, message)
        except Exception as exc:
            logger.warning("mail_send_failed", extra={"error_type": type(exc).__name__})


class FileMailer:
    """Ghi mỗi thư thành `<uuid>.eml` trong `directory` (chỉ dùng ở máy local)."""

    def __init__(self, directory: Path, *, sender: str) -> None:
        self._directory = directory
        self._sender = sender

    def _write(self, message: MailMessage) -> None:
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / f"{uuid.uuid4().hex}.eml"
        path.write_bytes(bytes(_build(message, self._sender)))

    async def send(self, message: MailMessage) -> None:
        if not is_single_address(message.to):
            logger.warning("mail_send_failed", extra={"error_type": "InvalidRecipient"})
            return
        try:
            await asyncio.to_thread(self._write, message)
        except Exception as exc:
            logger.warning("mail_send_failed", extra={"error_type": type(exc).__name__})


def make_mailer(settings: Settings) -> Mailer | None:
    """Mailer theo `mail_backend`; `none` → None (tắt quên mật khẩu qua email)."""
    if settings.mail_backend == "smtp":
        return SmtpMailer(settings)
    if settings.mail_backend == "file":
        return FileMailer(settings.mail_dir, sender=settings.mail_from or "no-reply@localhost")
    return None
