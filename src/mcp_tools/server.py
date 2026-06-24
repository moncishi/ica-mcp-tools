"""FastMCP server entry-point with lifespan.

Startup sequence:
  1. Load configuration.
  2. Load embedding model (blocking).
  3. Auto-ingest configured directories (blocking).
  4. Register built-in tool sets.
  5. Discover user plugins.
  6. Start accepting MCP connections.

Shutdown:
  - Disconnect all board connections.
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import AsyncIterator

from fastmcp import FastMCP

from mcp_tools.config import AppConfig, load_config
from mcp_tools.tools import knowledge_base as kb_tools
from mcp_tools.tools import remote_board as rb_tools

logger = logging.getLogger(__name__)


def create_app(config: AppConfig | None = None) -> FastMCP:
    """Factory that returns a fully-configured FastMCP instance."""
    if config is None:
        config = load_config()

    app = FastMCP(
        "ica-mcp-tools",
        lifespan=lifespan_factory(config),
    )

    return app


def lifespan_factory(config: AppConfig):
    """Build the lifespan context manager for the FastMCP server."""

    @asynccontextmanager
    async def lifespan(app: FastMCP) -> AsyncIterator[dict]:
        # ---- startup (blocking, before accepting connections) ----
        logger.info("Starting MCP tool collection on port %d …", config.port)

        # Step 0: Set vectorstore path (before any KB operations).
        kb_tools.set_persist_dir(config.vectorstore_dir)

        # Step 1: Load embedding model.
        await _load_embedding_model(config)

        # Step 2: Auto-ingest configured directories.
        if config.auto_ingest_dirs:
            await _auto_ingest(config)
            logger.info("Auto-ingest complete. Starting MCP server.")

        # Step 3: Register built-in tool sets.
        rb_tools.register(app)
        kb_tools.register(app)

        # Step 4: Discover user plugins.
        _discover_plugins(app, config)

        # Allow shutdown notification via the state dict.
        shutdown_event = asyncio.Event()

        yield {"shutdown_event": shutdown_event}

        # ---- shutdown ----
        logger.info("Shutting down …")
        from mcp_tools.tools.remote_board.protocol import (
            disconnect_all_connections,
        )

        await disconnect_all_connections()
        logger.info("All board connections closed.")

    return lifespan


async def _load_embedding_model(config: AppConfig) -> None:
    """Load the embedding model (blocking until ready)."""
    try:
        from mcp_tools.tools.knowledge_base.embedding import load_model

        await load_model(
            api_key=config.embedding.api_key,
            model=config.embedding.model,
        )
    except Exception:
        logger.warning("Embedding model load failed — KB tools will return errors.")


async def _auto_ingest(config: AppConfig) -> None:
    """Ingest all directories listed in auto_ingest_dirs."""
    from mcp_tools.tools.knowledge_base import _do_ingest

    for dir_path in config.auto_ingest_dirs:
        logger.info("Auto-ingesting: %s", dir_path)
        try:
            result = await _do_ingest(dir_path, collection="auto", file_types=None)
            logger.info("Auto-ingest result: %s", result)
        except Exception:
            logger.exception("Auto-ingest failed for %s", dir_path)


def _discover_plugins(app: FastMCP, config: AppConfig) -> None:
    """Discover and register user plugins."""
    from mcp_tools.plugin import discover_user_plugins

    discover_user_plugins(app, config.plugin_scan_path)


def main() -> None:
    """CLI entry point (``python -m mcp_tools.server``)."""
    from mcp_tools.shared.logger import configure

    configure()

    config = load_config()
    app = create_app(config)

    logger.info(
        "Server listening on 0.0.0.0:%d (stateless_http=True)", config.port
    )
    app.run(
        transport="streamable-http",
        host="0.0.0.0",
        port=config.port,
        stateless_http=True,
        show_banner=False,
    )


if __name__ == "__main__":
    main()
