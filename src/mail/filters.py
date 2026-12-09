"""Фильтры писем.

EmailFilter — набор опциональных условий. Все условия, заданные в фильтре,
должны выполняться одновременно (AND). Если фильтр пустой — проходят все письма.

Поддерживаемые условия:
  • только непрочитанные (unread_only)
  • дата: с определённой даты (since) и/или после определённой даты (after)
  • поиск по теме через регулярное выражение (subject_regex)
  • поиск по телу письма через регулярное выражение (body_regex)

Фильтр умеет:
  • build_imap_criteria() — собрать критерии для IMAP-запроса (FETCH/SEARCH),
    чтобы на стороне сервера отсеять лишнее (unread + date).
  • matches() — локальная проверка письма (в т.ч. regex, которые IMAP не умеет).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import List, Optional

from src.mail.message import EmailMessage


@dataclass
class EmailFilter:
    unread_only: bool = False
    since: Optional[datetime] = None  # письма с этой даты (включительно)
    after: Optional[datetime] = None  # письма строго после этой даты
    subject_regex: Optional[str] = None
    body_regex: Optional[str] = None

    # Кэшированные скомпилированные regex.
    _subject_re: Optional[re.Pattern] = field(default=None, init=False, repr=False)
    _body_re: Optional[re.Pattern] = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        if self.subject_regex is not None:
            self._subject_re = re.compile(self.subject_regex, re.IGNORECASE | re.DOTALL)
        if self.body_regex is not None:
            self._body_re = re.compile(self.body_regex, re.IGNORECASE | re.DOTALL)

    @property
    def is_empty(self) -> bool:
        return not (
            self.unread_only
            or self.since
            or self.after
            or self.subject_regex
            or self.body_regex
        )

    # ------------------------------------------------------------------
    # IMAP-критерии (серверная фильтрация)
    # ------------------------------------------------------------------
    def build_imap_criteria(self) -> List[str]:
        """Возвращает список критериев для imaplib.search.

        imaplib принимает аргументы в виде списка: ("UNSEEN", "SINCE", "01-Jan-2024").
        """
        criteria: List[str] = []
        if self.unread_only:
            criteria.append("UNSEEN")
        # IMAP SINCE фильтрует по дате MODIFIED (внутренней), а не по Date-заголовку.
        # Это приближённый фильтр — точную проверку даты делаем локально в matches().
        if self.since is not None:
            criteria += ["SINCE", self.since.strftime("%d-%b-%Y")]
        return criteria

    # ------------------------------------------------------------------
    # Локальная проверка письма
    # ------------------------------------------------------------------
    def matches(self, msg: EmailMessage) -> bool:
        if self.is_empty:
            return True

        if self.unread_only and msg.is_read:
            return False

        if self.since is not None:
            if msg.date is None or msg.date < self.since:
                return False

        if self.after is not None:
            if msg.date is None or msg.date <= self.after:
                return False

        if self._subject_re is not None and not self._subject_re.search(msg.subject):
            return False

        if self._body_re is not None and not self._body_re.search(msg.body):
            return False

        return True
