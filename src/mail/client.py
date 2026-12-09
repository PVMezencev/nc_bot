"""ImapClient — подключение к IMAP, чтение писем и действия над ними.

Клиент инкапсулирует imaplib: логин, выбор папки, поиск/чтение писем,
отметку прочитанным, удаление и перемещение.

Пример использования::

    client = ImapClient.from_config()
    with client:
        for msg in client.fetch("INBOX", EmailFilter(unread_only=True)):
            get_handler(msg.folder).handle(msg, client)
"""

from __future__ import annotations

import base64
import imaplib
import logging
import re
import time
from dataclasses import dataclass
from functools import wraps
from typing import Iterator, List, Optional

from src.mail.filters import EmailFilter
from src.mail.message import EmailMessage, _load_stdlib_email

# stdlib email загружаем явно (см. message._load_stdlib_email), чтобы модуль
# не зависел от наличия файла email.py в cwd (заслоняет стандартный пакет).
_email = _load_stdlib_email()
from src.mail.message import EmailMessage

logger = logging.getLogger(__name__)


class FolderNotFoundError(Exception):
    """Папка IMAP не найдена (например, при перемещении в несуществующую папку)."""


class ImapConnectionError(Exception):
    """Ошибка соединения с IMAP-сервером (оборв связи, timeout и т.д.)."""


