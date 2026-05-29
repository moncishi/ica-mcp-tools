"""Tests for hnswlib-based VectorDB."""

from __future__ import annotations

import numpy as np
import pytest

from mcp_tools.tools.knowledge_base.vectordb import VectorDB


@pytest.fixture
def db() -> VectorDB:
    return VectorDB(dim=4)


def test_init_and_add(db):
    """init creates an empty index, add inserts vectors."""
    db.init(dim=4, max_elements=100)
    assert db.is_initialized
    assert len(db) == 0

    vectors = [[1.0, 0.0, 0.0, 0.0], [0.0, 1.0, 0.0, 0.0]]
    db.add([0, 1], vectors)
    assert len(db) == 2


def test_search_returns_results(db):
    """search returns nearest neighbours."""
    db.init(dim=4, max_elements=100)
    vectors = [
        [1.0, 0.0, 0.0, 0.0],
        [0.0, 1.0, 0.0, 0.0],
        [0.0, 0.0, 1.0, 0.0],
    ]
    db.add([0, 1, 2], vectors)

    ids, distances = db.search([1.0, 0.1, 0.0, 0.0], k=2)
    assert len(ids) == 2
    assert ids[0] == 0  # closest to [1,0,0,0]


def test_search_not_initialized(db):
    """search before init raises RuntimeError."""
    with pytest.raises(RuntimeError, match="not initialised"):
        db.search([1.0, 0.0, 0.0, 0.0], k=5)


def test_add_not_initialized(db):
    """add before init raises RuntimeError."""
    with pytest.raises(RuntimeError, match="not initialised"):
        db.add([0], [[1.0, 0.0, 0.0, 0.0]])


def test_save_and_load(db, tmp_path):
    """save then load restores the index."""
    db.init(dim=4, max_elements=100)
    db.add([0, 1], [[1.0, 0, 0, 0], [0, 1.0, 0, 0]])

    path = str(tmp_path / "index.bin")
    db.save(path)

    db2 = VectorDB(dim=4)
    db2.load(path)
    assert db2.is_initialized
    assert len(db2) == 2

    ids, _ = db2.search([1.0, 0.0, 0.0, 0.0], k=1)
    assert ids[0] == 0


def test_save_not_initialized(db):
    """save without init raises RuntimeError."""
    with pytest.raises(RuntimeError, match="Nothing to save"):
        db.save("/tmp/nonexistent/index.bin")
