"""Integration tests for KB MCP tools via FastMCP call_tool.

Simulates real MCP tool calls without mocking the HTTP transport.
Uses real ChromaDB (tmp_path) and mocks only the DashScope embedding API.
"""

from __future__ import annotations

import hashlib
from unittest.mock import AsyncMock, patch

import pytest


@pytest.fixture(autouse=True)
def _setup_embedding():
    """Set the embedding module to ready state before each test."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod
    import mcp_tools.tools.knowledge_base as kb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = AsyncMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    # Also patch the imported references in __init__.py.
    with (
        patch.object(kb_mod, "embed_documents", AsyncMock(side_effect=lambda texts: [[0.1, 0.2, 0.3]] * len(texts))),
        patch.object(kb_mod, "embed_query", AsyncMock(side_effect=lambda text: [0.1, 0.2, 0.3])),
    ):
        yield


def _make_app(persist_dir: str):
    """Create a fresh FastMCP app with KB tools registered."""
    from fastmcp import FastMCP
    from mcp_tools.tools.knowledge_base import register, set_persist_dir

    set_persist_dir(persist_dir)
    mcp = FastMCP("kb-test")
    register(mcp)
    return mcp


@pytest.fixture
def kb_dir(tmp_path):
    """Create a directory with test documents."""
    d = tmp_path / "kb"
    d.mkdir()
    (d / "doc1.md").write_text("# Document 1\n\nHello world. This is a test.", encoding="utf-8")
    (d / "doc2.txt").write_text("Some plain text content for testing.", encoding="utf-8")
    sub = d / "sub"
    sub.mkdir()
    (sub / "nested.md").write_text("# Nested\n\nContent in subdirectory.", encoding="utf-8")
    return d


@pytest.fixture
def persist_dir(tmp_path):
    d = tmp_path / "chroma"
    d.mkdir()
    return str(d)


@pytest.mark.asyncio
async def test_ingest_flow(persist_dir, kb_dir):
    """Full KB tool flow: ingest → list → query → delete."""
    app = _make_app(persist_dir)

    # --- kb_list_collections: empty ---
    result = await app.call_tool("kb_list_collections", {})
    assert "No collections" in result.content[0].text

    # --- kb_ingest: first time ---
    result = await app.call_tool("kb_ingest", {"path": str(kb_dir), "collection": "test"})
    text = result.content[0].text
    assert "已入库" in text
    assert "test" in text

    # --- kb_list_collections: has data ---
    result = await app.call_tool("kb_list_collections", {})
    text = result.content[0].text
    assert "test" in text
    assert "documents" in text

    # --- kb_query: find content ---
    result = await app.call_tool("kb_query", {
        "question": "hello world",
        "collection": "test",
        "top_k": 3,
    })
    text = result.content[0].text
    assert "results" in text or "doc1.md" in text or "similarity" in text

    # --- kb_delete_collection ---
    result = await app.call_tool("kb_delete_collection", {"collection": "test"})
    assert "deleted" in result.content[0].text

    # --- kb_list_collections: empty again ---
    result = await app.call_tool("kb_list_collections", {})
    assert "No collections" in result.content[0].text


@pytest.mark.asyncio
async def test_ingest_incremental(persist_dir, tmp_path):
    """Ingesting the same file twice should skip unchanged content."""
    doc = tmp_path / "doc.md"
    doc.write_text("# Test\n\nContent for incremental test.", encoding="utf-8")

    app = _make_app(persist_dir)

    # First ingest.
    result = await app.call_tool("kb_ingest", {"path": str(doc), "collection": "incr"})
    assert "已入库" in result.content[0].text

    # Second ingest with SAME file — should skip.
    import mcp_tools.tools.knowledge_base as kb_mod
    with patch.object(kb_mod, "embed_documents", AsyncMock(side_effect=lambda texts: [[0.1, 0.2]] * len(texts))) as mock_embed:
        result = await app.call_tool("kb_ingest", {"path": str(doc), "collection": "incr"})
        text = result.content[0].text
        assert "未变更" in text or "跳过" in text
        mock_embed.assert_not_called()

    # Modify the file.
    doc.write_text("# Modified\n\nNew content after modification.", encoding="utf-8")

    # Third ingest with CHANGED file — should re-process.
    with patch.object(kb_mod, "embed_documents", AsyncMock(side_effect=lambda texts: [[0.4, 0.5, 0.6]] * len(texts))) as mock_embed:
        result = await app.call_tool("kb_ingest", {"path": str(doc), "collection": "incr"})
        text = result.content[0].text
        assert "已入库" in text
        mock_embed.assert_called_once()


@pytest.mark.asyncio
async def test_ingest_file_not_found(persist_dir):
    """kb_ingest with nonexistent path raises ToolError."""
    from fastmcp.exceptions import ToolError

    app = _make_app(persist_dir)

    with pytest.raises(ToolError, match="not found"):
        await app.call_tool("kb_ingest", {"path": "/nonexistent/path"})


@pytest.mark.asyncio
async def test_query_empty_collection(persist_dir):
    """Querying an empty collection returns no results."""
    app = _make_app(persist_dir)

    result = await app.call_tool("kb_query", {
        "question": "anything",
        "collection": "empty",
        "top_k": 5,
    })
    text = result.content[0].text
    assert "No results" in text


@pytest.mark.asyncio
async def test_ingest_add_files(persist_dir, tmp_path):
    """kb_add_files appends to an existing collection."""
    doc1 = tmp_path / "doc1.md"
    doc1.write_text("# File 1\n\nFirst file content.", encoding="utf-8")

    doc2 = tmp_path / "doc2.md"
    doc2.write_text("# File 2\n\nSecond file content.", encoding="utf-8")

    app = _make_app(persist_dir)

    # Ingest doc1 first.
    result = await app.call_tool("kb_ingest", {"path": str(doc1), "collection": "multi"})
    assert "已入库" in result.content[0].text

    # Add doc2 via kb_add_files.
    result = await app.call_tool("kb_add_files", {"path": str(doc2), "collection": "multi"})
    text = result.content[0].text
    assert "已入库" in text


@pytest.mark.asyncio
async def test_ingest_file_types_filter(persist_dir, tmp_path):
    """ingest with file_types filter only processes matching files."""
    d = tmp_path / "docs"
    d.mkdir()
    (d / "a.md").write_text("# A\n\nContent.", encoding="utf-8")
    (d / "b.txt").write_text("Plain text.", encoding="utf-8")

    app = _make_app(persist_dir)

    result = await app.call_tool("kb_ingest", {
        "path": str(d),
        "collection": "filtered",
        "file_types": ["md"],
    })
    assert "已入库" in result.content[0].text


@pytest.mark.asyncio
async def test_file_hash_function(tmp_path):
    """_file_hash computes a deterministic MD5."""
    from mcp_tools.tools.knowledge_base import _file_hash

    f1 = tmp_path / "a.txt"
    f1.write_text("hello", encoding="utf-8")

    h1 = _file_hash(str(f1))
    assert h1 == hashlib.md5(b"hello").hexdigest()

    f2 = tmp_path / "b.txt"
    f2.write_text("hello", encoding="utf-8")
    assert _file_hash(str(f2)) == h1

    f3 = tmp_path / "c.txt"
    f3.write_text("world", encoding="utf-8")
    assert _file_hash(str(f3)) != h1
