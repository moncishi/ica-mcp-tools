"""Tests for remote board MCP tool registration."""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mcp_tools.tools.remote_board.protocol import (
    ConnectionConfig,
    ExecuteResult,
    TransferResult,
    save_connection,
    disconnect_all_connections,
)


@pytest.fixture
def mock_mcp():
    """Create a FastMCP-like mock for tool registration."""
    mcp = MagicMock()
    # Make the tool decorator work: when called with kwargs,
    # it should return a decorator that registers the function.
    def tool_decorator(**kwargs):
        def decorator(fn):
            mcp._registered_tools = getattr(mcp, "_registered_tools", [])
            mcp._registered_tools.append((kwargs, fn))
            return fn
        return decorator
    mcp.tool = tool_decorator
    return mcp


def test_register_tool_count():
    """register() adds SSH, relay, and Serial tools."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register

    mcp = FastMCP("rb-test")
    register(mcp)

    import asyncio
    tools = asyncio.run(mcp.list_tools())
    names = sorted(t.name for t in tools)
    assert names == [
        "host_status",
        "serial_connect",
        "serial_disconnect",
        "serial_execute",
        "serial_expect_send",
        "serial_read",
        "serial_send",
        "serial_set_baud",
        "serial_status",
        "ssh_connect",
        "ssh_disconnect",
        "ssh_download",
        "ssh_execute",
        "ssh_relay_upload",
        "ssh_shell_close",
        "ssh_shell_exec",
        "ssh_shell_open",
        "ssh_shell_send",
        "ssh_upload",
    ]
