"""Knowledge Base MCP tools — registration and handlers.

Five tools are exported:
  - ``kb_search``        — semantic search against the vector store
  - ``kb_build_index``    — scan a directory and build/rebuild the index
  - ``kb_list_files``    — list files in the KB directory (tree, max 5 levels)
  - ``kb_read_file``     — read a file from the KB
  - ``kb_append_file``   — append content to a file in the KB
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mcp_tools.tools.knowledge_base import files
from mcp_tools.tools.knowledge_base.indexer import build_index as _build_index
from mcp_tools.tools.knowledge_base.search import search as _search
from mcp_tools.tools.knowledge_base.vectordb import VectorDB

logger = logging.getLogger(__name__)


@dataclass
class KBState:
    """Mutable state shared across handlers."""

    db: VectorDB = field(default_factory=VectorDB)
    documents: list[str] = field(default_factory=list)
    source_map: dict[int, str] = field(default_factory=dict)
    base_dir: str = "."


_state = KBState()


def set_base_dir(path: str) -> None:
    _state.base_dir = path


def register(mcp: FastMCP) -> None:
    """Register all KB tools on the FastMCP instance."""

    @mcp.tool(name="kb_search")
    async def kb_search(query: str, top_k: int = 5) -> str:
        """Semantic search over the knowledge base index.

        Args:
            query: Natural-language query.
            top_k: Number of results (default 5).
        """
        try:
            results = await _search(
                query,
                db=_state.db,
                documents=_state.documents,
                source_map=_state.source_map,
                top_k=top_k,
            )
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc

        if not results:
            return "No results found. Build the index first with kb_build_index."

        lines = [f"Top {len(results)} results for: {query}", ""]
        for i, r in enumerate(results, 1):
            lines.append(f"{i}. Score: {r.score}")
            if r.source:
                lines.append(f"   Source: {r.source}")
            lines.append(f"   {r.text[:300]}")
            lines.append("")
        return "\n".join(lines)

    @mcp.tool(name="kb_build_index")
    async def kb_build_index(directory: str = ".") -> str:
        """Scan a directory, chunk documents, and build the vector index.

        Args:
            directory: Directory to scan (relative to KB root).
        """
        try:
            summary = await _build_index(
                directory,
                db=_state.db,
            )
        except RuntimeError as exc:
            raise ToolError(str(exc)) from exc

        # Update shared state.
        _state.documents = summary.get("chunk_sources", [])
        _state.source_map = dict(enumerate(_state.documents))

        return (
            f"Indexing complete: {summary['files_scanned']} files scanned, "
            f"{summary['chunks_indexed']} chunks indexed."
        )

    @mcp.tool(name="kb_list_files")
    async def kb_list_files(directory: str = ".") -> str:
        """List files in the KB directory as a tree (max 5 levels).

        Args:
            directory: Subdirectory to list (default: KB root).
        """
        try:
            tree = files.list_files(directory, base_dir=_state.base_dir)
        except PermissionError as exc:
            raise ToolError(str(exc)) from exc
        return tree

    @mcp.tool(name="kb_read_file")
    async def kb_read_file(path: str) -> str:
        """Read a file from the KB directory.

        Args:
            path: Relative path to the file.
        """
        try:
            content = files.read_file(path, base_dir=_state.base_dir)
        except (PermissionError, FileNotFoundError, IsADirectoryError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return content

    @mcp.tool(name="kb_append_file")
    async def kb_append_file(path: str, content: str) -> str:
        """Append text to a file in the KB directory.

        Creates the file if it does not exist.

        Args:
            path: Relative path to the file.
            content: Text content to append.
        """
        try:
            result = files.append_file(path, content, base_dir=_state.base_dir)
        except (PermissionError, ValueError) as exc:
            raise ToolError(str(exc)) from exc
        return result
