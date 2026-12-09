"""fetch_mail.py — основная точка входа в приложение чтения писем.

Подключается к IMAP (данные из config.py), читает письма из заданных папок,
применяет фильтры и передаёт каждое письмо обработчику (логика зависит от папки).

Поддерживаются два типа обработчиков:
  • синхронные (FolderHandler.handle) — как раньше;
  • асинхронные (FirstVdsHandler) — для LLM/Flagman/Nextcloud.

Запуск:
    python fetch_mail.py                 # обработать все папки из config.IMAP_FOLDERS
    python fetch_mail.py --folder Хостинг  # только одну папку
    python fetch_mail.py --unread        # только непрочитанные
    python fetch_mail.py --limit 20      # максимум писем на папку (последние N)
    python fetch_mail.py --no-mark-read  # не отмечать письма прочитанными
    python fetch_mail.py --dry-run       # только показать письма, ничего не менять

Пример — прочитать 20 последних непрочитанных из папки Хостинг:
    python fetch_mail.py --folder Хостинг --unread --limit 20 --no-mark-read
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from typing import Optional

import config  # noqa: F401  (импорт для загрузки .env и наличия IMAP_*)

from src.mail.client import ImapClient, ImapConnectionError
from src.mail.filters import EmailFilter
from src.mail.handlers import (
    get_handler,
    LogOnlyHandler,
    set_default_handler,
)
from src.mail.firstvds import FirstVdsHandler
from src.mail.llm import MailLlmClient
from src.mail.notify import NextcloudNotifier
from src.mail.flagman import FlagmanClient

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("email")


# ---------------------------------------------------------------------------
# Настройка асинхронного обработчика FirstVDS
# ---------------------------------------------------------------------------
def _build_firstvds_handler() -> FirstVdsHandler:
    """Создать асинхронный обработчик FirstVDS."""
    llm = MailLlmClient(config.LLAMA_SERVER_URL)
    notifier = NextcloudNotifier(
        nc_url=config.NEXTCLOUD_URL,
        username=config.NEXTCLOUD_API_USER,
        password=config.NEXTCLOUD_API_PASSWORD,
        room_token=config.FIRSTVDS_CHAT_ROOM,
    )
    flagman = FlagmanClient(config.FLAGMAN_API_URL)
    return FirstVdsHandler(llm=llm, notifier=notifier, flagman=flagman)


# Глобальный асинхронный обработчик (создаётся один раз)
_firstvds_handler: Optional[FirstVdsHandler] = None


def get_firstvds_handler() -> FirstVdsHandler:
    global _firstvds_handler
    if _firstvds_handler is None:
        _firstvds_handler = _build_firstvds_handler()
    return _firstvds_handler


# ---------------------------------------------------------------------------
# Обработка папки
# ---------------------------------------------------------------------------
def process_folder(
    client: ImapClient,
    folder: str,
    flt: EmailFilter,
    limit: Optional[int],
    dry_run: bool,
    readonly: bool = False,
    use_firstvds: bool = False,
) -> int:
    """Обрабатывает одну папку. Возвращает число обработанных писем."""
    count = 0
    logger.info("=== Папка %s ===", folder)
    try:
        for msg in client.fetch(folder, flt, limit=limit, readonly=readonly):
            count += 1
            logger.info(
                "  [%s] uid=%s | %s -> %s | %s",
                msg.folder, msg.uid, msg.from_addr, msg.subject, msg.date,
            )
            if dry_run:
                continue

            if use_firstvds:
                # Асинхронная обработка через FirstVdsHandler
                try:
                    asyncio.run(_process_with_firstvds(msg))
                except Exception as e:  # noqa: BLE001
                    logger.error("Ошибка обработки uid=%s: %s", msg.uid, e)
            else:
                # Синхронная обработка через FolderHandler
                handler = get_handler(folder)
                try:
                    handler.handle(msg, client)
                except Exception as e:  # noqa: BLE001
                    logger.error("Ошибка обработки uid=%s в %s: %s", msg.uid, folder, e)
    except ImapConnectionError as e:
        logger.error("Ошибка соединения с IMAP при чтении папки %s: %s", folder, e)
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка чтения папки %s: %s", folder, e)
    return count


async def _process_with_firstvds(msg) -> None:
    """Асинхронная обработка письма через FirstVdsHandler."""
    handler = get_firstvds_handler()
    if await handler.matches(msg):
        await handler.handle(msg)
    else:
        logger.debug("[firstvds] uid=%s не подходит под фильтр", msg.uid)


def main(argv: Optional[list] = None) -> int:
    parser = argparse.ArgumentParser(description="Чтение писем из IMAP (см. config.py)")
    parser.add_argument("--folder", help="обрабатывать только одну папку")
    parser.add_argument("--unread", action="store_true", help="только непрочитанные")
    parser.add_argument("--since", help="с даты (YYYY-MM-DD), включительно")
    parser.add_argument("--after", help="строго после даты (YYYY-MM-DD)")
    parser.add_argument("--subject", help="регулярное выражение для поиска по теме")
    parser.add_argument("--body", help="регулярное выражение для поиска по телу")
    parser.add_argument("--limit", type=int, default=None, help="максимум писем на папку (последние N)")
    parser.add_argument("--no-mark-read", action="store_true",
                        help="не отмечать письма прочитанными (только логировать)")
    parser.add_argument("--dry-run", action="store_true",
                        help="только показать письма, ничего не менять")
    parser.add_argument("--firstvds", action="store_true",
                        help="использовать асинхронный обработчик FirstVDS (LLM + Flagman + Nextcloud)")
    args = parser.parse_args(argv)

    # --no-mark-read: обработчик по умолчанию не меняет флаги письма.
    if args.no_mark_read:
        set_default_handler(LogOnlyHandler())

    # Если папка не задана — берём все из config.
    folders = [args.folder] if args.folder else list(config.IMAP_FOLDERS)
    if not folders:
        logger.error("Не заданы папки (config.IMAP_FOLDERS пуст и --folder не указан).")
        return 1

    flt = EmailFilter(
        unread_only=args.unread,
        since=_parse_date(args.since) if args.since else None,
        after=_parse_date(args.after) if args.after else None,
        subject_regex=args.subject,
        body_regex=args.body,
    )

    client = ImapClient.from_config()
    total = 0
    try:
        with client:
            for folder in folders:
                readonly = args.no_mark_read or args.dry_run
                total += process_folder(
                    client, folder, flt, args.limit, args.dry_run,
                    readonly=readonly, use_firstvds=args.firstvds,
                )
    except Exception as e:  # noqa: BLE001
        logger.error("Ошибка подключения/работы с IMAP: %s", e)
        return 1

    logger.info("Готово. Обработано писем: %d", total)
    return 0


def _parse_date(value: str) -> datetime:
    """Разбирает дату в формате YYYY-MM-DD (или YYYY-MM-DD HH:MM:SS)."""
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    raise SystemExit(f"Не удалось разобрать дату: {value!r} (ожидается YYYY-MM-DD)")


if __name__ == "__main__":
    sys.exit(main())
