"""Embedding backend — DashScope via LangChain.

Provides a unified interface for embedding documents and queries.
Uses DashScopeEmbeddings from langchain-community as the primary backend.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from langchain_core.embeddings import Embeddings

logger = logging.getLogger(__name__)

# Module-level singleton.
_embedder: Embeddings | None = None
_model_ready = False


async def load_model(
    api_key: str | None = None,
    model: str = "text-embedding-v2",
) -> None:
    """Initialize the DashScope embedding model.

    Sets the global ``_embedder`` and ``_model_ready`` flag when done.
    Safe to call multiple times — subsequent calls are no-ops.
    """
    global _embedder, _model_ready

    if _model_ready:
        return

    key = api_key or os.environ.get("DASHSCOPE_API_KEY")
    if not key:
        logger.warning(
            "DASHSCOPE_API_KEY not set — embedding will fail until configured."
        )
        return

    def _load() -> Embeddings:
        from langchain_community.embeddings import DashScopeEmbeddings

        return DashScopeEmbeddings(model=model, dashscope_api_key=key)

    try:
        loop = asyncio.get_running_loop()
        _embedder = await loop.run_in_executor(None, _load)
        _model_ready = True
        logger.info("DashScope embedding model '%s' ready.", model)
    except Exception:
        logger.exception("Failed to load DashScope embedding model '%s'", model)
        raise


def is_ready() -> bool:
    return _model_ready


async def embed_documents(texts: list[str]) -> list[list[float]]:
    """Embed a batch of document texts.

    Returns list of embedding vectors.

    Raises:
        RuntimeError: If the model is not ready.
    """
    if not _model_ready or _embedder is None:
        raise RuntimeError("Embedding model not ready; wait for load_model().")

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _embedder.embed_documents, texts)


async def embed_query(text: str) -> list[float]:
    """Embed a single query text.

    Returns a single embedding vector.

    Raises:
        RuntimeError: If the model is not ready.
    """
    if not _model_ready or _embedder is None:
        raise RuntimeError("Embedding model not ready; wait for load_model().")

    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, _embedder.embed_query, text)
