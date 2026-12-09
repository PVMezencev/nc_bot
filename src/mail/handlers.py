"""Обработчики писем — логика обработки, зависящая от папки.

Каждая IMAP-папка из config.IMAP_FOLDERS может иметь своего обработчика
(FolderHandler). Обработчик получает письмо и решает, что с ним делать:
прочитать, отметить прочитанным, удалить, переместить и т.д.

Регистрация обработчиков:
  • register_handler("INBOX", MyHandler()) — явная, для конкретной папки.
  • Если для папки нет своего обработчика — используется DefaultHandler.

DefaultHandler — базовая реализация: логирует письмо и отмечает прочитанным.
LogOnlyHandler — только логирует, ничего не меняет.
"""

from __future__ import annotations

import logging
from typing import Dict, Optional

from src.mail.message import EmailMessage

logger = logging.getLogger(__name__)


class FolderHandler:
    """Базовый обработчик папки. Наследуйте и переопределяйте handle()."""

    def __init__(self, name: Optional[str] = None):
        self.name = name or self.__class__.__name__

    def handle(self, msg: EmailMessage, client) -> None:
        """Обрабатывает одно письмо.

        :param msg: письмо (EmailMessage).
        :param client: активный ImapClient — через него можно отметить
               письмо прочитанным, удалить или переместить (см. client.mark_read,
               client.delete_message, client.move_message).
        """
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover
        return f"<{self.__class__.__name__} {self.name!r}>"


class DefaultHandler(FolderHandler):
    """По умолчанию: логирует письмо и отмечает его прочитанным."""

    def handle(self, msg: EmailMessage, client) -> None:
        logger.info(
            "[email] %s | %s -> %s | %s",
            msg.folder, msg.from_addr, msg.subject, msg.date,
        )
        client.mark_read(msg)


class LogOnlyHandler(FolderHandler):
    """Только логирует письмо, ничего не меняет."""

    def handle(self, msg: EmailMessage, client) -> None:
        logger.info(
            "[email][log-only] %s | %s -> %s | %s",
            msg.folder, msg.from_addr, msg.subject, msg.date,
        )


# ---------------------------------------------------------------------------
# Реестр обработчиков по папкам
# ---------------------------------------------------------------------------
_HANDLERS: Dict[str, FolderHandler] = {}
_DEFAULT_HANDLER: FolderHandler = DefaultHandler()


def register_handler(folder: str, handler: FolderHandler) -> None:
    """Привязывает обработчик к конкретной папке."""
    _HANDLERS[folder] = handler


def set_default_handler(handler: FolderHandler) -> None:
    """Устанавливает обработчик по умолчанию (для папок без своего)."""
    global _DEFAULT_HANDLER
    _DEFAULT_HANDLER = handler


def get_handler(folder: str) -> FolderHandler:
    """Возвращает обработчик для папки, либо обработчик по умолчанию."""
    return _HANDLERS.get(folder, _DEFAULT_HANDLER)
