"""Knowledge base API routes.

Read operations: direct ChromaDB queries (read-only).
Write operations: HTTP calls to FastMCP tools.
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

kb_bp = Blueprint("kb", __name__, url_prefix="/api/kb")


def _get_reader():
    """Get ChromaDB reader from app config."""
    from flask import current_app
    return current_app.config["CHROMA_READER"]


def _get_mcp_client():
    """Get MCP client from app config."""
    from flask import current_app
    return current_app.config["MCP_CLIENT"]


# ---- Read operations (direct ChromaDB) ----


@kb_bp.route("/collections", methods=["GET"])
def list_collections():
    """List all collections with document counts."""
    try:
        reader = _get_reader()
        collections = reader.list_collections()
        return jsonify({
            "collections": [
                {"name": c.name, "count": c.count}
                for c in collections
            ]
        })
    except Exception as exc:
        logger.exception("list_collections failed")
        return jsonify({"error": str(exc)}), 500


@kb_bp.route("/collections/<name>", methods=["GET"])
def get_collection_docs(name: str):
    """Get document list for a collection."""
    try:
        reader = _get_reader()
        docs = reader.get_documents(name)
        return jsonify({
            "collection": name,
            "documents": [
                {
                    "source": d.source,
                    "filename": d.filename,
                    "chunk_count": d.chunk_count,
                    "file_type": d.file_type,
                }
                for d in docs
            ],
        })
    except Exception as exc:
        logger.exception("get_collection_docs failed")
        return jsonify({"error": str(exc)}), 500


@kb_bp.route("/chunks", methods=["GET"])
def get_chunks():
    """Get chunks for a specific document.

    Query params: collection, source
    """
    collection = request.args.get("collection", "")
    source = request.args.get("source", "")

    if not collection or not source:
        return jsonify({"error": "collection and source are required"}), 400

    try:
        reader = _get_reader()
        chunks = reader.get_chunks(collection, source)
        return jsonify({
            "collection": collection,
            "source": source,
            "chunks": [
                {
                    "id": c.id,
                    "content": c.content,
                    "metadata": c.metadata,
                }
                for c in chunks
            ],
        })
    except Exception as exc:
        logger.exception("get_chunks failed")
        return jsonify({"error": str(exc)}), 500


@kb_bp.route("/debug/<collection>", methods=["GET"])
def debug_collection(collection: str):
    """Debug: show raw metadata for a collection."""
    try:
        reader = _get_reader()
        client = reader._ensure_client()
        coll = client.get_collection(collection)
        data = coll.get(include=["metadatas"], limit=20)
        metadatas = data.get("metadatas", [])
        # Count unique sources
        sources = {}
        for meta in metadatas:
            src = (meta or {}).get("source", "N/A")
            sources[src] = sources.get(src, 0) + 1
        return jsonify({
            "total": coll.count(),
            "sample_count": len(metadatas),
            "unique_sources": len(sources),
            "source_counts": sources,
            "sample_metadatas": metadatas[:5],
        })
    except Exception as exc:
        return jsonify({"error": str(exc)}), 500


# ---- Write operations (HTTP calls to MCP) ----


@kb_bp.route("/ingest/file", methods=["POST"])
def ingest_file():
    """Upload a file and ingest into knowledge base."""
    file = request.files.get("file")
    collection = request.form.get("collection", "auto")

    if not file:
        return jsonify({"error": "No file provided"}), 400

    filename = file.filename or "upload"
    content = file.read()

    if not content:
        return jsonify({"error": "Empty file"}), 400

    suffix = Path(filename).suffix or ".txt"
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=suffix, dir="/tmp")
    try:
        with os.fdopen(tmp_fd, "wb") as f:
            f.write(content)

        mcp_client = _get_mcp_client()
        result = mcp_client.call_tool("kb_ingest", {
            "path": tmp_path,
            "collection": collection,
        })
        return jsonify({"ok": True, "result": result})
    except Exception as exc:
        logger.exception("ingest_file failed")
        return jsonify({"ok": False, "error": str(exc)}), 500
    finally:
        os.unlink(tmp_path)


@kb_bp.route("/ingest/snippet", methods=["POST"])
def ingest_snippet():
    """Submit a text snippet and ingest into knowledge base."""
    body = request.get_json(silent=True) or {}
    title = body.get("title", "").strip()
    content = body.get("content", "").strip()
    collection = body.get("collection", "snippets").strip()

    if not content:
        return jsonify({"error": "content is required"}), 400

    md_content = f"# {title}\n\n{content}" if title else content
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".md", dir="/tmp")
    try:
        with os.fdopen(tmp_fd, "w", encoding="utf-8") as f:
            f.write(md_content)

        mcp_client = _get_mcp_client()
        result = mcp_client.call_tool("kb_ingest", {
            "path": tmp_path,
            "collection": collection,
        })
        return jsonify({"ok": True, "result": result})
    except Exception as exc:
        logger.exception("ingest_snippet failed")
        return jsonify({"ok": False, "error": str(exc)}), 500
    finally:
        os.unlink(tmp_path)


@kb_bp.route("/documents", methods=["DELETE"])
def delete_document():
    """Delete a document and all its chunks from a collection."""
    collection = request.args.get("collection", "")
    source = request.args.get("source", "")

    if not collection or not source:
        return jsonify({"error": "collection and source are required"}), 400

    try:
        mcp_client = _get_mcp_client()
        result = mcp_client.call_tool("kb_delete_document", {
            "collection": collection,
            "source": source,
        })
        return jsonify({"ok": True, "result": result})
    except Exception as exc:
        logger.exception("delete_document failed")
        return jsonify({"ok": False, "error": str(exc)}), 500


@kb_bp.route("/chunks/<chunk_id>", methods=["PUT"])
def update_chunk(chunk_id: str):
    """Update a chunk's content."""
    body = request.get_json(silent=True) or {}
    new_content = body.get("content", "").strip()
    collection = body.get("collection", "")

    if not new_content:
        return jsonify({"error": "content is required"}), 400
    if not collection:
        return jsonify({"error": "collection is required"}), 400

    try:
        mcp_client = _get_mcp_client()
        result = mcp_client.call_tool("kb_update_chunk", {
            "collection": collection,
            "chunk_id": chunk_id,
            "new_content": new_content,
        })
        return jsonify({"ok": True, "result": result})
    except Exception as exc:
        logger.exception("update_chunk failed")
        return jsonify({"ok": False, "error": str(exc)}), 500
