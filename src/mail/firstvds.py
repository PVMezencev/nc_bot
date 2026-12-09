"""FirstVDS email handler — обработка писем от notify@firstvds.ru.

Логика:
1. Фильтр: только от notify@firstvds.ru, тема содержит "Ticket" или "Пополните баланс".
2. Классификация через LLM:
   - "balance" → отправить уведомление о пополнении баланса в чат.
   - "maintenance" → извлечь серверы, получить список сервисов с Flagman,
     составить сообщение и отправить в чат.
   - "other" → краткая суммаризация → отправить в чат.
"""

from __future__ import annotations

import logging
import re
from typing import Dict, List, Optional

from src.mail.flagman import FlagmanClient, ServerInfo
from src.mail.llm import MailLlmClient
from src.mail.notify import NextcloudNotifier
from src.mail.message import EmailMessage

logger = logging.getLogger(__name__)

# Фильтр: отправитель и тема
SENDER_PATTERN = re.compile(r"notify@firstvds\.ru", re.IGNORECASE)
SUBJECT_PATTERN = re.compile(r"(Ticket|Пополните баланс)", re.IGNORECASE)


class FirstVdsHandler:
    """Обработчик писем от FirstVDS."""

    def __init__(
        self,
        llm: MailLlmClient,
        notifier: NextcloudNotifier,
        flagman: Optional[FlagmanClient] = None,
    ):
        self.llm = llm
        self.notifier = notifier
        self.flagman = flagman or FlagmanClient()
        # Кэш карты серверов (загружается один раз)
        self._server_map: Optional[Dict[str, ServerInfo]] = None

    async def matches(self, msg: EmailMessage) -> bool:
        """Проверить, подходит ли письмо под фильтр."""
        if not SENDER_PATTERN.search(msg.from_addr):
            return False
        if not SUBJECT_PATTERN.search(msg.subject):
            return False
        return True

    async def handle(self, msg: EmailMessage) -> None:
        """Обработать письмо."""
        # Классификация
        try:
            result = await self.llm.classify_email(msg.subject, msg.body)
        except Exception as e:
            logger.error("[firstvds] Ошибка LLM-классификации: %s", e)
            return

        email_type = result.get("type", "other")
        summary = result.get("summary", "")
        logger.info(
            "[firstvds] uid=%s type=%s summary=%s",
            msg.uid, email_type, summary[:80],
        )

        if email_type == "balance":
            await self._handle_balance(msg, result)
        elif email_type == "maintenance":
            await self._handle_maintenance(msg, result)
        else:
            await self._handle_other(msg, result)

    async def _handle_balance(self, msg: EmailMessage, result: dict) -> None:
        """Обработать письмо о пополнении баланса."""
        message = (
            f"⚠️ **FirstVDS: Пополнение баланса**\n\n"
            f"{result.get('summary', '')}\n\n"
            f"_Тема: {msg.subject}_"
        )
        success = await self.notifier.send(message)
        if not success:
            logger.error("[firstvds] uid=%s не удалось отправить сообщение о балансе", msg.uid)

    async def _handle_maintenance(self, msg: EmailMessage, result: dict) -> None:
        """Обработать письмо о технических работах."""
        servers: List[str] = result.get("servers", [])
        date_time = result.get("date_time", "")
        duration = result.get("duration", "")
        reason = result.get("reason", "")

        # Если LLM не извлекла серверы, попробуем извлечь сами
        if not servers:
            servers = self._extract_servers_from_text(msg.body)

        # Получить карту серверов (один раз)
        if self._server_map is None:
            try:
                self._server_map = await self.flagman.get_server_map()
            except Exception as e:
                logger.error("[firstvds] Ошибка загрузки Flagman: %s", e)
                self._server_map = {}

        # Составить сообщение
        lines = ["🔧 **FirstVDS: Технические работы**\n"]
        if date_time:
            lines.append(f"**Когда:** {date_time}")
        if duration:
            lines.append(f"**Длительность:** {duration}")
        if reason:
            lines.append(f"**Причина:** {reason}")

        if servers:
            lines.append("\n**Затронутые серверы:**")
            for server in servers:
                # Найти сервер в карте
                server_info = self._find_server(server)
                if server_info:
                    domain_count = len(server_info.domain_names)
                    lines.append(f"\n• `{server}` ({domain_count} сервисов):")
                    # Показать первые 10 доменов
                    for d in server_info.domain_names[:10]:
                        lines.append(f"  - {d}")
                    if domain_count > 10:
                        lines.append(f"  - ... и ещё {domain_count - 10}")
                else:
                    lines.append(f"\n• `{server}` (не найден в Flagman)")
        else:
            lines.append("\n_Серверы не указаны в письме._")

        lines.append(f"\n_Тема: {msg.subject}_")
        message = "\n".join(lines)
        success = await self.notifier.send(message)
        if not success:
            logger.error("[firstvds] uid=%s не удалось отправить сообщение о техработах", msg.uid)

    async def _handle_other(self, msg: EmailMessage, result: dict) -> None:
        """Обработать прочие письма (суммаризация)."""
        # Попробуем получить более детальную суммаризацию
        try:
            summary = await self.llm.summarize(msg.subject, msg.body)
        except Exception as e:
            logger.warning("[firstvds] uid=%s ошибка суммаризации: %s, использую fallback", msg.uid, e)
            summary = result.get("summary", "")

        message = (
            f"📧 **FirstVDS**\n\n"
            f"{summary}\n\n"
            f"_Тема: {msg.subject}_"
        )
        success = await self.notifier.send(message)
        if not success:
            logger.error("[firstvds] uid=%s не удалось отправить сообщение (other)", msg.uid)

    def _extract_servers_from_text(self, text: str) -> List[str]:
        """Извлечь имена серверов из текста письма (regex fallback)."""
        # Ищем паттерны вида xxx.srv.uchi.pro или IP-адреса
        hosts = re.findall(r"[\w.-]+\.srv\.uchi\.pro", text)
        # Убираем дубликаты, сохраняя порядок
        seen = set()
        result = []
        for h in hosts:
            if h not in seen:
                seen.add(h)
                result.append(h)
        return result

    def _find_server(self, server: str) -> Optional[ServerInfo]:
        """Найти сервер в карте (по точному совпадению или частичному)."""
        if not self._server_map:
            return None
        # Точное совпадение
        if server in self._server_map:
            return self._server_map[server]
        # Частичное совпадение (сервер может быть указан без доменной части)
        for host, info in self._server_map.items():
            if server in host or host in server:
                return info
        return None
