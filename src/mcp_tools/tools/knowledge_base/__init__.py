"""Knowledge Base MCP tools — LangChain + ChromaDB implementation.

Five tools are exported:
  - ``kb_ingest``          — load files/directory into a ChromaDB collection
  - ``kb_query``           — semantic search against a collection
  - ``kb_list_collections`` — list all collections with stats
  - ``kb_delete_collection`` — delete a collection
  - ``kb_add_files``       — append files to an existing collection
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
from collections import defaultdict
from pathlib import Path

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.tools.knowledge_base.document_loader import (
    SUPPORTED_EXTENSIONS,
    load_directory,
    load_single_document,
    split_documents,
)
from mcp_tools.tools.knowledge_base.embedding import (
    embed_documents,
    embed_query,
    is_ready,
)
from mcp_tools.tools.knowledge_base.vectorstore import VectorStore

logger = logging.getLogger(__name__)

# Module-level shared state.
_store: VectorStore | None = None
_persist_dir: str | None = None




def _get_store() -> VectorStore:
    global _store
    if _store is None:
        _store = VectorStore(persist_dir=_persist_dir)
    return _store


def set_persist_dir(path: str | None) -> None:
    global _persist_dir, _store
    _persist_dir = path
    _store = None  # Reset so next access uses new path.


def _doc_id(source: str, chunk_index: int) -> str:
    """Generate a deterministic document ID."""
    h = hashlib.md5(source.encode()).hexdigest()[:8]
    return f"{h}_{chunk_index}"


def _file_hash(file_path: str) -> str:
    """Compute MD5 hash of a file's content."""
    h = hashlib.md5()
    with open(file_path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def _tokenize(text: str) -> list[str]:
    """Simple tokenizer for BM25 — keeps code tokens and Chinese chars."""
    import re
    text = text.lower()
    tokens = re.findall(r"[a-z0-9_]+", text)
    chars = re.findall(r"[一-鿿]", text)
    return tokens + chars


def _get_chromadb_data(collection_name: str) -> dict | None:
    """Fetch all documents + metadata + ids from a ChromaDB collection."""
    store = _get_store()
    try:
        client = store._ensure_client()
        collection = client.get_collection(collection_name)
    except Exception:
        return None
    if not collection or collection.count() == 0:
        return None

    data = collection.get(include=["documents", "metadatas"])
    documents = data.get("documents", [])
    ids = data.get("ids", [])
    metadatas = data.get("metadatas", [])
    if not documents:
        return None
    return {"documents": documents, "ids": ids, "metadatas": metadatas}


def _discover_files(directory: str, extensions: set[str] | None = None) -> list[str]:
    """List supported files in a directory (non-loading, non-recursive-safe).

    Returns absolute paths sorted alphabetically.
    """
    from mcp_tools.tools.knowledge_base.document_loader import SUPPORTED_EXTENSIONS

    base = Path(directory).resolve()
    exts = extensions or SUPPORTED_EXTENSIONS
    return sorted(
        str(p) for p in base.rglob("*")
        if p.is_file() and p.suffix.lower() in exts
    )


def _file_types_from_list(file_types: list[str] | None) -> set[str] | None:
    """Convert user-supplied file type list to a set of extensions with dots."""
    if not file_types:
        return None
    return {
        ft if ft.startswith(".") else f".{ft}"
        for ft in file_types
    }


async def _do_ingest(
    path: str,
    collection: str,
    file_types: list[str] | None,
) -> str:
    """Core ingest logic shared by ingest and add_files.

    Skips files whose content hash hasn't changed since last ingest.
    Hash check happens BEFORE loading/chunking to avoid unnecessary work.
    """
    if not is_ready():
        raise ToolError("Embedding model not ready — check DASHSCOPE_API_KEY.")

    target = Path(path).resolve()
    if not target.exists():
        raise ToolError(f"Path not found: {path}")

    store = _get_store()
    extensions = _file_types_from_list(file_types)

    # Resolve collection name for auto mode.
    coll_name = collection
    if collection == "auto":
        coll_name = target.name if target.is_dir() else target.stem

    # --- Step 1: Discover files and compute hashes BEFORE loading ---
    if target.is_file():
        source_files = [str(target)]
    else:
        source_files = _discover_files(str(target), extensions)

    if not source_files:
        return f"No supported files found at {path}"

    # Compute current hash for each file (threaded to avoid blocking).
    current_hashes: dict[str, str] = {}
    for src in source_files:
        current_hashes[src] = await asyncio.to_thread(_file_hash, src)

    logger.info(
        "Hash check: %d files, sources=%s",
        len(current_hashes), list(current_hashes.keys()),
    )

    # Check existing hashes in collection.
    existing_hashes = await asyncio.to_thread(
        store.get_file_hashes, coll_name, list(current_hashes.keys())
    )

    logger.info(
        "Existing hashes in '%s': %d entries, keys=%s",
        coll_name, len(existing_hashes), list(existing_hashes.keys()),
    )

    # Determine which files are new or changed.
    new_or_changed: list[str] = []
    skipped = 0
    for src, h in current_hashes.items():
        existing_h = existing_hashes.get(src)
        if existing_h == h:
            skipped += 1
            logger.info("SKIP (unchanged): %s", src)
        else:
            new_or_changed.append(src)
            logger.info("PROCESS (new/changed): %s (existing=%s, current=%s)", src, existing_h, h)

    if not new_or_changed:
        return f"所有文件未变更，跳过（{skipped} 个文件已是最新）"

    # --- Step 2: Load and split ONLY new/changed files ---
    docs = []
    for src in new_or_changed:
        docs.extend(load_single_document(src))

    if not docs:
        return f"Files found but no content extracted from {path}"

    chunks = split_documents(docs)
    if not chunks:
        return f"Files found but no content extracted from {path}"

    # Group chunks by source file.
    chunks_to_process = []
    for chunk in chunks:
        src = chunk.metadata.get("source", "")
        if src in new_or_changed:
            chunks_to_process.append(chunk)

    if not chunks_to_process:
        return f"所有文件未变更，跳过（{skipped} 个文件已是最新）"

    # Embed FIRST (before deleting), so if embedding fails, old data survives.
    texts = [c.page_content for c in chunks_to_process]
    embeddings = await embed_documents(texts)

    # Prepare metadata and IDs.
    metadatas = []
    ids = []
    chunk_counter: dict[str, int] = defaultdict(int)
    for chunk in chunks_to_process:
        src = chunk.metadata.get("source", "")
        idx = chunk_counter[src]
        chunk_counter[src] += 1

        meta = {
            "source": src,
            "filename": chunk.metadata.get("filename", ""),
            "file_type": chunk.metadata.get("file_type", ""),
            "file_hash": current_hashes.get(src, ""),
        }
        page = chunk.metadata.get("page")
        if page is not None:
            meta["page"] = page
        metadatas.append(meta)
        ids.append(_doc_id(src, idx))

    # Delete old chunks for changed files (not new ones).
    for src in new_or_changed:
        if src in existing_hashes:
            await asyncio.to_thread(store.delete_by_source, coll_name, src)

    # Store new chunks in ChromaDB.
    await asyncio.to_thread(
        store.add_documents,
        collection_name=coll_name,
        documents=texts,
        embeddings=embeddings,
        metadatas=metadatas,
        ids=ids,
    )


    parts = [f"已入库 {len(new_or_changed)} 个文件，{len(chunks_to_process)} 个文本块"]
    if skipped > 0:
        parts.append(f"（跳过 {skipped} 个未变更文件）")
    parts.append(f"到 collection '{coll_name}'")
    return "".join(parts)


def register(mcp: FastMCP) -> None:
    """Register all KB tools on the FastMCP instance."""

    @mcp.tool(name="kb_ingest")
    async def kb_ingest(
        path: str,
        collection: str = "auto",
        file_types: list[str] | None = None,
    ) -> str:
        """将本地文件或目录导入向量知识库。

        Args:
            path: 文件或目录的绝对路径
            collection: 知识库名称（默认使用目录名）
            file_types: 要处理的文件扩展名，默认 [md,txt,pdf,docx]
        """
        try:
            return await _do_ingest(path, collection, file_types)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"Ingest failed: {exc}") from exc

    @mcp.tool(name="kb_query")
    async def kb_query(
        question: str,
        collection: str = "default",
        top_k: int = 5,
    ) -> str:
        """在指定知识库中混合检索相关文档片段（语义 + BM25 关键词）。

        Args:
            question: 自然语言查询
            collection: 知识库名称
            top_k: 返回结果数量
        """
        if not is_ready():
            raise ToolError("Embedding model not ready — check DASHSCOPE_API_KEY.")

        try:
            store = _get_store()

            # 1. Vector search via ChromaDB.
            query_vec = await embed_query(question)
            vec_results = await asyncio.to_thread(
                store.query,
                collection_name=collection,
                query_embedding=query_vec,
                n_results=top_k * 3,
            )

            vec_ids = vec_results.get("ids", [[]])[0] if vec_results.get("ids") else []
            vec_docs = vec_results.get("documents", [[]])[0] if vec_results.get("documents") else []
            vec_dists = vec_results.get("distances", [[]])[0] if vec_results.get("distances") else []
            vec_metas = vec_results.get("metadatas", [[]])[0] if vec_results.get("metadatas") else []

            # 2. BM25 keyword search via LangChain.
            query_tokens = _tokenize(question)
            bm25_ids_set: set[str] = set()
            bm25_results: list[tuple[str, float, str, dict]] = []  # (id, score, doc, meta)

            data = await asyncio.to_thread(
                _get_chromadb_data, collection
            )
            if data:
                from langchain_community.retrievers import BM25Retriever
                from langchain_core.documents import Document as LCDocument

                lc_docs = [
                    LCDocument(page_content=doc, metadata=meta or {})
                    for doc, meta in zip(data["documents"], data["metadatas"])
                ]
                bm25 = BM25Retriever.from_documents(lc_docs)
                bm25.k = top_k * 3

                bm25_lc_results = await bm25.ainvoke(question)
                seen = set()
                for r in bm25_lc_results:
                    cid = data["ids"][lc_docs.index(r)] if hasattr(r, "page_content") and hasattr(r, "metadata") else ""
                    if cid and cid not in seen:
                        seen.add(cid)
                        bm25_ids_set.add(cid)
                        bm25_results.append((
                            cid,
                            1.0,  # BM25 gives no normalized score
                            r.page_content,
                            r.metadata,
                        ))

            # 3. RRF merge (custom — simple and direct).
            rrf_k = 60
            merged: dict[str, dict] = {}

            for rank, cid in enumerate(vec_ids):
                if rank < len(vec_ids):
                    merged[cid] = merged.get(cid, {"rrf": 0, "doc": "", "dist": 0, "meta": {}})
                    merged[cid]["rrf"] += 1.0 / (rrf_k + rank + 1)
                    merged[cid]["doc"] = vec_docs[rank] if rank < len(vec_docs) else ""
                    merged[cid]["dist"] = vec_dists[rank] if rank < len(vec_dists) else 0
                    merged[cid]["meta"] = vec_metas[rank] if rank < len(vec_metas) else {}

            for rank, (cid, _, doc, meta) in enumerate(bm25_results):
                merged[cid] = merged.get(cid, {"rrf": 0, "doc": doc, "dist": 0, "meta": meta})
                merged[cid]["rrf"] += 1.0 / (rrf_k + rank + 1)

            if not merged:
                return f"No results found in collection '{collection}'."

            ranked = sorted(merged.items(), key=lambda x: -x[1]["rrf"])[:top_k]

            lines = [f"Top {len(ranked)} results for: {question}", ""]
            for i, (cid, info) in enumerate(ranked, 1):
                score = round(1.0 - info["dist"] / 2.0, 4) if info["dist"] else 0.5
                source_type = info["meta"].get("source_type", "") if info["meta"] else ""
                source = info["meta"].get("source", "") if info["meta"] else ""
                tag = f" [{source_type}]" if source_type else ""
                lines.append(f"{i}. [similarity: {score}]{tag} {source}")
                doc_preview = info['doc'][:300].strip('\r\n')
                lines.append(f"   {doc_preview}")
                lines.append("")

            return "\n".join(lines)

        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"Query failed: {exc}") from exc

    @mcp.tool(name="kb_list_collections")
    async def kb_list_collections() -> str:
        """列出所有已创建的知识库及其统计信息。"""
        try:
            store = _get_store()
            collections = await asyncio.to_thread(store.list_collections)
        except Exception as exc:
            raise ToolError(f"List collections failed: {exc}") from exc

        if not collections:
            return "No collections found."

        lines = ["Collections:", ""]
        for coll in collections:
            lines.append(f"- {coll.name}: {coll.count} documents")
        return "\n".join(lines)

    @mcp.tool(name="kb_delete_collection")
    async def kb_delete_collection(collection: str) -> str:
        """删除指定知识库（不可恢复）。

        Args:
            collection: 要删除的知识库名称
        """
        try:
            store = _get_store()
            deleted = await asyncio.to_thread(store.delete_collection, collection)
        except Exception as exc:
            raise ToolError(f"Delete failed: {exc}") from exc

        if deleted:
            return f"Collection '{collection}' deleted."
        return f"Collection '{collection}' not found."

    @mcp.tool(name="kb_add_files")
    async def kb_add_files(
        path: str,
        collection: str,
        file_types: list[str] | None = None,
    ) -> str:
        """向已有知识库追加新文件。

        Args:
            path: 文件或目录路径
            collection: 目标知识库名称
            file_types: 要处理的文件扩展名
        """
        try:
            return await _do_ingest(path, collection, file_types)
        except ToolError:
            raise
        except Exception as exc:
            raise ToolError(f"Add files failed: {exc}") from exc

    @mcp.tool(name="kb_delete_document")
    async def kb_delete_document(
        collection: str,
        source: str,
    ) -> str:
        """删除知识库中的指定文档及其所有片段。

        Args:
            collection: 知识库名称
            source: 文档的源文件路径（绝对路径）
        """
        try:
            store = _get_store()
            deleted = await asyncio.to_thread(
                store.delete_by_source, collection, source
            )
        except Exception as exc:
            raise ToolError(f"Delete document failed: {exc}") from exc

        if deleted > 0:
            return f"Deleted {deleted} chunks for '{source}' in '{collection}'."
        return f"No chunks found for '{source}' in '{collection}'."

    @mcp.tool(name="kb_update_chunk")
    async def kb_update_chunk(
        collection: str,
        chunk_id: str,
        new_content: str,
    ) -> str:
        """修改知识库中指定片段的内容。

        Args:
            collection: 知识库名称
            chunk_id: 片段 ID
            new_content: 新的片段内容
        """
        if not is_ready():
            raise ToolError("Embedding model not ready — check DASHSCOPE_API_KEY.")

        try:
            # Re-embed the new content.
            embeddings = await embed_documents([new_content])
            store = _get_store()

            def _update():
                client = store._ensure_client()
                coll = client.get_collection(collection)
                coll.update(
                    ids=[chunk_id],
                    documents=[new_content],
                    embeddings=embeddings[0],
                )

            await asyncio.to_thread(_update)
        except Exception as exc:
            raise ToolError(f"Update chunk failed: {exc}") from exc

        return f"Updated chunk '{chunk_id}' in '{collection}'."
