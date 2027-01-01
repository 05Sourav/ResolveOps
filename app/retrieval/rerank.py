from dataclasses import dataclass
from typing import Protocol
from uuid import UUID


@dataclass(frozen=True)
class RetrievedChunk:
    id: UUID
    source_file: str
    section: str
    chunk_index: int
    content: str
    score: float
    retrieval_method: str


class Reranker(Protocol):
    """Swappable reranker interface applied after hybrid candidate fusion."""

    def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        top_k: int = 3,
    ) -> list[RetrievedChunk]: ...


class NoOpReranker:
    """Preserves the fused ranking order without making external API calls."""

    def rerank(
        self,
        query: str,
        candidates: list[RetrievedChunk],
        top_k: int = 3,
    ) -> list[RetrievedChunk]:
        return candidates[:top_k]
