"""Test the server startup flow: config → auto_ingest → vectorstore_dir.

Simulates what happens when the server starts with a config file that has
auto_ingest_dirs and vectorstore_dir. Verifies data actually lands in
the configured directory and re-ingests skip unchanged files.
"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import AsyncMock, patch, MagicMock

import pytest

from mcp_tools.config import load_config, AppConfig
from mcp_tools.tools.knowledge_base import _do_ingest, set_persist_dir, _get_store


@pytest.fixture
def sample_docs(tmp_path):
    """Create test documents in a knowledge_base-like directory."""
    d = tmp_path / "knowledge_base"
    d.mkdir()
    (d / "readme.md").write_text("# Test KB\n\nThis is a test document.", encoding="utf-8")
    (d / "notes.txt").write_text("Some notes for testing the vectorstore.", encoding="utf-8")
    return d


@pytest.fixture
def chroma_dir(tmp_path):
    """Target directory for ChromaDB data."""
    d = tmp_path / "chromadb_data"
    d.mkdir()
    return d


@pytest.mark.asyncio
async def test_auto_ingest_respects_vectorstore_dir(sample_docs, chroma_dir):
    """After auto-ingest, data should exist in the configured vectorstore_dir."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = MagicMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    # Set the vectorstore dir (as done in server lifespan).
    set_persist_dir(str(chroma_dir))

    # Simulate auto-ingest.
    result = await _do_ingest(str(sample_docs), collection="auto", file_types=None)

    # Verify ingest succeeded.
    assert "已入库" in result

    # Verify data is in the configured directory, NOT in ~/.local/share/rag-mcp.
    chroma_sqlite = chroma_dir / "chroma.sqlite3"
    assert chroma_sqlite.exists(), f"ChromaDB data not found at {chroma_dir}"

    # Verify we can list the collection.
    store = _get_store()
    colls = store.list_collections()
    assert any(c.name == "knowledge_base" for c in colls)

    # Verify the collection actually has documents.
    from mcp_tools.tools.knowledge_base import vectorstore as vs_mod
    coll = store.get_or_create_collection("knowledge_base")
    assert coll.count() > 0


@pytest.mark.asyncio
async def test_auto_ingest_incremental_skip(sample_docs, chroma_dir):
    """Re-ingesting with same files should skip without calling embedding."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod
    import mcp_tools.tools.knowledge_base as kb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = MagicMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    set_persist_dir(str(chroma_dir))

    # First ingest.
    result = await _do_ingest(str(sample_docs), collection="auto", file_types=None)
    assert "已入库" in result

    # Second ingest with same files — should skip.
    with patch.object(kb_mod, "embed_documents", AsyncMock(side_effect=lambda texts: [[0.1, 0.2, 0.3]] * len(texts))) as mock_embed:
        result = await _do_ingest(str(sample_docs), collection="auto", file_types=None)
        assert "未变更" in result or "跳过" in result
        mock_embed.assert_not_called()


@pytest.mark.asyncio
async def test_auto_ingest_with_modified_file(sample_docs, chroma_dir):
    """After modifying a file, re-ingest should process only the changed file."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod
    import mcp_tools.tools.knowledge_base as kb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = MagicMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    set_persist_dir(str(chroma_dir))

    # First ingest.
    result = await _do_ingest(str(sample_docs), collection="auto", file_types=None)
    assert "已入库" in result

    # Modify one file — change the content so MD5 differs.
    readme = sample_docs / "readme.md"
    readme.write_text("# Modified\n\nThis content has changed.", encoding="utf-8")

    # Re-ingest — should only process the changed file.
    with patch.object(kb_mod, "embed_documents", AsyncMock(side_effect=lambda texts: [[0.1, 0.2, 0.3]] * len(texts))) as mock_embed:
        result = await _do_ingest(str(sample_docs), collection="auto", file_types=None)
        assert "已入库" in result
        assert "跳过" in result  # Should skip the unchanged notes.txt
        mock_embed.assert_called_once()  # Only called for the changed file


@pytest.mark.asyncio
async def test_load_config_with_vectorstore_dir(tmp_path):
    """load_config correctly reads vectorstore_dir and auto_ingest_dirs."""
    config_dir = tmp_path / "config"
    config_dir.mkdir()
    config_file = config_dir / "mcp-server.config.json"
    config_file.write_text(json.dumps({
        "vectorstore_dir": "W:/home/ubuntu-file/ica-mcp-server/chromadb_data",
        "auto_ingest_dirs": ["W:/home/ubuntu-file/ica-mcp-server/knowledge_base"],
        "embedding": {
            "provider": "dashscope",
            "model": "text-embedding-v4",
        },
    }))

    cfg = load_config(str(config_file))
    assert cfg.vectorstore_dir == "W:/home/ubuntu-file/ica-mcp-server/chromadb_data"
    assert cfg.auto_ingest_dirs == ["W:/home/ubuntu-file/ica-mcp-server/knowledge_base"]
    assert cfg.embedding.provider == "dashscope"


@pytest.mark.asyncio
async def test_set_persist_dir_creates_directory(tmp_path):
    """set_persist_dir + _get_store should create the target directory."""
    target = tmp_path / "custom_rag_mcp"
    assert not target.exists()

    set_persist_dir(str(target))
    store = _get_store()

    # The directory should be created lazily when we first use the store.
    store.list_collections()
    assert target.exists()
    assert (target / "chroma.sqlite3").exists()


@pytest.mark.asyncio
async def test_auto_ingest_rejects_missing_dir(sample_docs, chroma_dir):
    """auto-ingest with nonexistent path should return not-found message."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = MagicMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    set_persist_dir(str(chroma_dir))

    from fastmcp.exceptions import ToolError
    with pytest.raises(ToolError, match="not found"):
        await _do_ingest("/nonexistent/path", collection="auto", file_types=None)


@pytest.mark.asyncio
async def test_auto_ingest_empty_dir(tmp_path, chroma_dir):
    """auto-ingest an empty directory returns no-files message."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = MagicMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    set_persist_dir(str(chroma_dir))

    empty = tmp_path / "empty"
    empty.mkdir()

    result = await _do_ingest(str(empty), collection="auto", file_types=None)
    assert "No supported files" in result


@pytest.mark.asyncio
async def test_auto_ingest_single_file(sample_docs, chroma_dir):
    """auto-ingest a single file (not a directory) should work."""
    import mcp_tools.tools.knowledge_base.embedding as emb_mod

    emb_mod._model_ready = True
    emb_mod._embedder = MagicMock()
    emb_mod._embedder.embed_documents.side_effect = lambda texts: [[0.1, 0.2, 0.3]] * len(texts)
    emb_mod._embedder.embed_query.side_effect = lambda text: [0.1, 0.2, 0.3]

    set_persist_dir(str(chroma_dir))

    md_file = sample_docs / "readme.md"
    result = await _do_ingest(str(md_file), collection="auto", file_types=None)
    assert "已入库" in result

    # Verify single-file collection name = filename stem.
    store = _get_store()
    colls = store.list_collections()
    assert any(c.name == "readme" for c in colls)
