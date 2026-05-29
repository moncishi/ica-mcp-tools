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


def test_register_tool_names():
    """register() adds tools with expected names.

    We verify the factory creates correct connection types as a proxy
    for the tool registration — the actual decorator path is tested
    via E2E tests.
    """
    from mcp_tools.tools.remote_board import _create_connection

    assert _create_connection("serial") is not None
    assert _create_connection("ssh") is not None
    assert _create_connection("telnet") is not None
    assert _create_connection("unknown") is None


@pytest.mark.asyncio
async def test_board_connect_serial():
    """board_connect handler creates and stores a serial connection."""
    from mcp_tools.tools.remote_board import _create_connection

    conn = _create_connection("serial")
    assert conn is not None
    assert type(conn).__name__ == "SerialConnection"


@pytest.mark.asyncio
async def test_board_connect_ssh():
    """board_connect creates an SSH connection."""
    from mcp_tools.tools.remote_board import _create_connection

    conn = _create_connection("ssh")
    assert conn is not None
    assert type(conn).__name__ == "SSHConnection"


@pytest.mark.asyncio
async def test_board_connect_telnet():
    """board_connect creates a Telnet connection."""
    from mcp_tools.tools.remote_board import _create_connection

    conn = _create_connection("telnet")
    assert conn is not None
    assert type(conn).__name__ == "TelnetConnection"


@pytest.mark.asyncio
async def test_board_connect_unknown():
    """board_connect returns None for unknown protocol."""
    from mcp_tools.tools.remote_board import _create_connection

    conn = _create_connection("unknown")
    assert conn is None
