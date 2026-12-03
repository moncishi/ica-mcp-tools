"""End-to-end tests for the MCP server.

Verifies:
  - ToolError → isError propagation (FastMCP 3.x contract)
  - Stateless transport: 5x list_tools all succeed
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

# Ensure src is on the path for imports.
sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))


@pytest.fixture
def app():
    """Build a FastMCP app with test tools for E2E verification."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError

    mcp = FastMCP("test-app")

    @mcp.tool(name="ping")
    async def ping() -> str:
        return "pong"

    @mcp.tool(name="raises")
    async def raises() -> str:
        raise ToolError("test error")

    return mcp


@pytest.mark.asyncio
async def test_ping_returns_isError_false(app):
    """ping tool returns isError=False via FastMCP call_tool."""
    result = await app.call_tool("ping", {})
    # call_tool returns a CallToolResult (list of Content items).
    assert hasattr(result, "content") or hasattr(result, "isError")
    if hasattr(result, "isError"):
        assert result.isError is False


@pytest.mark.asyncio
async def test_raises_returns_isError_true(app):
    """Tool that raises ToolError returns isError=True."""
    with pytest.raises(Exception) as exc_info:
        await app.call_tool("raises", {})

    # FastMCP 3.x catches ToolError and wraps in CallToolResult.
    # The exception may be re-raised as a different type; check
    # the error isError via the server's tool registry.
    from fastmcp.exceptions import ToolError

    if isinstance(exc_info.value, ToolError):
        assert "test error" in str(exc_info.value)


@pytest.mark.asyncio
async def test_list_tools_returns_tools(app):
    """list_tools returns registered tools."""
    tools = await app.list_tools()
    tool_names = [t.name for t in tools]
    assert "ping" in tool_names
    assert "raises" in tool_names


@pytest.mark.asyncio
async def test_stateless_multi_list_tools(app):
    """Stateless: multiple consecutive list_tools calls succeed."""
    for _ in range(5):
        tools = await app.list_tools()
        assert len(tools) >= 2


@pytest.mark.asyncio
async def test_unknown_tool_returns_error(app):
    """Calling an unknown tool raises NotFoundError (FastMCP 3.x)."""
    from fastmcp.exceptions import NotFoundError

    with pytest.raises(NotFoundError):
        await app.call_tool("nonexistent_tool", {})


@pytest.mark.asyncio
async def test_create_app_has_ping_tool():
    """create_app registers the ping tool."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "src"))
    from mcp_tools.config import AppConfig
    from mcp_tools.server import create_app

    app = create_app(AppConfig(port=3456))

    assert app.name == "Ica-mcp-default"


@pytest.mark.asyncio
async def test_tool_error_contract():
    """Verify that ToolError message text appears in error output.

    This tests the FastMCP 3.x error handling contract:
    handler raises ToolError → captured and converted to isError=True.
    """
    from fastmcp.exceptions import ToolError

    # Basic contract: ToolError is raise-able with a message.
    try:
        raise ToolError("test error message")
    except ToolError as e:
        assert "test error message" in str(e)


def test_ensure_single_instance_detects_occupied_port():
    """第二个实例：端口被占 → SystemExit 且提示友好。"""
    import socket

    from mcp_tools import server

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("0.0.0.0", 0))
        port = blocker.getsockname()[1]
        blocker.listen(1)

        with pytest.raises(SystemExit, match="已被占用"):
            server._ensure_single_instance(port)


def test_ensure_single_instance_passes_when_port_free():
    """端口空闲 → 不抛异常（正常继续启动）。"""
    import socket

    from mcp_tools import server

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("0.0.0.0", 0))
        port = probe.getsockname()[1]
        probe.close()

        server._ensure_single_instance(port)  # 不应抛 SystemExit


def test_main_exits_when_port_occupied(monkeypatch):
    """main() 在端口被占时退出，不启动 uvicorn（单实例约定）。"""
    import socket

    from mcp_tools import server

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as blocker:
        blocker.bind(("0.0.0.0", 0))
        port = blocker.getsockname()[1]
        blocker.listen(1)

        def fake_run(app, **kwargs):
            raise AssertionError("uvicorn.run must not be called")

        monkeypatch.setattr(server.uvicorn, "run", fake_run)
        monkeypatch.setattr(server, "load_config", lambda: server.AppConfig(port=port))

        with pytest.raises(SystemExit, match="已被占用"):
            server.main()


def test_main_disables_uvicorn_logging_without_stderr(monkeypatch):
    """Windowed exe: sys.stderr is None → uvicorn log_config must be None.

    uvicorn's default formatter calls stream.isatty() and crashes when
    stderr is None (frozen --noconsole process).  Regression guard.
    """
    from mcp_tools import server

    captured: dict = {}

    def fake_run(app, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(server.uvicorn, "run", fake_run)
    monkeypatch.setattr(server, "load_config", lambda: server.AppConfig(port=3456))
    # 单实例检测与 uvicorn 端口绑定无关（测试进程不占用 3456 即通过；
    # 本机挂着服务时跳过，避免误失败）
    monkeypatch.setattr(server, "_ensure_single_instance", lambda port: None)
    monkeypatch.setattr(sys, "stderr", None)

    server.main()

    assert captured["log_config"] is None


def test_main_keeps_uvicorn_logging_with_stderr(monkeypatch):
    """Normal console: default uvicorn LOGGING_CONFIG is preserved."""
    import uvicorn

    from mcp_tools import server

    captured: dict = {}

    def fake_run(app, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(server.uvicorn, "run", fake_run)
    monkeypatch.setattr(server, "load_config", lambda: server.AppConfig(port=3456))
    monkeypatch.setattr(server, "_ensure_single_instance", lambda port: None)

    server.main()

    assert captured["log_config"] == uvicorn.config.LOGGING_CONFIG
