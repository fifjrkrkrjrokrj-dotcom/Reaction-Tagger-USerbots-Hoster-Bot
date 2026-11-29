#!/usr/bin/env python3
"""Create all MongoDB indexes and verify the Atlas connection.

Usage:
    python scripts/init_indexes.py

Requires the same .env / environment variables as the bot.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import ConfigError, Settings  # noqa: E402
from app.db.mongo import DatabaseUnavailable, MongoDatabase  # noqa: E402
from app.logging_setup import setup_logging  # noqa: E402


async def run() -> None:
    settings = Settings.from_env()
    setup_logging(settings.log_level)
    db = MongoDatabase(settings)
    try:
        await db.connect()
        await db.ensure_indexes()
        counts = await db.collection_counts()
        health = await db.health()
        print(f"Connected to {health.get('provider')} / {health.get('database')}")
        print(f"Host: {health.get('host')} ({health.get('latency_ms')} ms)")
        for name, count in sorted(counts.items()):
            print(f"  {name}: {count}")
        print("Indexes are ready.")
    finally:
        await db.close()


def main() -> None:
    try:
        asyncio.run(run())
    except ConfigError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        raise SystemExit(2)
    except DatabaseUnavailable as exc:
        print(f"Database error: {exc}", file=sys.stderr)
        raise SystemExit(3)


if __name__ == "__main__":
    main()
