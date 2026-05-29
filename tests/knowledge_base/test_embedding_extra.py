"""Extra embedding tests for edge cases."""

from __future__ import annotations

import pytest

from mcp_tools.tools.knowledge_base.embedding import chunk_text, is_ready


def test_chunk_text_none():
    """chunk_text handles None input."""
    assert chunk_text(None) == []  # type: ignore[arg-type]


def test_chunk_text_single_short():
    """Single short text returns as single chunk."""
    result = chunk_text("Hello world", chunk_size=200)
    assert result == ["Hello world"]


def test_chunk_text_exact_paragraph_boundary():
    """Chunk respects paragraph boundary at exact split point."""
    text = "A" * 100 + "\n\n" + "B" * 100
    chunks = chunk_text(text, chunk_size=120)
    # Should break at the paragraph boundary, not in the middle
    assert len(chunks) == 2
    assert chunks[0] == "A" * 100


def test_chunk_text_no_breakpoint():
    """Chunk with no breakpoint falls back to exact character count."""
    text = "A" * 500
    chunks = chunk_text(text, chunk_size=100)
    assert len(chunks) >= 5
    assert all(len(c) <= 100 for c in chunks)


def test_is_ready_initial_state():
    """is_ready returns False before model is loaded."""
    assert is_ready() is False
