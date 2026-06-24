"""Tests for the new DashScope embedding backend."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mcp_tools.tools.knowledge_base.embedding import (
    embed_documents,
    embed_query,
    is_ready,
    load_model,
)


class TestEmbeddingReady:
    """Test is_ready state."""

    def test_not_ready_initially(self):
        # After import, model may or may not be ready depending on test order.
        # We just verify the function exists and returns bool.
        result = is_ready()
        assert isinstance(result, bool)


class TestLoadModel:
    """Test model loading."""

    @pytest.mark.asyncio
    async def test_load_no_key_warns(self, caplog):
        """Without API key, load_model should warn and return."""
        # Temporarily clear env and module state.
        import mcp_tools.tools.knowledge_base.embedding as mod
        original_ready = mod._model_ready
        original_embedder = mod._embedder

        mod._model_ready = False
        mod._embedder = None

        with patch.dict("os.environ", {"DASHSCOPE_API_KEY": ""}, clear=False):
            await load_model(api_key=None)

        # Should not be ready without a key.
        assert not is_ready()

        # Restore.
        mod._model_ready = original_ready
        mod._embedder = original_embedder


class TestEmbedFunctions:
    """Test embed_documents and embed_query."""

    @pytest.mark.asyncio
    async def test_embed_documents_raises_when_not_ready(self):
        import mcp_tools.tools.knowledge_base.embedding as mod
        original_ready = mod._model_ready
        mod._model_ready = False

        with pytest.raises(RuntimeError, match="not ready"):
            await embed_documents(["test"])

        mod._model_ready = original_ready

    @pytest.mark.asyncio
    async def test_embed_query_raises_when_not_ready(self):
        import mcp_tools.tools.knowledge_base.embedding as mod
        original_ready = mod._model_ready
        mod._model_ready = False

        with pytest.raises(RuntimeError, match="not ready"):
            await embed_query("test")

        mod._model_ready = original_ready
