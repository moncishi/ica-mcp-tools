"""FastMCP server entry-point with lifespan.

Startup sequence:
  1. Load configuration.
  2. Register built-in tool sets.
  3. Discover user plugins.
  4. Start accepting MCP connections.

Shutdown:
  - Disconnect all board connections.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastmcp import FastMCP

from mcp_tools.config import AppConfig, load_config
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

        # Step 1: Register built-in tool sets.
        rb_tools.register(app)

        # Step 2: Discover user plugins.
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
