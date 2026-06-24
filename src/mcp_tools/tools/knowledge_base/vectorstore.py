"""ChromaDB vector store wrapper with multi-collection support.

Uses PersistentClient for data persistence.
Each collection is independent with cosine distance.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import chromadb
from chromadb.api.models.Collection import Collection

logger = logging.getLogger(__name__)

# Default persist directory.
DEFAULT_PERSIST_DIR = "~/.local/share/rag-mcp"


@dataclass
class CollectionInfo:
    name: str
    count: int
    metadata: dict[str, Any] | None = None


class VectorStore:
    """ChromaDB-backed vector store with multi-collection management."""

    def __init__(self, persist_dir: str | None = None) -> None:
        self.persist_dir = Path(
            persist_dir or DEFAULT_PERSIST_DIR
        ).expanduser().resolve()
        self._client: chromadb.ClientAPI | None = None

    def _ensure_client(self) -> chromadb.ClientAPI:
        """Lazily initialize the ChromaDB PersistentClient."""
        if self._client is None:
            self.persist_dir.mkdir(parents=True, exist_ok=True)
            self._client = chromadb.PersistentClient(
                path=str(self.persist_dir)
            )
            logger.info("ChromaDB client initialized at %s", self.persist_dir)
        return self._client

    def get_or_create_collection(
        self,
        name: str,
        embedding_model: str | None = None,
    ) -> Collection:
        """Get or create a ChromaDB collection with cosine distance.

        Args:
            name: Collection name.
            embedding_model: Optional model name stored in collection metadata.

        Returns:
            ChromaDB Collection object.
        """
        client = self._ensure_client()
        metadata: dict[str, Any] = {"hnsw:space": "cosine"}
        if embedding_model:
            metadata["embedding_model"] = embedding_model

        collection = client.get_or_create_collection(
            name=name,
            metadata=metadata,
        )
        logger.info(
            "Collection '%s' ready (%d documents)", name, collection.count()
        )
        return collection

    def add_documents(
        self,
        collection_name: str,
        documents: list[str],
        embeddings: list[list[float]],
        metadatas: list[dict[str, Any]],
        ids: list[str],
    ) -> None:
        """Add documents to a collection.

        Args:
            collection_name: Target collection name.
            documents: List of text content.
            embeddings: List of embedding vectors.
            metadatas: List of metadata dicts.
            ids: List of unique document IDs.
        """
        collection = self.get_or_create_collection(collection_name)
        collection.upsert(
            documents=documents,
            embeddings=embeddings,
            metadatas=metadatas,
            ids=ids,
        )
        logger.info(
            "Added %d documents to '%s'", len(ids), collection_name
        )

    def query(
        self,
        collection_name: str,
        query_embedding: list[float],
        n_results: int = 5,
    ) -> dict[str, Any]:
        """Query a collection for similar documents.

        Args:
            collection_name: Collection to query.
            query_embedding: Query vector.
            n_results: Number of results to return.

        Returns:
            ChromaDB query results dict with ids, documents, distances, metadatas.
        """
        client = self._ensure_client()
        try:
            collection = client.get_collection(collection_name)
        except Exception:
            logger.warning("Collection '%s' not found", collection_name)
            return {"ids": [], "documents": [], "distances": [], "metadatas": []}

        if collection.count() == 0:
            return {"ids": [], "documents": [], "distances": [], "metadatas": []}

        n = min(n_results, collection.count())
        results = collection.query(
            query_embeddings=[query_embedding],
            n_results=n,
        )
        return results

    def delete_collection(self, name: str) -> bool:
        """Delete a collection.

        Args:
            name: Collection name to delete.

        Returns:
            True if deleted, False if not found.
        """
        client = self._ensure_client()
        try:
            client.delete_collection(name)
            logger.info("Deleted collection '%s'", name)
            return True
        except Exception:
            logger.warning("Collection '%s' not found for deletion", name)
            return False

    def get_file_hashes(
        self, collection_name: str, sources: list[str]
    ) -> dict[str, str]:
        """Get stored file_hash for given source paths in a collection.

        Args:
            collection_name: Collection to query.
            sources: List of absolute file paths to check.

        Returns:
            Dict mapping source path → stored file_hash. Only includes
            sources that have at least one chunk with a file_hash in metadata.
        """
        client = self._ensure_client()
        try:
            collection = client.get_collection(collection_name)
        except Exception:
            return {}

        if collection.count() == 0:
            return {}

        result: dict[str, str] = {}
        # Query in batches to avoid overly large where clauses.
        # ChromaDB's $in operator may have size limits.
        batch_size = 10
        for i in range(0, len(sources), batch_size):
            batch = sources[i : i + batch_size]
            if not batch:
                continue
            try:
                data = collection.get(
                    where={"source": {"$in": batch}},
                    include=["metadatas"],
                )
            except Exception as exc:
                logger.warning("Failed to query hashes for batch: %s", exc)
                continue

            for meta in data.get("metadatas", []):
                if not meta:
                    continue
                src = meta.get("source", "")
                fh = meta.get("file_hash", "")
                if src and fh and src not in result:
                    result[src] = fh

        return result

    def delete_by_source(self, collection_name: str, source: str) -> int:
        """Delete all chunks belonging to a specific source file.

        Args:
            collection_name: Collection name.
            source: Absolute file path.

        Returns:
            Number of chunks deleted.
        """
        client = self._ensure_client()
        try:
            collection = client.get_collection(collection_name)
        except Exception:
            return 0

        data = collection.get(
            where={"source": source},
            include=[],
        )
        ids = data.get("ids", [])
        if ids:
            collection.delete(ids=ids)
            logger.info(
                "Deleted %d old chunks for '%s' in '%s'",
                len(ids), source, collection_name,
            )
        return len(ids)

    def list_collections(self) -> list[CollectionInfo]:
        """List all collections with document counts.

        Returns:
            List of CollectionInfo objects.
        """
        client = self._ensure_client()
        collections = client.list_collections()
        infos = []
        for coll in collections:
            # In chromadb >=0.5, list_collections returns Collection objects.
            name = coll.name if hasattr(coll, "name") else str(coll)
            try:
                count = client.get_collection(name).count()
            except Exception:
                count = 0
            infos.append(CollectionInfo(name=name, count=count))
        return infos
