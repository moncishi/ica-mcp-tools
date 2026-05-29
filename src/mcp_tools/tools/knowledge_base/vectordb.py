"""Pure-numpy vector store for KB semantic search.

Uses dot-product on L2-normalized embeddings (= cosine similarity).
Zero external dependencies beyond numpy — works on all platforms.
"""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np


class VectorDB:
    """Numpy-backed vector index with cosine similarity (dot product).

    Embeddings are assumed to be L2-normalized by the embedding model.
    For a personal knowledge base (hundreds to a few thousand docs),
    brute-force dot product over numpy arrays is more than fast enough.
    """

    def __init__(self, dim: int = 384, max_elements: int = 100_000) -> None:
        self.dim = dim
        self.max_elements = max_elements
        self._vectors: np.ndarray | None = None  # shape (n, dim), float32
        self._ids: list[int] = []
        self._is_initialized = False

    def init(self, dim: int | None = None, max_elements: int | None = None) -> None:
        """Initialise a fresh (empty) store."""
        if dim is not None:
            self.dim = dim
        if max_elements is not None:
            self.max_elements = max_elements
        self._vectors = np.empty((0, self.dim), dtype=np.float32)
        self._ids = []
        self._is_initialized = True

    @property
    def is_initialized(self) -> bool:
        return self._is_initialized

    def add(self, ids: list[int], vectors: list[list[float]] | np.ndarray) -> None:
        """Add vectors by ID."""
        if not self._is_initialized or self._vectors is None:
            raise RuntimeError("VectorDB not initialised; call init() first.")

        new = np.asarray(vectors, dtype=np.float32)
        if new.ndim == 1:
            new = new.reshape(1, -1)
        if new.shape[1] != self.dim:
            raise ValueError(
                f"Vector dim mismatch: expected {self.dim}, got {new.shape[1]}"
            )

        self._vectors = np.vstack([self._vectors, new])
        self._ids.extend(ids)

    def search(
        self, query: list[float] | np.ndarray, k: int = 5
    ) -> tuple[list[int], list[float]]:
        """Return (ids, scores) for the *k* nearest neighbours.

        Scores are cosine similarity in [0, 1] (higher = more similar).
        """
        if not self._is_initialized or self._vectors is None:
            raise RuntimeError("VectorDB not initialised; call init() first.")
        if self._vectors.shape[0] == 0:
            return [], []

        q = np.asarray(query, dtype=np.float32).reshape(1, -1)
        scores = np.dot(self._vectors, q.T).ravel()  # cosine sim on normed vectors

        k = min(k, len(scores))
        top_indices = np.argpartition(-scores, k - 1)[:k]
        top_indices = top_indices[np.argsort(-scores[top_indices])]

        return (
            [self._ids[i] for i in top_indices],
            [float(scores[i]) for i in top_indices],
        )

    def save(self, path: str) -> None:
        """Persist vectors + ids to disk (two .npy files)."""
        if self._vectors is None or self._vectors.shape[0] == 0:
            raise RuntimeError("Nothing to save — index is empty.")

        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        np.save(str(p.with_suffix("")) + "_vecs.npy", self._vectors)
        np.save(str(p.with_suffix("")) + "_ids.npy", np.array(self._ids, dtype=np.int64))

    def load(self, path: str, dim: int | None = None) -> None:
        """Restore vectors + ids previously saved with *save*."""
        if dim is not None:
            self.dim = dim

        p = Path(path)
        self._vectors = np.load(str(p.with_suffix("")) + "_vecs.npy")
        self._ids = np.load(str(p.with_suffix("")) + "_ids.npy").tolist()
        self.dim = self._vectors.shape[1]
        self._is_initialized = True

    @property
    def element_count(self) -> int:
        return self._vectors.shape[0] if self._vectors is not None else 0

    def __len__(self) -> int:
        return self.element_count