"""Tests for semantic search."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

import numpy as np
import pytest

from mcp_tools.tools.knowledge_base.search import SearchResult, search
from mcp_tools.tools.knowledge_base.vectordb import VectorDB


@pytest.mark.asyncio
async def test_search_returns_results():
    """search returns results with text, score, source."""
    db = VectorDB(dim=4)
    db.init(dim=4, max_elements=100)
    db.add([0, 1], [[1.0, 0, 0, 0], [0, 1.0, 0, 0]])

    docs = ["Document one", "Document two"]
    source_map = {0: "file1.md", 1: "file2.md"}

    with patch(
        "mcp_tools.tools.knowledge_base.search.is_ready",
        return_value=True,
    ), patch(
        "mcp_tools.tools.knowledge_base.search.embed",
        new_callable=AsyncMock,
    ) as mock_embed:
        mock_embed.return_value = np.array([[1.0, 0.1, 0, 0]], dtype=np.float32)
        results = await search("test query", db, docs, source_map, top_k=2)

    assert len(results) == 2
    assert isinstance(results[0], SearchResult)
    assert results[0].source == "file1.md"
    assert results[0].score > 0


@pytest.mark.asyncio
async def test_search_empty_db():
    """search on empty DB returns empty list."""
    db = VectorDB(dim=4)
    with patch(
        "mcp_tools.tools.knowledge_base.search.is_ready",
        return_value=True,
    ):
        results = await search("query", db, [], top_k=5)
    assert results == []


@pytest.mark.asyncio
async def test_search_model_not_ready():
    """search raises RuntimeError when model not ready."""
    db = VectorDB(dim=4)
    with patch(
        "mcp_tools.tools.knowledge_base.search.is_ready",
        return_value=False,
    ):
        with pytest.raises(RuntimeError, match="索引构建中"):
            await search("query", db, [], top_k=5)


def test_search_result_dataclass():
    """SearchResult fields are correct."""
    r = SearchResult(text="hello", score=0.95, source="file.md")
    assert r.text == "hello"
    assert r.score == 0.95
    assert r.source == "file.md"
