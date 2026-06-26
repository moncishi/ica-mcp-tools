"""Tests for KB tool registration with real FastMCP."""

from __future__ import annotations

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
    assert "kb_ingest" in names
    assert "kb_query" in names
    assert "kb_list_collections" in names
    assert "kb_delete_collection" in names
    assert "kb_add_files" in names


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


@pytest.mark.asyncio
async def test_kb_exactly_seven_tools():
    """KB register creates exactly 7 tools."""
    from fastmcp import FastMCP
    from mcp_tools.tools.knowledge_base import register

    mcp = FastMCP("kb-count-test")
    register(mcp)

    tools = await mcp.list_tools()
    assert len(tools) == 7