def retry_on_connection_error(max_retries: int = 3, delay: float = 1.0):
    """Декоратор: повторить операцию при ошибках соединения.

    :param max_retries: максимальное число попыток (включая первую).
    :param delay: задержка между попытками в секундах (растёт экспоненциально).
    """
    def decorator(func):
        @wraps(func)
        def wrapper(*args, **kwargs):
            last_error = None
            for attempt in range(1, max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except (imaplib.IMAP4.error, ConnectionError, OSError, ImapConnectionError) as e:
                    last_error = e
                    if attempt < max_retries:
                        wait = delay * (2 ** (attempt - 1))
                        logger.warning(
                            "[email] %s: попытка %d/%d не удалась (%s), повтор через %.1fс",
                            func.__name__, attempt, max_retries, str(e)[:80], wait,
                        )
                        time.sleep(wait)
                    else:
                        logger.error(
                            "[email] %s: все %d попыток исчерпаны: %s",
                            func.__name__, max_retries, e,
                        )
            raise ImapConnectionError(f"{func.__name__}: {last_error}") from last_error
        return wrapper
    return decorator


@dataclass
class ImapConfig:
    host: str
    port: int
    login: str
    password: str
    use_tls: bool = True
    folders: List[str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.folders is None:
            self.folders = []

    @classmethod
    def from_config(cls) -> "ImapConfig":
        """Собирает конфигурацию из модуля config (см. config.IMAP_*)."""
        import config
        return cls(
            host=config.IMAP_HOST,
            port=config.IMAP_PORT,
            login=config.IMAP_LOGIN,
            password=config.IMAP_PASSWORD,
            use_tls=config.IMAP_USE_TLS,
            folders=list(config.IMAP_FOLDERS),
        )


class ImapClient:
    """Клиент IMAP. Поддерживает контекстный менеджер (with) для авто-logout."""

    def __init__(self, cfg: ImapConfig):
        self.cfg = cfg
        self._conn: Optional[imaplib.IMAP4] = None

    # ------------------------------------------------------------------
    # Коннект / логин
    # ------------------------------------------------------------------
    @classmethod
    def from_config(cls) -> "ImapClient":
        return cls(ImapConfig.from_config())

    def connect(self) -> "ImapClient":
        if self._conn is not None:
            return self
        if self.cfg.use_tls:
            conn = imaplib.IMAP4_SSL(self.cfg.host, self.cfg.port)
        else:
            conn = imaplib.IMAP4(self.cfg.host, self.cfg.port)
        conn.login(self.cfg.login, self.cfg.password)
        # Включаем поддержку Unicode-имён папок (RFC 5172).
        # Без этого imaplib не может закодировать кириллические имена (например, "Хостинг").
        try:
            conn._simple_command("SET", 'UTF8=ON')
            status, _ = conn._get_response()
            if status != "OK":
                logger.warning("[email] SET UTF8=ON не поддерживается: %s", status)
        except Exception as e:  # noqa: BLE001 — не критично, если сервер не поддерживает
            logger.debug("[email] SET UTF8=ON: %s", e)
        self._conn = conn
        logger.info(
            "[email] Подключено к %s:%s (tls=%s) как %s",
            self.cfg.host, self.cfg.port, self.cfg.use_tls, self.cfg.login,
        )
        return self

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.logout()
            except Exception as e:  # noqa: BLE001 — logout может упасть, если уже закрыто
                logger.debug("[email] logout: %s", e)
            self._conn = None

    def __enter__(self) -> "ImapClient":
        return self.connect()

    def __exit__(self, exc_type, exc, tb) -> None:
        self.close()

    @property
    def conn(self) -> imaplib.IMAP4:
        if self._conn is None:
            raise RuntimeError("Клиент не подключён. Вызовите connect() или используйте 'with'.")
        return self._conn

    # ------------------------------------------------------------------
    # Папки
    # ------------------------------------------------------------------
    @staticmethod
    def _decode_folder_name(name: str) -> str:
        """Декодирует имя папки Яндекса (RFC 2047 + UTF-16BE/KOI8-R)."""
        if not name.startswith('&'):
            return name
        blocks = re.findall(r'&([^&]+)-', name)
        if not blocks:
            return name
        raw_bytes = b''
        for block in blocks:
            b64 = block + '=' * (4 - len(block) % 4)
            try:
                raw_bytes += base64.b64decode(b64)
            except Exception:
                pass
        # Пробуем UTF-16BE (чётное кол-во байтов)
        if len(raw_bytes) % 2 == 0:
            try:
                return raw_bytes.decode('utf-16-be')
            except Exception:
                pass
        # Пробуем KOI8-R
        try:
            if len(raw_bytes) % 2 != 0:
                raw_bytes = raw_bytes[:-1]
            return raw_bytes.decode('koi8-r')
        except Exception:
            pass
        return name

    def list_folders(self) -> List[str]:
        """Список всех папок на сервере (декодированные имена)."""
        status, data = self.conn.list()
        if status != "OK":
            raise ConnectionError(f"Не удалось получить список папок: {status}")
        folders = []
        for line in data:
            if isinstance(line, bytes):
                line = line.decode("utf-8", errors="replace")
            # Формат: '(\HasNoChildren) "|" "INBOX"' или '(\Marked) "|" &BB0EMA-'
            # Имя папки — всё после последнего пробела (или в кавычках)
            match = re.search(r'"([^"]+)"\s*$', line)
            if match:
                folder = match.group(1)
            else:
                folder = line.rsplit(' ', 1)[-1].strip('"')
            folders.append(self._decode_folder_name(folder))
        return folders

    def _get_raw_folder_name(self, folder: str) -> str:
        """Возвращает сырое (закодированное) имя папки для IMAP-команд.

        Если папка закодирована (например, Яндекc), возвращает кодированное имя.
        Иначе возвращает原名.
        """
        # Получаем список всех папок и ищем совпадение по декодированному имени
        status, data = self.conn.list()
        if status != "OK":
            return folder
        for line in data:
            if isinstance(line, bytes):
                line = line.decode("utf-8", errors="replace")
            match = re.search(r'"([^"]+)"\s*$', line)
            if match:
                raw_name = match.group(1)
                decoded = self._decode_folder_name(raw_name)
                if decoded == folder:
                    return raw_name
        return folder

    @retry_on_connection_error(max_retries=3, delay=1.0)
    def select_folder(self, folder: str, readonly: bool = False) -> None:
        """Выбирает папку. Если папки нет — FolderNotFoundError.

        :param folder: имя папки (декодированное, например "Хостинг").
        """
        # Получаем сырое имя папки (если она закодирована)
        raw_folder = self._get_raw_folder_name(folder)
        # imaplib.select() не поддерживает UTF8=ACCEPT напрямую, поэтому
        # используем _simple_command для отправки SELECT с модификатором.
        try:
            if readonly:
                self.conn._simple_command("SELECT", f'UTF8=ACCEPT {raw_folder} (READONLY)')
            else:
                self.conn._simple_command("SELECT", f'UTF8=ACCEPT {raw_folder}')
            status, data = self.conn._get_response()
        except Exception as e:  # noqa: BLE001 — если UTF8=ACCEPT не поддерживается
            logger.debug("[email] SELECT с UTF8=ACCEPT не удался: %s, пробуем обычный", e)
            status, _ = self.conn.select(raw_folder, readonly=readonly)
        if status != "OK":
            raise FolderNotFoundError(f"Папка не найдена или недоступна: {folder!r}")

    def folder_exists(self, folder: str) -> bool:
        try:
            self.select_folder(folder, readonly=True)
            return True
        except FolderNotFoundError:
            return False

    # ------------------------------------------------------------------
    # Чтение писем
    # ------------------------------------------------------------------
    def fetch(
        self,
        folder: str,
        flt: Optional[EmailFilter] = None,
        limit: Optional[int] = None,
        readonly: bool = False,
    ) -> Iterator[EmailMessage]:
        """Читает письма из папки, применяя фильтр.

        :param folder: имя папки (INBOX, Sent, ...).
        :param flt: опциональный EmailFilter.
        :param limit: максимум писем (None — все).
        :param readonly: если True, папка открывается в режиме чтения
               (письма НЕ будут отмечены как прочитанные).
        :yield: EmailMessage.
        """
        flt = flt or EmailFilter()
        self.select_folder(folder, readonly=readonly)

        uids = self._search_uids(flt)
        # Берём последние N писем (с конца списка), а не первые
        if limit is not None:
            uids = uids[-limit:]

        for uid in uids:
            msg = self._fetch_by_uid(folder, uid)
            if msg is None:
                continue
            # Локальная фильтрация (regex + точная дата).
            if not flt.matches(msg):
                continue
            yield msg

    def _parse_uids(self, data) -> List[int]:
        """Разбирает ответ SEARCH в список UID (int)."""
        if not data:
            return []
        first = data[0]
        if isinstance(first, bytes):
            first = first.decode("utf-8", errors="replace")
        return [int(x) for x in first.split() if x]

    @retry_on_connection_error(max_retries=3, delay=1.0)
    def _search_uids(self, flt: EmailFilter) -> List[int]:
        """Выполняет SEARCH и возвращает список UID."""
        criteria = flt.build_imap_criteria()
        if criteria:
            # Не используем "UTF-8" в критериях — Яндекc не поддерживает CHARSET
            status, data = self.conn.uid("SEARCH", *criteria)
        else:
            status, data = self.conn.uid("SEARCH", "ALL")
        if status != "OK":
            raise ConnectionError(f"SEARCH не удался: {status}")
        return self._parse_uids(data)

    @retry_on_connection_error(max_retries=3, delay=1.0)
    def _fetch_by_uid(self, folder: str, uid: int) -> Optional[EmailMessage]:
        status, data = self.conn.uid(
            "FETCH", str(uid), "(RFC822 FLAGS)"
        )
        if status != "OK" or not data:
            logger.warning("[email] FETCH uid=%s не удался: %s", uid, status)
            return None
        # imaplib возвращает data как список/кортеж, где data[0] — кортеж
        # (flags_str, raw_bytes) для одного письма. Ищем элемент с байтами.
        item = data[0]
        if not isinstance(item, (tuple, list)) or len(item) < 2:
            logger.warning("[email] Неожиданный формат FETCH uid=%s", uid)
            return None
        flags_str, raw_bytes = item[0], item[1]
        if not raw_bytes:
            return None
        raw = _email.message_from_bytes(raw_bytes)
        msg = EmailMessage(uid=uid, folder=folder, raw=raw)
        # FLAGS приходят отдельно — подставим их для парсинга is_read.
        # Формат строки: b'(10 FETCH (FLAGS (\\Seen \\Flagged) RFC822 {50}))'
        if isinstance(flags_str, bytes):
            flags_str = flags_str.decode("utf-8", errors="replace")
        m = re.search(r"FLAGS\s*\(([^)]*)\)", flags_str)
        if m:
            msg.has_flags = set(m.group(1).split())
            msg.is_read = "\\Seen" in msg.has_flags
        return msg

    # ------------------------------------------------------------------
    # Действия над письмами
    # ------------------------------------------------------------------
    def mark_read(self, msg: EmailMessage) -> None:
        """Отмечает письмо прочитанным (флаг \\Seen)."""
        self._set_flags(msg, "+FLAGS", "\\Seen")

    def mark_unread(self, msg: EmailMessage) -> None:
        """Снимает флаг прочитанности."""
        self._set_flags(msg, "-FLAGS", "\\Seen")

    def add_flag(self, msg: EmailMessage, flag: str) -> None:
        self._set_flags(msg, "+FLAGS", flag)

    def remove_flag(self, msg: EmailMessage, flag: str) -> None:
        self._set_flags(msg, "-FLAGS", flag)

    @retry_on_connection_error(max_retries=3, delay=1.0)
    def _set_flags(self, msg: EmailMessage, op: str, flag: str) -> None:
        status, _ = self.conn.uid(op, str(msg.uid), f'({flag})')
        if status != "OK":
            raise ConnectionError(f"Не удалось изменить флаги uid={msg.uid}: {status}")

    def delete_message(self, msg: EmailMessage) -> None:
        """Отмечает письмо удалённым (\\Deleted). Удаление физически
        произойдёт при CLOSE папки (imaplib делает это при logout/select)."""
        self._set_flags(msg, "+FLAGS", "\\Deleted")

    def move_message(self, msg: EmailMessage, dest_folder: str) -> None:
        """Перемещает письмо в другую папку.

        Если целевой папки нет — FolderNotFoundError (без изменений).
        Использует UID MOVE (RFC 6852); если сервер не поддерживает —
        копируем в цель и помечаем исходное удалённым.
        """
        if not self.folder_exists(dest_folder):
            raise FolderNotFoundError(f"Папка для перемещения не найдена: {dest_folder!r}")

        current_folder = msg.folder
        # Убедимся, что выбран исходный папка (UID MOVE работает в текущей).
        self.select_folder(current_folder)
        status, _ = self.conn.uid("MOVE", str(msg.uid), dest_folder)
        if status != "OK":
            # Fallback: COPY + \Deleted + expunge.
            self._copy_and_delete(msg, dest_folder)
        else:
            logger.info("[email] uid=%s перемещено в %s", msg.uid, dest_folder)

    @retry_on_connection_error(max_retries=3, delay=1.0)
    def _copy_and_delete(self, msg: EmailMessage, dest_folder: str) -> None:
        status, _ = self.conn.uid("COPY", str(msg.uid), dest_folder)
        if status != "OK":
            raise ConnectionError(f"COPY uid={msg.uid} -> {dest_folder!r} не удался: {status}")
        self._set_flags(msg, "+FLAGS", "\\Deleted")
        self.conn.expunge()
        logger.info("[email] uid=%s скопировано в %s и удалено из исходной", msg.uid, dest_folder)
