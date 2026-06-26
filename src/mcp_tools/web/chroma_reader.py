"""ChromaDB read-only query layer for the web UI.

Directly reads ChromaDB (shared data directory with MCP server).
Read-only — no writes, no lock conflicts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import chromadb

logger = logging.getLogger(__name__)

DEFAULT_CHROMA_DIR = "~/.local/share/rag-mcp"


@dataclass
class CollectionInfo:
    name: str
    count: int


@dataclass
class DocumentInfo:
    source: str
    filename: str
    chunk_count: int
    file_type: str


@dataclass
class ChunkInfo:
    id: str
    content: str
    metadata: dict[str, Any]


class ChromaReader:
    """Read-only ChromaDB query interface."""

    def __init__(self, persist_dir: str | None = None) -> None:
        self.persist_dir = Path(
            persist_dir or DEFAULT_CHROMA_DIR
        ).expanduser().resolve()
        self._client: chromadb.ClientAPI | None = None

    def _ensure_client(self) -> chromadb.ClientAPI:
        if self._client is None:
            self._client = chromadb.PersistentClient(
                path=str(self.persist_dir)
            )
            logger.info("ChromaReader: connected to %s", self.persist_dir)
        return self._client

    def list_collections(self) -> list[CollectionInfo]:
        """List all collections with document counts."""
        client = self._ensure_client()
        collections = client.list_collections()
        infos = []
        for coll in collections:
            name = coll.name if hasattr(coll, "name") else str(coll)
            try:
                count = client.get_collection(name).count()
            except Exception:
                count = 0
            infos.append(CollectionInfo(name=name, count=count))
        return infos

    def get_documents(self, collection_name: str) -> list[DocumentInfo]:
        """List documents in a collection, grouped by source path."""
        client = self._ensure_client()
        try:
            collection = client.get_collection(collection_name)
        except Exception:
            return []

        if collection.count() == 0:
            return []

        # Get all metadatas to group by source.
        data = collection.get(include=["metadatas"])
        metadatas = data.get("metadatas", [])

        # Group by source.
        source_map: dict[str, dict] = {}
        for meta in metadatas:
            if not meta:
                continue
            src = meta.get("source", "unknown")
            if src not in source_map:
                source_map[src] = {
                    "filename": meta.get("filename", Path(src).name),
                    "file_type": meta.get("file_type", ""),
                    "count": 0,
                }
            source_map[src]["count"] += 1

        return [
            DocumentInfo(
                source=src,
                filename=info["filename"],
                chunk_count=info["count"],
                file_type=info["file_type"],
            )
            for src, info in sorted(source_map.items())
        ]

    def get_chunks(
        self, collection_name: str, source: str
    ) -> list[ChunkInfo]:
        """Get all chunks for a specific document."""
        client = self._ensure_client()
        try:
            collection = client.get_collection(collection_name)
        except Exception:
            return []

        data = collection.get(
            where={"source": source},
            include=["documents", "metadatas"],
        )

        ids = data.get("ids", [])
        documents = data.get("documents", [])
        metadatas = data.get("metadatas", [])

        return [
            ChunkInfo(
                id=chunk_id,
                content=doc or "",
                metadata=meta or {},
            )
            for chunk_id, doc, meta in zip(ids, documents, metadatas)
        ]
