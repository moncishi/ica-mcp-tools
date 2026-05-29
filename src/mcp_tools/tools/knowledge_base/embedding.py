"""Non-blocking embedding model loading via sentence-transformers.

The model is loaded inside ``run_in_executor`` so the event loop is not
blocked during startup.  A boolean ``model_ready`` flag lets downstream
code check availability before calling ``embed()``.
"""

from __future__ import annotations

import asyncio
import logging
from functools import partial

import numpy as np

logger = logging.getLogger(__name__)


# Module-level cache so the model is a singleton across the process.
_embedder: object | None = None
_model_ready = False
_loop: asyncio.AbstractEventLoop | None = None


async def load_model(
    model_name: str = "all-MiniLM-L6-v2",
    executor: asyncio.AbstractEventLoop | None = None,
) -> None:
    """Load a sentence-transformers model in a thread executor.

    Sets the global ``_embedder`` and ``_model_ready`` flag when done.
    Safe to call multiple times — subsequent calls are no-ops.
    """
    global _embedder, _model_ready, _loop

    if _model_ready:
        return

    loop = executor or asyncio.get_running_loop()
    _loop = loop

    logger.info("Loading embedding model '%s' in executor …", model_name)

    def _load() -> object:
        # Delayed import so sentence-transformers is only required when
        # the KB feature is actually used.
        from sentence_transformers import SentenceTransformer

        return SentenceTransformer(model_name)

    try:
        _embedder = await loop.run_in_executor(None, _load)
        _model_ready = True
        logger.info("Embedding model '%s' ready.", model_name)
    except Exception:
        logger.exception("Failed to load embedding model '%s'", model_name)
        raise


def is_ready() -> bool:
    return _model_ready


async def embed(texts: str | list[str]) -> np.ndarray:
    """Embed one or more texts.

    Returns (n, dim) numpy array.

    Raises:
        RuntimeError: If *load_model* has not completed yet.
    """
    global _embedder, _loop

    if not _model_ready or _embedder is None:
        raise RuntimeError("Model not ready; wait for load_model() to complete.")

    if isinstance(texts, str):
        texts = [texts]

    loop = _loop or asyncio.get_running_loop()

    def _encode() -> np.ndarray:
        # typing: _embedder is SentenceTransformer once loaded
        return _embedder.encode(texts, normalize_embeddings=True)  # type: ignore[union-attr]

    return await loop.run_in_executor(None, _encode)


def chunk_text(text: str, chunk_size: int = 2000) -> list[str]:
    """Split *text* into chunks of approximately *chunk_size* characters.

    Splits on paragraph boundaries (``\\n\\n``) when possible, falling
    back to sentence boundaries (``. ``) and finally to exact character
    count.
    """
    if not text:
        return []

    chunks: list[str] = []
    start = 0
    text_len = len(text)

    while start < text_len:
        end = min(start + chunk_size, text_len)

        if end < text_len:
            # Try to break at a paragraph boundary.
            paragraph_break = text.rfind("\n\n", start, end)
            if paragraph_break > start:
                end = paragraph_break + 1
            else:
                sentence_break = text.rfind(". ", start, end)
                if sentence_break > start:
                    end = sentence_break + 2

        chunks.append(text[start:end].strip())
        start = end

    return [c for c in chunks if c]
