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
import contextvars
import hmac
import inspect
import logging
import socket
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from fastmcp.server.middleware.middleware import Middleware

from mcp_tools.config import AppConfig, format_server_name, load_config, set_config
from mcp_tools.shared.interaction_log import (
    get_interaction_logger,
    init_interaction_logs,
)
from mcp_tools.tools import host_readonly
from mcp_tools.tools import remote_board as rb_tools

logger = logging.getLogger(__name__)

TOKEN_HEADER = b"x-mcp-token"
CLIENT_ID_HEADER = b"x-client-id"
GUI_PROBE_CLIENT_ID = "_gui_probe"
_GUI_PROBE_STATUS_TOOLS = frozenset({"tftp_control", "tunnel_control"})
_client_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "mcp_client_id", default="anonymous"
)


def _extract_client_id(raw: bytes | str | None) -> str:
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", errors="replace")
    val = (raw or "").strip()
    return val or "anonymous"


def _resolve_request_client_id() -> str:
    cid = _client_id_var.get()
    if cid != "anonymous":
        return cid
    try:
        from fastmcp.server.dependencies import get_http_headers

        headers = get_http_headers() or {}
        if isinstance(headers, dict):
            return _extract_client_id(headers.get("x-client-id"))
    except Exception:  # noqa: BLE001 - outside HTTP context
        pass
    return "anonymous"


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
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        headers = dict(scope.get("headers") or [])
        if self._token:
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

        client_id = _extract_client_id(headers.get(CLIENT_ID_HEADER))
        token = _client_id_var.set(client_id)
        try:
            await self._app(scope, receive, send)
        finally:
            _client_id_var.reset(token)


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
        tool_name = getattr(context.message, "name", "")
        raw_args = getattr(context.message, "arguments", None)
        args_dict = raw_args if isinstance(raw_args, dict) else {}
        client_id = _resolve_request_client_id()
        cid_hint = str(
            args_dict.get("connection_id")
            or args_dict.get("port")
            or args_dict.get("host")
            or ""
        )
        is_gui_probe = (
            client_id == GUI_PROBE_CLIENT_ID
            and tool_name in _GUI_PROBE_STATUS_TOOLS
            and args_dict == {"action": "status"}
        )
        if not is_gui_probe:
            logger.info("MCP tool call: client=%s tool=%s", client_id, tool_name)
        audit_logger = get_interaction_logger()
        try:
            result = await call_next(context)
            if not is_gui_probe:
                audit_logger.record_audit(
                    client_id, tool_name, args_dict, connection_id=cid_hint, status="ok"
                )
            return result
        except Exception as exc:
            if not is_gui_probe:
                audit_logger.record_audit(
                    client_id, tool_name, args_dict, connection_id=cid_hint, status="error"
                )
            hint = await self._param_hint(tool_name, exc)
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
        format_server_name(config.relay_name),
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
        init_interaction_logs(config.staging_dir)

        # Step 1: Register built-in tool sets.
        rb_tools.register(app)
        host_readonly.register(app)

        # Step 2: Discover user plugins.
        plugins = _discover_plugins(app, config)

        # Step 3: Optional outbound relay — exposes this server over the
        # public internet via a Cloudflare Worker (see relay_client.py).
        relay_task: asyncio.Task | None = None
        if config.relay_enabled and config.relay_worker_url:
            from mcp_tools.relay_client import run_relay_client

            relay_task = asyncio.create_task(run_relay_client(config))

        # Allow shutdown notification via the state dict.
        shutdown_event = asyncio.Event()

        yield {"shutdown_event": shutdown_event}

        # ---- shutdown ----
        if relay_task is not None:
            relay_task.cancel()
            try:
                await relay_task
            except asyncio.CancelledError:
                pass
            logger.info("Relay client stopped.")
        logger.info("Shutting down …")
        for mod in plugins or ():
            hook = getattr(mod, "shutdown", None)
            if callable(hook):
                try:
                    res = hook()
                    if inspect.isawaitable(res):
                        await res
                except Exception:
                    logger.warning(
                        "Plugin '%s' shutdown() failed",
                        getattr(mod, "__name__", mod),
                        exc_info=True,
                    )
        from mcp_tools.tools.remote_board.protocol import (
            disconnect_all_connections,
        )

        await disconnect_all_connections()
        logger.info("All board connections closed.")

    return lifespan


def _discover_plugins(app: FastMCP, config: AppConfig) -> list[object]:
    """Discover and register user plugins."""
    from mcp_tools.plugin import discover_user_plugins

    return discover_user_plugins(app, config.plugin_scan_path)


def _ensure_single_instance(port: int) -> None:
    """Reject a second server instance with a friendly error.

    单实例约定：一台电脑只运行一个服务（否则两个实例会抢同一个串口/端口）。
    uvicorn 随后会 bind 同一端口；这里提前探测，失败时给明确报错而非
    uvicorn 的裸 traceback。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            raise SystemExit(
                f"端口 {port} 已被占用——服务可能已在运行（单实例约定："
                "一台电脑只运行一个服务）。请先停止旧实例，"
                "或确认该端口未被其他程序占用。"
            ) from None


def main() -> None:
    """CLI entry point (``python -m mcp_tools.server``)."""
    from mcp_tools.shared.logger import configure

    configure()

    config = load_config()
    _ensure_single_instance(config.port)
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
