"""Document indexer — scan, chunk, embed, and store in the vector DB."""

from __future__ import annotations

import logging
import os
from pathlib import Path

from mcp_tools.tools.knowledge_base.embedding import chunk_text, embed, is_ready
from mcp_tools.tools.knowledge_base.vectordb import VectorDB

logger = logging.getLogger(__name__)

# Extensions we know how to parse.
_TEXT_EXTENSIONS = {".md", ".txt", ".docx"}


def _iter_text_files(directory: str) -> list[Path]:
    """Return all supported text files under *directory*, recursively."""
    base = Path(directory).resolve(strict=True)
    files: list[Path] = []
    for entry in base.rglob("*"):
        if entry.is_file() and entry.suffix.lower() in _TEXT_EXTENSIONS:
            files.append(entry)
    return files


def _read_docx(path: Path) -> str:
    """Extract plain text from a .docx file."""
    from docx import Document

    doc = Document(str(path))
    return "\n\n".join(p.text for p in doc.paragraphs)


def _read_file(path: Path) -> str:
    """Read a text file, dispatching by extension."""
    suffix = path.suffix.lower()
    if suffix == ".docx":
        return _read_docx(path)
    # md / txt — assume UTF-8, fall back to latin-1.
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return path.read_text(encoding="latin-1")


async def build_index(
    directory: str,
    db: VectorDB,
    chunk_size: int = 2000,
) -> dict:
    """Scan *directory*, chunk documents, embed, and store in *db*.

    Returns a summary dict with counts of files, chunks, and documents
    indexed.

    Raises:
        RuntimeError: If the embedding model is not ready.
    """
    if not is_ready():
        raise RuntimeError("索引构建中，请稍后重试...")

    files = _iter_text_files(directory)
    if not files:
        return {"files_scanned": 0, "chunks_indexed": 0, "documents": []}

    all_chunks: list[str] = []
    chunk_sources: list[str] = []  # filename per chunk

    for file in files:
        try:
            text = _read_file(file)
        except Exception:
            logger.warning("Skipping unreadable file '%s'", file)
            continue

        chunks = chunk_text(text, chunk_size)
        relative = file.relative_to(Path(directory).resolve())
        for c in chunks:
            all_chunks.append(c)
            chunk_sources.append(str(relative))

    if not all_chunks:
        return {"files_scanned": len(files), "chunks_indexed": 0, "documents": []}

    # Build index.
    vectors = await embed(all_chunks)
    dim = vectors.shape[1]

    # Re-initialise DB with the correct dimension.
    db.init(dim=dim, max_elements=max(100_000, len(all_chunks)))
    ids = list(range(len(all_chunks)))
    db.add(ids, vectors)

    logger.info(
        "Indexed %d chunks from %d files (dim=%d)", len(all_chunks), len(files), dim
    )

    return {
        "files_scanned": len(files),
        "chunks_indexed": len(all_chunks),
        "documents": list(set(chunk_sources)),
        "chunk_sources": chunk_sources,
    }
