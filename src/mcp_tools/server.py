"""FastMCP server entry-point with lifespan.

Startup sequence:
  1. Load configuration.
  2. Register built-in tool sets.
  3. Discover user plugins.
  4. Start accepting MCP connections (ASGI + token middleware).

Shutdown:
  - Disconnect all board connections.
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware.middleware import Middleware

from mcp_tools.config import AppConfig, load_config, set_config
from mcp_tools.tools import remote_board as rb_tools

logger = logging.getLogger(__name__)

TOKEN_HEADER = b"x-mcp-token"


class _ErrorOnlyAccessFilter(logging.Filter):
    """uvicorn access-log filter: drop 2xx/3xx lines, keep failures.

    uvicorn emits access records as ``'%s - "%s %s HTTP/%s" %d'`` with the
    status code as the last positional arg.  Records that do not match that
    shape are kept, so a format change degrades to noisy rather than silent.
    """

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        if not isinstance(args, tuple) or not args:
            return True
        status = args[-1]
        if not isinstance(status, int):
            return True
        return status >= 400


class TokenAuthMiddleware:
    """ASGI middleware requiring ``X-MCP-Token`` on every HTTP request.

    An empty *token* disables the check (debug mode).  Lifespan scopes are
    always passed through so uvicorn can start/stop the underlying app.
    """

    def __init__(self, app: Any, token: str) -> None:
        self._app = app
        self._token = token or ""

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http" or not self._token:
            await self._app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        provided = headers.get(TOKEN_HEADER, b"").decode("utf-8", errors="replace")
        if not hmac.compare_digest(provided, self._token):
            await send(
                {
                    "type": "http.response.start",
                    "status": 401,
                    "headers": [(b"content-type", b"application/json")],
                }
            )
            await send(
                {
                    "type": "http.response.body",
                    "body": b'{"error":"unauthorized"}',
                }
            )
            return

        await self._app(scope, receive, send)


class ParamHintsMiddleware(Middleware):
    """Append the tool's parameter list to validation errors.

    A guessed parameter name (``baud``, ``remote_path``) yields a long
    pydantic dump but no list of what the tool actually accepts.  With the
    list appended, an agent self-corrects in one step instead of three.
    Applies to every tool, including plugin-registered ones, so external
    docs going stale no longer matters.
    """

    _MARKERS = ("validation error", "unexpected keyword", "missing required")

    def __init__(self, server: FastMCP) -> None:
        self._server = server

    async def on_call_tool(self, context, call_next):
        try:
            return await call_next(context)
        except Exception as exc:
            hint = await self._param_hint(getattr(context.message, "name", ""), exc)
            if not hint:
                raise
            raise ToolError(f"{exc}{hint}") from exc

    async def _param_hint(self, name: str, exc: Exception) -> str:
        if not any(marker in str(exc).lower() for marker in self._MARKERS):
            return ""
        tool = await self._server.get_tool(name) if name else None
        if tool is None:
            return ""
        schema = getattr(tool, "parameters", None) or {}
        props = schema.get("properties") if isinstance(schema, dict) else None
        if not isinstance(props, dict) or not props:
            return ""
        required = set(schema.get("required") or [])
        params = ", ".join(f"{p}{'*' if p in required else ''}" for p in props)
        return f"\nAvailable params for {name} (* = required): {params}"


def create_app(config: AppConfig | None = None) -> FastMCP:
    """Factory that returns a fully-configured FastMCP instance."""
    if config is None:
        config = load_config()

    set_config(config)

    app = FastMCP(
        "ica-mcp-tools",
        lifespan=lifespan_factory(config),
    )
    app.add_middleware(ParamHintsMiddleware(app))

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

    asgi_app = app.http_app(transport="streamable-http", stateless_http=True)
    protected = TokenAuthMiddleware(asgi_app, config.token)

    logger.info(
        "Server listening on 0.0.0.0:%d (token auth: %s)",
        config.port,
        "enabled" if config.token else "disabled",
    )
    # Successful requests (the GUI polls every 2s) would otherwise log a line
    # each.  Attached before uvicorn.run(): dictConfig replaces handlers but
    # leaves existing logger filters alone.
    access_logger = logging.getLogger("uvicorn.access")
    if not any(isinstance(f, _ErrorOnlyAccessFilter) for f in access_logger.filters):
        access_logger.addFilter(_ErrorOnlyAccessFilter())
    uvicorn.run(
        protected,
        host="0.0.0.0",
        port=config.port,
        log_level="info",
        # Frozen windowed exe: sys.stderr is None and uvicorn's formatter
        # crashes on stream.isatty().  Skip its logging setup entirely.
        log_config=None if sys.stderr is None else uvicorn.config.LOGGING_CONFIG,
    )


if __name__ == "__main__":
    main()
