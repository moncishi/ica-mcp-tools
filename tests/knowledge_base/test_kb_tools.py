"""Tests for KB tool handlers via real FastMCP call_tool."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture
def kb_dir(tmp_path):
    """Create a KB directory with sample files."""
    d = tmp_path / "kb"
    d.mkdir()
    (d / "doc1.md").write_text("# Document 1\n\nHello world.")
    (d / "doc2.txt").write_text("Plain text content.")
    sub = d / "subdir"
    sub.mkdir()
    (sub / "nested.md").write_text("# Nested\n\nContent.")
    return d


def _make_app(base_dir: str):
    """Create a fresh FastMCP with KB tools and configured base_dir."""
    from fastmcp import FastMCP
    from mcp_tools.tools.knowledge_base import register, set_base_dir

    mcp = FastMCP("kb-test")
    register(mcp)
    set_base_dir(base_dir)
    return mcp


@pytest.mark.asyncio
async def test_kb_list_files(kb_dir):
    """kb_list_files returns a file tree."""
    app = _make_app(str(kb_dir))
    result = await app.call_tool("kb_list_files", {"directory": "."})
    assert len(result.content) > 0


@pytest.mark.asyncio
async def test_kb_read_file(kb_dir):
    """kb_read_file returns file contents."""
    app = _make_app(str(kb_dir))
    result = await app.call_tool("kb_read_file", {"path": "doc1.md"})
    assert result.content
    text = result.content[0].text
    assert "Document 1" in text


@pytest.mark.asyncio
async def test_kb_read_file_traversal(kb_dir):
    """kb_read_file with path traversal returns ToolError."""
    from fastmcp.exceptions import ToolError

    app = _make_app(str(kb_dir))
    with pytest.raises(ToolError, match="traversal"):
        await app.call_tool("kb_read_file", {"path": "../../../etc/passwd"})


@pytest.mark.asyncio
async def test_kb_read_file_not_found(kb_dir):
    """kb_read_file for missing file returns ToolError."""
    from fastmcp.exceptions import ToolError

    app = _make_app(str(kb_dir))
    with pytest.raises(ToolError, match="not found"):
        await app.call_tool("kb_read_file", {"path": "nonexistent.md"})


@pytest.mark.asyncio
async def test_kb_append_file(kb_dir):
    """kb_append_file appends content to a file."""
    app = _make_app(str(kb_dir))
    result = await app.call_tool(
        "kb_append_file",
        {"path": "append_test.txt", "content": "new content"},
    )
    assert result.content
    text = result.content[0].text
    assert "Appended" in text

    # Verify file was created
    assert (kb_dir / "append_test.txt").exists()
    assert (kb_dir / "append_test.txt").read_text() == "new content"


@pytest.mark.asyncio
async def test_kb_append_file_traversal(kb_dir):
    """kb_append_file with path traversal returns ToolError."""
    from fastmcp.exceptions import ToolError

    app = _make_app(str(kb_dir))
    with pytest.raises(ToolError, match="traversal"):
        await app.call_tool(
            "kb_append_file",
            {"path": "../../../etc/evil", "content": "bad"},
        )


@pytest.mark.asyncio
async def test_kb_search_no_index(kb_dir):
    """kb_search returns no-results message when index is empty."""
    app = _make_app(str(kb_dir))

    with patch(
        "mcp_tools.tools.knowledge_base.search.is_ready",
        return_value=True,
    ):
        result = await app.call_tool("kb_search", {"query": "test", "top_k": 3})
    text = result.content[0].text
    assert "No results" in text or "Build the index" in text
