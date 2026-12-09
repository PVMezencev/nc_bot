"""email — работа с IMAP: подключение, чтение писем, фильтры, действия над письмами."""

from src.mail.client import ImapClient, ImapConfig
from src.mail.message import EmailMessage
from src.mail.filters import EmailFilter
from src.mail.handlers import (
    FolderHandler,
    DefaultHandler,
    LogOnlyHandler,
    get_handler,
    register_handler,
)

__all__ = [
    "ImapClient",
    "ImapConfig",
    "EmailMessage",
    "EmailFilter",
    "FolderHandler",
    "DefaultHandler",
    "LogOnlyHandler",
    "get_handler",
    "register_handler",
]
