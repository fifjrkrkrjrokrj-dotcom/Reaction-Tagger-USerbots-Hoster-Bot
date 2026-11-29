"""Logging setup with secret scrubbing enabled for every handler."""

from __future__ import annotations

import logging
import sys

from app.core.redact import SensitiveDataFilter


def setup_logging(level: str = "INFO") -> None:
    numeric = getattr(logging, str(level).upper(), logging.INFO)
    root = logging.getLogger()
    root.setLevel(numeric)

    handler = logging.StreamHandler(sys.stdout)
    handler.setLevel(numeric)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    handler.addFilter(SensitiveDataFilter())
    root.handlers.clear()
    root.addHandler(handler)

    # These libraries are extremely chatty and can include request details.
    for noisy in (
        "telethon",
        "aiogram",
        "motor",
        "pymongo",
        "asyncio",
        "urllib3",
    ):
        logging.getLogger(noisy).setLevel(max(numeric, logging.WARNING))
