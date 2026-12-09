"""LLM-клиент для анализа писем (llama.cpp server, OpenAI-compatible API).

Повторяет паттерн LlamaClient из bots/document.py, но упрощён:
только текстовые запросы (без OCR/изображений).
"""

from __future__ import annotations

import json
import logging
from typing import Optional

import httpx

logger = logging.getLogger(__name__)


class MailLlmClient:
    """Клиент llama.cpp server для анализа текстов писем."""

    def __init__(self, server_url: str):
        self.server_url = server_url.rstrip("/")

    async def classify_email(self, subject: str, body: str) -> dict:
        """Классифицировать письмо и извлечь данные.

        Возвращает dict:
          {
            "type": "balance" | "maintenance" | "other",
            "summary": "краткое резюме",
            "servers": ["host1", "host2"],  # для maintenance
            "date_time": "23.12.2024, 05:00 МСК",  # для maintenance
            "duration": "2 часа",  # для maintenance
            "reason": "плановые работы",  # для maintenance
          }
        """
        system_prompt = """\
Ты — ассистент для анализа писем от хостинг-провайдера FirstVDS.
Определи тип письма и извлеки структурированные данные.

Типы писем:
1. "balance" — информация о необходимости пополнить баланс (слова: "пополните баланс", "баланс", "лицевой счёт", "оплата").
2. "maintenance" — предупреждение о технических работах (слова: "работы на сетевом оборудовании", "плановые работы", "отключение", "техработы", "оборудовании").
3. "other" — всё остальное (тикет, пароль, активация, сертификат и т.д.).

Верни ТОЛЬКО JSON без пояснений:
{
  "type": "balance" | "maintenance" | "other",
  "summary": "краткое резюме письма (1-2 предложения)",
  "servers": ["host1", "host2"],
  "date_time": "дата и время работ (если есть)",
  "duration": "длительность работ (если есть)",
  "reason": "причина/описание работ (если есть)"
}

Правила:
- "servers" заполнять ТОЛЬКО для type="maintenance" — список хостов/серверов, на которых будут работы.
- Если серверы не указаны явно — оставь пустой список.
- "date_time", "duration", "reason" заполнять ТОЛЬКО для type="maintenance".
- Для type="balance" и "other" поля "servers", "date_time", "duration", "reason" оставить пустыми строками/списками.
- Не выдумывай данные, которых нет в письме.
"""

        user_prompt = f"Тема: {subject}\n\nТекст письма:\n{body[:5000]}"

        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]

        content, _ = await self._completion(messages, response_format={"type": "json_object"})

        try:
            result = json.loads(content)
            # Нормализация
            result.setdefault("type", "other")
            result.setdefault("summary", "")
            result.setdefault("servers", [])
            result.setdefault("date_time", "")
            result.setdefault("duration", "")
            result.setdefault("reason", "")
            return result
        except json.JSONDecodeError:
            logger.warning("[llm] Не удалось распарсить JSON: %s", content[:200])
            return {
                "type": "other",
                "summary": f"Ошибка парсинга. Тема: {subject}",
                "servers": [],
                "date_time": "",
                "duration": "",
                "reason": "",
            }

    async def summarize(self, subject: str, body: str) -> str:
        """Кратко суммаризировать письмо (для type="other")."""
        system_prompt = """\
Ты — ассистент. Кратко суммаризируй письмо от хостинг-провайдера (1-3 предложения).
Отвечай ТОЛЬКО текстом, без JSON.
"""
        user_prompt = f"Тема: {subject}\n\nТекст:\n{body[:3000]}"
        messages = [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
        content, _ = await self._completion(messages)
        return content.strip()

    async def _completion(self, messages: list, response_format: Optional[dict] = None) -> tuple:
        """Вызвать /v1/chat/completions."""
        url = f"{self.server_url}/v1/chat/completions"
        payload = {
            "messages": messages,
            "temperature": 0.0,
        }
        if response_format:
            payload["response_format"] = response_format

        async with httpx.AsyncClient(timeout=120.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            data = resp.json()
            content = data["choices"][0]["message"]["content"]
            usage = data.get("usage")
        return content, usage
