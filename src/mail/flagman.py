"""Flagman API — получение списка серверов и сервисов (доменов).

Один запрос getDomains возвращает ВСЕ домены с привязкой к хостам.
Это позволяет построить карту "сервер -> список сервисов" без дополнительных запросов.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import httpx

logger = logging.getLogger(__name__)


@dataclass
class Domain:
    domain: str
    host: str
    ip: str
    cms: str = ""


@dataclass
class ServerInfo:
    """Сервер (хост) и список сервисов (доменов) на нём."""
    host: str
    domains: List[Domain] = field(default_factory=list)

    @property
    def domain_names(self) -> List[str]:
        return [d.domain for d in self.domains]


class FlagmanClient:
    """Клиент Flagman API (JSON-RPC)."""

    def __init__(self, url: str = "https://flagman.uchi.red/api/v2"):
        self.url = url.rstrip("/")

    async def get_domains(self) -> List[Domain]:
        """Получить все домены."""
        payload = {"jsonrpc": "2.0", "id": 0, "method": "getDomains", "params": []}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(
                self.url,
                json=payload,
                headers={"Content-Type": "text/plain"},
            )
            resp.raise_for_status()
            data = resp.json()
        if "error" in data:
            raise Exception(f"Flagman API error: {data['error']}")
        domains_raw = data.get("result", {}).get("domains", [])
        return [
            Domain(
                domain=d.get("domain", ""),
                host=d.get("host", ""),
                ip=d.get("ip", ""),
                cms=d.get("cms", ""),
            )
            for d in domains_raw
        ]

    async def get_server_map(self) -> Dict[str, ServerInfo]:
        """Построить карту сервер -> список сервисов.

        Возвращает dict: {host: ServerInfo}.
        Вызывается ОДИН раз и кэшируется на время обработки.
        """
        domains = await self.get_domains()
        server_map: Dict[str, ServerInfo] = {}
        for d in domains:
            if d.host not in server_map:
                server_map[d.host] = ServerInfo(host=d.host)
            server_map[d.host].domains.append(d)
        logger.info(
            "[flagman] Загружено доменов: %d, серверов: %d",
            len(domains), len(server_map),
        )
        return server_map
