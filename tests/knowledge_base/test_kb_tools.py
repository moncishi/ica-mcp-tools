"""Tests for KB tool handlers via real FastMCP call_tool."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture
def kb_dir(tmp_path):
    """Create a KB directory with sample files."""
    d = tmp_path / "kb"
    d.mkdir()
    (d / "doc1.md").write_text("# Document 1\n\nHello world.", encoding="utf-8")
    (d / "doc2.txt").write_text("Plain text content.", encoding="utf-8")
    return d


def _make_app(persist_dir: str | None = None):
    """Create a fresh FastMCP with KB tools."""
    from fastmcp import FastMCP
    from mcp_tools.tools.knowledge_base import register, set_persist_dir

    mcp = FastMCP("kb-test")
    register(mcp)
    if persist_dir:
        set_persist_dir(persist_dir)
    return mcp


@pytest.mark.asyncio
async def test_kb_ingest_no_api_key(kb_dir, tmp_path):
    """kb_ingest returns ToolError when embedding model not ready."""
    from fastmcp.exceptions import ToolError

    app = _make_app(str(tmp_path / "chroma"))

    with patch(
        "mcp_tools.tools.knowledge_base.is_ready", return_value=False
    ):
        with pytest.raises(ToolError, match="not ready"):
            await app.call_tool(
                "kb_ingest", {"path": str(kb_dir), "collection": "test"}
            )


@pytest.mark.asyncio
async def test_kb_query_no_api_key(tmp_path):
    """kb_query returns ToolError when embedding model not ready."""
    from fastmcp.exceptions import ToolError

    app = _make_app(str(tmp_path / "chroma"))

    with patch(
        "mcp_tools.tools.knowledge_base.is_ready", return_value=False
    ):
        with pytest.raises(ToolError, match="not ready"):
            await app.call_tool(
                "kb_query", {"question": "test", "collection": "test"}
            )


@pytest.mark.asyncio
async def test_kb_list_collections_empty(tmp_path):
    """kb_list_collections returns message when no collections exist."""
    app = _make_app(str(tmp_path / "chroma"))
    result = await app.call_tool("kb_list_collections", {})
    text = result.content[0].text
    assert "No collections" in text


@pytest.mark.asyncio
async def test_kb_delete_nonexistent(tmp_path):
    """kb_delete_collection for missing collection returns not found."""
    app = _make_app(str(tmp_path / "chroma"))
    result = await app.call_tool(
        "kb_delete_collection", {"collection": "nonexistent"}
    )
    text = result.content[0].text
    assert "not found" in text


@pytest.mark.asyncio
async def test_kb_ingest_path_not_found(tmp_path):
    """kb_ingest with nonexistent path returns ToolError."""
    from fastmcp.exceptions import ToolError

    app = _make_app(str(tmp_path / "chroma"))

    with patch(
        "mcp_tools.tools.knowledge_base.is_ready", return_value=True
    ):
        with pytest.raises(ToolError, match="not found"):
            await app.call_tool(
                "kb_ingest", {"path": "/nonexistent/path", "collection": "test"}
            )
