"""FastMCP server entry-point with lifespan.

Startup sequence:
  1. Load configuration.
  2. Start background embedding-model load.
  3. Register built-in tool sets (remote board + knowledge base).
  4. Discover user plugins.
  5. Run the server.

Shutdown:
  - Disconnect all board connections.
  - Close the vector store.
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
        "mcp-tool-collection",
        lifespan=lifespan_factory(config),
    )

    return app


def lifespan_factory(config: AppConfig):
    """Build the lifespan context manager for the FastMCP server."""

    @asynccontextmanager
    async def lifespan(app: FastMCP) -> AsyncIterator[dict]:
        # ---- startup ----
        logger.info(
            "Starting MCP tool collection on port %d …", config.port
        )

        # Background embedding model load.
        embedding_task = asyncio.create_task(
            _load_embedding_model(config)
        )

        # Register built-in tool sets.
        rb_tools.register(app)
        kb_tools.register(app)

        # Discover user plugins.
        _discover_plugins(app, config)

        # Allow shutdown notification via the state dict.
        shutdown_event = asyncio.Event()

        yield {"shutdown_event": shutdown_event, "embedding_task": embedding_task}

        # ---- shutdown ----
        logger.info("Shutting down …")
        from mcp_tools.tools.remote_board.protocol import (
            disconnect_all_connections,
        )

        await disconnect_all_connections()
        logger.info("All board connections closed.")

    return lifespan


async def _load_embedding_model(config: AppConfig) -> None:
    """Load the embedding model in the background."""
    try:
        from mcp_tools.tools.knowledge_base.embedding import load_model

        await load_model(model_name=config.embedding.model)
    except Exception:
        logger.warning("Embedding model load failed — KB tools will return errors.")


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
