"""Модель письма (EmailMessage) — обёртка над raw-байтами IMAP-сообщения.

Письмо хранит уже разобранные заголовки и тело, чтобы обработчикам не приходилось
каждый раз парсить сообщение заново.
"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


def _load_stdlib_email():
    """Загружает стандартный пакет email напрямую из его файла.

    Исторически в корне проекта был файл email.py (точка входа), который
    заслонял stdlib-пакет email при импорте из cwd. Сейчас точка входа —
    fetch_mail.py, но явная загрузка stdlib email по пути стандартной
    библиотеки оставлена: это делает модуль нечувствительным к любому файлу
    email.py в cwd (например, если его снова создадут).
    """
    if "email" in sys.modules:
        mod = sys.modules["email"]
        if getattr(mod, "__path__", None) is not None:  # это stdlib-пакет, а не email.py
            return mod

    import os
    import sysconfig
    for base in sysconfig.get_paths().values():
        if not base:
            continue
        init = os.path.join(base, "email", "__init__.py")
        if os.path.isfile(init):
            pkg_dir = os.path.dirname(init)
            spec = importlib.util.spec_from_file_location(
                "email", init, submodule_search_locations=[pkg_dir]
            )
            mod = importlib.util.module_from_spec(spec)
            sys.modules["email"] = mod
            spec.loader.exec_module(mod)
            return mod
    raise ImportError("Не удалось найти стандартный пакет email")


_email = _load_stdlib_email()
_email_header = importlib.import_module("email.header")
_email_utils = importlib.import_module("email.utils")
from email.message import Message as _EmailMessage  # noqa: E402


def _decode_header(value: Optional[str]) -> str:
    """Кодирует RFC2047-заголовок (=?utf-8?B?...?=) в читаемую строку."""
    if not value:
        return ""
    parts = _email_header.decode_header(value)
    out = []
    for text, charset in parts:
        if isinstance(text, bytes):
            try:
                out.append(text.decode(charset or "utf-8", errors="replace"))
            except (LookupError, UnicodeDecodeError):
                out.append(text.decode("utf-8", errors="replace"))
        else:
            out.append(text)
    return "".join(out)


def _decode_body(part: _EmailMessage) -> str:
    """Достаёт текст из части письма, учитывая charset и content-transfer-encoding."""
    payload = part.get_payload(decode=True)
    if payload is None:
        return ""
    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except (LookupError, UnicodeDecodeError):
        return payload.decode("utf-8", errors="replace")


@dataclass
class EmailMessage:
    """Одно письмо, прочитанное из IMAP."""

    uid: int
    folder: str
    raw: _EmailMessage  # оригинальный email.message.Message
    number: Optional[int] = None  # sequence number (если известен)

    # Разобранные поля (заполняются в __post_init__).
    subject: str = ""
    from_addr: str = ""
    to_addrs: list = field(default_factory=list)
    date: Optional[datetime] = None
    body_text: str = ""
    body_html: str = ""
    attachments: list = field(default_factory=list)  # list[(filename, bytes)]
    is_read: bool = False
    has_flags: set = field(default_factory=set)

    def __post_init__(self) -> None:
        self.subject = _decode_header(self.raw.get("Subject"))
        self.from_addr = _decode_header(self.raw.get("From"))
        self.to_addrs = [
            a for a in _email_utils.getaddresses(self.raw.get_all("To", []))
        ]
        # getaddresses возвращает (name, addr); оставляем только адреса.
        self.to_addrs = [addr for _name, addr in self.to_addrs]
        self._parse_date()
        self._parse_body()
        self._parse_flags()

    def _parse_date(self) -> None:
        raw_date = self.raw.get("Date")
        if not raw_date:
            return
        parsed = _email_utils.parsedate_to_datetime(raw_date)
        if parsed is not None:
            # Приводим к наивной дате в UTC, чтобы сравнивать с фильтром было просто.
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            self.date = parsed

    def _parse_body(self) -> None:
        for part in self.raw.walk():
            if part.is_multipart():
                continue
            ctype = part.get_content_type()
            disposition = str(part.get("Content-Disposition", ""))
            filename = part.get_filename()
            if filename:
                filename = _decode_header(filename)
            if "attachment" in disposition or (filename and ctype != "text/plain"):
                payload = part.get_payload(decode=True) or b""
                self.attachments.append((filename or "attachment", payload))
                continue
            if ctype == "text/plain":
                self.body_text += _decode_body(part)
            elif ctype == "text/html":
                self.body_html += _decode_body(part)

    def _parse_flags(self) -> None:
        # IMAP-флаги приходят в raw['FLAGS'] как строка "(\\Seen \\Flagged ...)".
        flags = self.raw.get("FLAGS")
        if flags:
            self.has_flags = set(flags.strip("()").split())
        self.is_read = "\\Seen" in self.has_flags

    @property
    def body(self) -> str:
        """Текст письма: plain, либо html, если plain пуст."""
        return self.body_text or self.body_html

    def __repr__(self) -> str:  # pragma: no cover - отладка
        return (
            f"<EmailMessage uid={self.uid} folder={self.folder!r} "
            f"date={self.date} subject={self.subject!r}>"
        )
