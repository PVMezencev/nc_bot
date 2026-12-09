"""Отправка уведомлений в Nextcloud Talk.

Использует API Nextcloud Talk (не bot API, а обычный chat API).
"""

from __future__ import annotations

import logging

import httpx

logger = logging.getLogger(__name__)


class NextcloudNotifier:
    """Отправляет сообщения в Nextcloud Talk чат."""

    def __init__(self, nc_url: str, username: str, password: str, room_token: str):
        self.nc_url = nc_url.rstrip("/")
        self.username = username
        self.password = password
        self.room_token = room_token

    async def send(self, message: str, silent: bool = False) -> bool:
        """Отправить сообщение в чат."""
        url = f"{self.nc_url}/ocs/v2.php/apps/spreed/api/v1/chat/{self.room_token}"
        headers = {
            "OCS-APIRequest": "true",
            "Content-Type": "application/json",
            "Accept": "application/json",
        }
        payload = {
            "message": message,
            "actorType": "users",
            "actorId": self.username,
            "silent": silent,
        }

        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                resp = await client.post(
                    url,
                    json=payload,
                    headers=headers,
                    auth=(self.username, self.password),
                )
                if resp.status_code in (200, 201):
                    logger.info("[notify] Сообщение отправлено (%d символов)", len(message))
                    return True
                else:
                    logger.error(
                        "[notify] Ошибка отправки: %d %s",
                        resp.status_code, resp.text[:200],
                    )
                    return False
        except Exception as e:
            logger.error("[notify] Исключение при отправке: %s", e)
            return False
