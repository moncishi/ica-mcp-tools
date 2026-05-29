"""Tests for document indexer — file scanning, chunking, embedding."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import numpy as np
import pytest

from mcp_tools.tools.knowledge_base.indexer import build_index, _iter_text_files, _read_file
from mcp_tools.tools.knowledge_base.vectordb import VectorDB


def test_iter_text_files(tmp_path):
    """_iter_text_files finds .md, .txt, .docx files recursively."""
    (tmp_path / "a.md").write_text("# hello")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "b.txt").write_text("world")
    (tmp_path / "c.py").write_text("print('hi')")  # should be excluded

    files = _iter_text_files(str(tmp_path))
    paths = [str(f.relative_to(tmp_path)) for f in files]
    assert "a.md" in paths
    assert "sub/b.txt" in paths
    assert "c.py" not in paths


def test_read_file_txt(tmp_path):
    """_read_file reads .txt files as UTF-8."""
    f = tmp_path / "test.txt"
    f.write_text("hello world", encoding="utf-8")
    assert _read_file(f) == "hello world"


def test_read_file_latin1_fallback(tmp_path):
    """_read_file falls back to latin-1 for non-UTF-8 content."""
    f = tmp_path / "latin1.txt"
    f.write_bytes(b"\xff\xfe\x00\x68\x00\x69")
    result = _read_file(f)
    assert isinstance(result, str)


def test_read_file_md(tmp_path):
    """_read_file reads .md files."""
    f = tmp_path / "readme.md"
    f.write_text("# Title\n\nContent.")
    assert "# Title" in _read_file(f)


def test_read_file_docx(tmp_path):
    """_read_file handles .docx via python-docx."""
    # We can't easily create a real docx in a test without python-docx,
    # so validate the dispatch path.
    f = tmp_path / "test.docx"
    f.touch()
    with patch("docx.Document") as mock_doc:
        mock_doc.return_value.paragraphs = []
        result = _read_file(f)
    assert result == ""


@pytest.mark.asyncio
async def test_build_index(tmp_path):
    """build_index scans, chunks, embeds, and stores."""
    (tmp_path / "doc1.md").write_text("Hello world. " * 50)
    (tmp_path / "doc2.txt").write_text("Second document. " * 50)

    db = VectorDB(dim=384)

    with (
        patch(
            "mcp_tools.tools.knowledge_base.indexer.is_ready",
            return_value=True,
        ),
        patch(
            "mcp_tools.tools.knowledge_base.indexer.embed",
            new_callable=AsyncMock,
        ) as mock_embed,
    ):
        mock_embed.return_value = np.random.rand(2, 384).astype(np.float32)
        summary = await build_index(str(tmp_path), db)

    assert summary["files_scanned"] >= 2
    assert summary["chunks_indexed"] > 0


@pytest.mark.asyncio
async def test_build_index_model_not_ready(tmp_path):
    """build_index raises RuntimeError when model not ready."""
    db = VectorDB(dim=384)
    with patch(
        "mcp_tools.tools.knowledge_base.indexer.is_ready",
        return_value=False,
    ):
        with pytest.raises(RuntimeError, match="索引构建中"):
            await build_index(str(tmp_path), db)


@pytest.mark.asyncio
async def test_build_index_skip_unreadable(tmp_path):
    """build_index skips files that raise exceptions during _read_file."""
    (tmp_path / "bad.md").write_text("content")
    db = VectorDB(dim=384)

    with patch(
        "mcp_tools.tools.knowledge_base.indexer.is_ready",
        return_value=True,
    ), patch(
        "mcp_tools.tools.knowledge_base.indexer._read_file",
        side_effect=PermissionError("denied"),
    ):
        # Should not raise; skips the unreadable file
        summary = await build_index(str(tmp_path), db)

    assert summary["files_scanned"] == 1
    assert summary["chunks_indexed"] == 0


@pytest.mark.asyncio
async def test_build_index_empty_chunks(tmp_path):
    """build_index handles files whose text produces no chunks."""
    # Empty file — chunk_text("") returns [], so chunks_indexed == 0
    (tmp_path / "empty.md").write_text("")
    db = VectorDB(dim=384)

    with patch(
        "mcp_tools.tools.knowledge_base.indexer.is_ready",
        return_value=True,
    ):
        summary = await build_index(str(tmp_path), db)

    assert summary["files_scanned"] == 1
    assert summary["chunks_indexed"] == 0
    """build_index on empty dir returns zero counts."""
    db = VectorDB(dim=384)
    with patch(
        "mcp_tools.tools.knowledge_base.indexer.is_ready",
        return_value=True,
    ):
        summary = await build_index(str(tmp_path), db)

    assert summary["files_scanned"] == 1
    assert summary["chunks_indexed"] == 0
