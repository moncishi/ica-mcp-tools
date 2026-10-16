"""Unified logging configuration."""

from __future__ import annotations

import logging
import sys

_FORMAT = "[%(asctime)s] [%(levelname)s] [%(name)s] %(message)s"
_DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def get_logger(name: str | None = None) -> logging.Logger:
    """Return a logger with the given *name* (or root)."""
    logger = logging.getLogger(name)
    if not logger.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(_FORMAT, _DATE_FORMAT))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    return logger


def configure(level: int = logging.INFO) -> None:
    """Set the root logger level (call once at startup)."""
    root = logging.getLogger()
    root.setLevel(level)
    if not root.handlers:
        handler = logging.StreamHandler(sys.stderr)
        handler.setFormatter(logging.Formatter(_FORMAT, _DATE_FORMAT))
        root.addHandler(handler)
    # The stateless transport logs "Terminating session: None" at INFO after
    # *every* request — success-path noise.  That module logs nothing else at
    # INFO, so only warnings and above from it survive.
    logging.getLogger("mcp.server.streamable_http").setLevel(logging.WARNING)
