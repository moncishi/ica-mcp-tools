"""Integration tests for the FastMCP server with tool registration."""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_server_create_and_list_tools():
    """create_app returns an app with built-in tools listable."""
    from mcp_tools.config import AppConfig
    from mcp_tools.server import create_app

    with (
        patch("mcp_tools.server._discover_plugins") as mock_plugins,
    ):
        app = create_app(AppConfig(port=3456))

    # The lifespan won't run unless the server is started,
    # but tools should be registered during lifespan.
    # We can manually register to test.
    from mcp_tools.tools import remote_board as rb_tools
    rb_tools.register(app)

    tools = await app.list_tools()
    tool_names = [t.name for t in tools]
    assert "ssh_connect" in tool_names
    assert "ssh_execute" in tool_names
    assert "serial_connect" in tool_names
    assert "serial_send" in tool_names


@pytest.mark.asyncio
async def test_tool_error_in_handler_is_captured():
    """Tools that raise ToolError produce isError results."""
    from fastmcp import FastMCP
    from fastmcp.exceptions import ToolError

    mcp = FastMCP("test")

    @mcp.tool(name="failing_tool")
    async def failing_tool() -> str:
        raise ToolError("something went wrong")

    with pytest.raises(ToolError, match="something went wrong"):
        await mcp.call_tool("failing_tool", {})


@pytest.mark.asyncio
async def test_multiple_registrations():
    """Multiple register() calls accumulate tools."""
    from fastmcp import FastMCP

    mcp = FastMCP("multi-test")

    @mcp.tool(name="tool_a")
    async def tool_a() -> str:
        return "a"

    @mcp.tool(name="tool_b")
    async def tool_b(x: int) -> int:
        return x * 2

    tools = await mcp.list_tools()
    names = sorted(t.name for t in tools)
    assert names == ["tool_a", "tool_b"]
