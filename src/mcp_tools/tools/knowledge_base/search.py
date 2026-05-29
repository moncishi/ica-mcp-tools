"""Semantic search over the vector store."""

from __future__ import annotations

from dataclasses import dataclass, field

from mcp_tools.tools.knowledge_base.embedding import embed, is_ready
from mcp_tools.tools.knowledge_base.vectordb import VectorDB


@dataclass
class SearchResult:
    text: str
    score: float
    source: str = ""


async def search(
    query: str,
    db: VectorDB,
    documents: list[str],
    source_map: dict[int, str] | None = None,
    top_k: int = 5,
) -> list[SearchResult]:
    """Run a semantic search against *db*.

    Args:
        query: Natural-language query string.
        db: Initialised VectorDB instance.
        documents: All chunk texts indexed (parallel to *db* IDs).
        source_map: Optional mapping from chunk ID to source filename.
        top_k: Maximum results to return.

    Returns:
        List of ``SearchResult`` ordered by descending relevance.
    """
    if not is_ready():
        raise RuntimeError("索引构建中，请稍后重试...")

    if not db.is_initialized or db.element_count == 0:
        return []

    query_vec = await embed(query)
    query_vec_flat = query_vec[0]

    ids, distances = db.search(query_vec_flat, k=min(top_k, db.element_count))

    results: list[SearchResult] = []
    for idx, dist in zip(ids, distances):
        # hnswlib cosine distance is in [0, 2]; convert to similarity.
        score = round(float(1.0 - dist / 2.0), 4)

        text = documents[idx] if 0 <= idx < len(documents) else ""
        source = source_map.get(idx, "") if source_map else ""

        results.append(SearchResult(text=text, score=score, source=source))

    return results
