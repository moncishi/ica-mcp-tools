"""Extra VectorDB tests for edge cases."""

from __future__ import annotations

import pytest

from mcp_tools.tools.knowledge_base.vectordb import VectorDB


def test_load_with_explicit_dim(tmp_path):
    """load with explicit dim parameter."""
    db = VectorDB(dim=4)
    db.init(max_elements=10)
    db.add([0], [[1.0, 0.0, 0.0, 0.0]])

    path = str(tmp_path / "test_index.bin")
    db.save(path)

    db2 = VectorDB(dim=8)  # different dim
    db2.load(path, dim=4)  # override with correct dim
    assert db2.is_initialized
    assert len(db2) == 1
    assert db2.dim == 4


def test_element_count_property():
    """element_count returns 0 for uninitialized index."""
    db = VectorDB(dim=4)
    assert db.element_count == 0


def test_init_with_custom_params():
    """init accepts custom dim and max_elements."""
    db = VectorDB(dim=128)
    db.init(dim=64, max_elements=500)
    assert db.is_initialized
    assert db.dim == 64
    assert db.max_elements == 500
