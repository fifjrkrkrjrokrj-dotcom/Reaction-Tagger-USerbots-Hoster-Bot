"""Optional HTTP health endpoint for Railway / other platforms.

The bot works without it (Railway worker services do not need a port).  When
``PORT`` or ``HEALTH_PORT`` is set, ``/healthz`` and ``/readyz`` are served so a
platform health check can verify the process and MongoDB connection.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from aiohttp import web

from app.db.mongo import MongoDatabase

logger = logging.getLogger(__name__)


class HealthServer:
    def __init__(self, db: MongoDatabase, *, port: Optional[int] = None) -> None:
        self._db = db
        raw_port = port or os.getenv("HEALTH_PORT") or os.getenv("PORT")
        try:
            self._port = int(raw_port) if raw_port else None
        except ValueError:
            self._port = None
        self._runner: Optional[web.AppRunner] = None
        self._site: Optional[web.TCPSite] = None

    @property
    def enabled(self) -> bool:
        return self._port is not None

    async def start(self) -> None:
        if not self.enabled:
            return
        app = web.Application()
        app.router.add_get("/", self._root)
        app.router.add_get("/healthz", self._healthz)
        app.router.add_get("/readyz", self._readyz)
        app.router.add_get("/metrics", self._metrics)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        self._site = web.TCPSite(self._runner, "0.0.0.0", self._port)
        await self._site.start()
        logger.info("health endpoint listening on 0.0.0.0:%s", self._port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            self._site = None

    async def _root(self, request: web.Request) -> web.Response:
        return web.json_response(
            {
                "service": "telegram-reaction-manager",
                "status": "running",
                "health": "/healthz",
                "ready": "/readyz",
            }
        )

    async def _healthz(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok"})

    async def _readyz(self, request: web.Request) -> web.Response:
        health = await self._db.health()
        status = 200 if health.get("connected") else 503
        return web.json_response(health, status=status)

    async def _metrics(self, request: web.Request) -> web.Response:
        health = await self._db.health()
        counts = await self._db.collection_counts()
        lines = [
            "# HELP reaction_manager_db_up MongoDB connectivity (1 = connected).",
            "# TYPE reaction_manager_db_up gauge",
            f"reaction_manager_db_up {1 if health.get('connected') else 0}",
            "# HELP reaction_manager_accounts Number of stored accounts.",
            "# TYPE reaction_manager_accounts gauge",
            f"reaction_manager_accounts {counts.get('accounts', 0)}",
            "# HELP reaction_manager_groups Number of stored groups.",
            "# TYPE reaction_manager_groups gauge",
            f"reaction_manager_groups {counts.get('groups', 0)}",
            "# HELP reaction_manager_sessions Number of encrypted sessions.",
            "# TYPE reaction_manager_sessions gauge",
            f"reaction_manager_sessions {counts.get('sessions', 0)}",
        ]
        return web.Response(text="\n".join(lines) + "\n", content_type="text/plain")
