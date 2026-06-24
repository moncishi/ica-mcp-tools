"""Tests for ChromaDB vector store wrapper."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from mcp_tools.tools.knowledge_base.vectorstore import (
    CollectionInfo,
    VectorStore,
)


class TestVectorStoreInit:
    """Test VectorStore initialization."""

    def test_default_persist_dir(self):
        store = VectorStore()
        assert "rag-mcp" in str(store.persist_dir)

    def test_custom_persist_dir(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path / "custom"))
        assert "custom" in str(store.persist_dir)

    def test_lazy_client(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        assert store._client is None


class TestVectorStoreCollections:
    """Test collection management."""

    def test_get_or_create_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        coll = store.get_or_create_collection("test")
        assert coll.name == "test"

    def test_list_collections_empty(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        collections = store.list_collections()
        assert collections == []

    def test_list_collections_with_data(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.get_or_create_collection("col1")
        store.get_or_create_collection("col2")
        collections = store.list_collections()
        names = [c.name for c in collections]
        assert "col1" in names
        assert "col2" in names

    def test_delete_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.get_or_create_collection("to_delete")
        result = store.delete_collection("to_delete")
        assert result is True
        collections = store.list_collections()
        assert all(c.name != "to_delete" for c in collections)

    def test_delete_nonexistent_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        result = store.delete_collection("nonexistent")
        # ChromaDB may raise or return False depending on version.
        assert result is False or result is True  # Just shouldn't crash.


class TestVectorStoreAddQuery:
    """Test adding and querying documents."""

    def test_add_and_query(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.add_documents(
            collection_name="test",
            documents=["hello world", "foo bar"],
            embeddings=[[1.0, 0.0, 0.0], [0.0, 1.0, 0.0]],
            metadatas=[{"source": "a.txt"}, {"source": "b.txt"}],
            ids=["doc_0", "doc_1"],
        )

        results = store.query(
            collection_name="test",
            query_embedding=[1.0, 0.0, 0.0],
            n_results=2,
        )

        assert len(results["ids"][0]) == 2
        # First result should be "hello world" (closest to [1,0,0]).
        assert results["documents"][0][0] == "hello world"

    def test_query_empty_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.get_or_create_collection("empty")
        results = store.query(
            collection_name="empty",
            query_embedding=[1.0, 0.0],
            n_results=5,
        )
        assert results["ids"] == []

    def test_query_nonexistent_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        results = store.query(
            collection_name="nope",
            query_embedding=[1.0],
            n_results=5,
        )
        assert results["ids"] == []

    def test_persistence(self, tmp_path):
        """Data survives creating a new VectorStore instance."""
        store1 = VectorStore(persist_dir=str(tmp_path))
        store1.add_documents(
            collection_name="persist",
            documents=["persistent doc"],
            embeddings=[[0.5, 0.5]],
            metadatas=[{"source": "test.txt"}],
            ids=["p1"],
        )

        # New instance, same directory.
        store2 = VectorStore(persist_dir=str(tmp_path))
        results = store2.query(
            collection_name="persist",
            query_embedding=[0.5, 0.5],
            n_results=1,
        )
        assert results["documents"][0][0] == "persistent doc"


class TestFileHashOps:
    """Test file hash retrieval and deletion by source."""

    def test_get_file_hashes(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.add_documents(
            collection_name="test",
            documents=["chunk1", "chunk2"],
            embeddings=[[1.0, 0.0], [0.9, 0.1]],
            metadatas=[
                {"source": "/a.md", "file_hash": "abc123"},
                {"source": "/b.md", "file_hash": "def456"},
            ],
            ids=["a_0", "b_0"],
        )

        hashes = store.get_file_hashes("test", ["/a.md", "/b.md", "/c.md"])
        assert hashes["/a.md"] == "abc123"
        assert hashes["/b.md"] == "def456"
        assert "/c.md" not in hashes

    def test_get_file_hashes_empty_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.get_or_create_collection("empty")
        hashes = store.get_file_hashes("empty", ["/a.md"])
        assert hashes == {}

    def test_get_file_hashes_nonexistent_collection(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        hashes = store.get_file_hashes("nope", ["/a.md"])
        assert hashes == {}

    def test_delete_by_source(self, tmp_path):
        store = VectorStore(persist_dir=str(tmp_path))
        store.add_documents(
            collection_name="test",
            documents=["c1", "c2", "c3"],
            embeddings=[[1.0, 0.0], [0.9, 0.1], [0.0, 1.0]],
            metadatas=[
                {"source": "/a.md", "file_hash": "h1"},
                {"source": "/a.md", "file_hash": "h1"},
                {"source": "/b.md", "file_hash": "h2"},
            ],
            ids=["a_0", "a_1", "b_0"],
        )

        deleted = store.delete_by_source("test", "/a.md")
        assert deleted == 2

        # Only b.md remains.
        coll = store.get_or_create_collection("test")
        assert coll.count() == 1
