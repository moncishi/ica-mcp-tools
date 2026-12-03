"""Tests for remote board tool registration with real FastMCP."""

from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_rb_register_tools():
    """Remote board register creates tools with correct names."""
    from fastmcp import FastMCP
    from mcp_tools.tools.remote_board import register

    mcp = FastMCP("rb-test")
    register(mcp)

    tools = await mcp.list_tools()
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
