"""Tests for remote board tool registration with real FastMCP."""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_rb_register_tools():
    """Remote board register creates tools with correct names."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register

    mcp = FastMCP("rb-test")
    register(mcp)

    tools = await mcp.list_tools()
    names = [t.name for t in tools]
    assert "board_connect" in names
    assert "board_disconnect" in names
    assert "board_execute" in names
    assert "board_upload" in names
    assert "board_download" in names
