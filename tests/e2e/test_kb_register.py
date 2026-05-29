"""Tests for KB tool registration with real FastMCP."""

from __future__ import annotations

from unittest.mock import patch

import pytest


@pytest.mark.asyncio
async def test_kb_register_tools():
    """KB register creates tools with correct names."""
    from fastmcp import FastMCP
    from mcp_tools.tools.knowledge_base import register

    mcp = FastMCP("kb-test")
    register(mcp)

    tools = await mcp.list_tools()
    names = [t.name for t in tools]
    assert "kb_search" in names
    assert "kb_build_index" in names
    assert "kb_list_files" in names
    assert "kb_read_file" in names
    assert "kb_append_file" in names


@pytest.mark.asyncio
async def test_kb_tools_have_descriptions():
    """KB tools have non-empty descriptions."""
    from fastmcp import FastMCP
    from mcp_tools.tools.knowledge_base import register

    mcp = FastMCP("kb-desc-test")
    register(mcp)

    tools = await mcp.list_tools()
    for t in tools:
        assert t.description, f"Tool {t.name} has no description"
