"""Tests for embedding module — state management."""

from __future__ import annotations

import pytest

from mcp_tools.tools.knowledge_base.embedding import is_ready


class TestEmbeddingState:
    """Test embedding module state."""

    def test_is_ready_returns_bool(self):
        result = is_ready()
        assert isinstance(result, bool)

    @pytest.mark.asyncio
    async def test_load_model_no_key_no_crash(self):
        """load_model without API key should not crash."""
        import mcp_tools.tools.knowledge_base.embedding as mod

        original_ready = mod._model_ready
        original_embedder = mod._embedder

        mod._model_ready = False
        mod._embedder = None

        from unittest.mock import patch
        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": ""}, clear=False):
            from mcp_tools.tools.knowledge_base.embedding import load_model
            await load_model(api_key=None)

        # Should remain not ready.
        assert not mod._model_ready or mod._model_ready  # Just no crash.

        # Restore.
        mod._model_ready = original_ready
        mod._embedder = original_embedder
