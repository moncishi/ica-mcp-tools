"""Tests for embedding module — chunking and model state."""

from __future__ import annotations

import numpy as np
import pytest

from mcp_tools.tools.knowledge_base.embedding import chunk_text


class TestChunkText:
    def test_empty_text(self):
        assert chunk_text("") == []
        assert chunk_text(None) == []  # type: ignore[arg-type]

    def test_short_text_no_split(self):
        chunks = chunk_text("Hello world", chunk_size=100)
        assert chunks == ["Hello world"]

    def test_exact_chunk_size(self):
        text = "A" * 100
        chunks = chunk_text(text, chunk_size=100)
        assert len(chunks) == 1
        assert chunks[0] == "A" * 100

    def test_paragraph_boundary_split(self):
        """Splits on double newline when within chunk_size."""
        text = "Paragraph one.\n\nParagraph two.\n\nParagraph three."
        chunks = chunk_text(text, chunk_size=20)
        # Should split at paragraph boundaries
        assert len(chunks) >= 2

    def test_sentence_boundary_split(self):
        """Falls back to sentence boundary when no paragraph break."""
        text = "First sentence. Second sentence. Third sentence. Fourth."
        chunks = chunk_text(text, chunk_size=25)
        assert len(chunks) >= 2

    def test_chunks_are_non_empty(self):
        text = "Word " * 1000
        chunks = chunk_text(text, chunk_size=100)
        assert all(c for c in chunks)

    def test_default_chunk_size(self):
        text = "Hello. " * 500
        chunks = chunk_text(text)
        # Default is 2000
        assert all(len(c) <= 2000 for c in chunks)
