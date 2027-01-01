import re

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import PolicyChunk
from app.retrieval.embeddings import EmbeddingProvider
from app.retrieval.rerank import NoOpReranker, Reranker, RetrievedChunk

_WORD_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "can",
        "do",
        "for",
        "from",
        "get",
        "have",
        "hi",
        "how",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "just",
        "me",
        "my",
        "no",
        "not",
        "of",
        "on",
        "or",
        "our",
        "please",
        "should",
        "so",
        "that",
        "the",
        "their",
        "this",
        "to",
        "was",
        "we",
        "what",
        "when",
        "which",
        "why",
        "with",
        "would",
        "you",
        "your",
    }
)

RRF_K = 60


def build_or_tsquery_string(query: str) -> str:
    """Build an OR-joined Postgres tsquery string so long tickets don't require every word."""
    tokens: list[str] = []
    seen: set[str] = set()
    for word in _WORD_RE.findall(query.lower()):
        if len(word) < 2 or word in _STOPWORDS or word in seen:
            continue
        seen.add(word)
        tokens.append(word)
    return " | ".join(tokens)


def _ensure_compatible_embedding_model(db: Session, expected_model: str) -> None:
    existing_models = {
        m
        for m in db.scalars(
            select(PolicyChunk.embedding_model).where(PolicyChunk.embedding_model.is_not(None))
        ).all()
        if m
    }
    if existing_models and existing_models != {expected_model}:
        raise ValueError(
            f"Vector space mismatch in policy_chunks: stored={sorted(existing_models)}, "
            f"query_model={expected_model!r}. Never mix mock and real embeddings."
        )


def vector_search(
    db: Session,
    query: str,
    embedder: EmbeddingProvider,
    top_k: int = 10,
) -> list[RetrievedChunk]:
    """Search policy_chunks using pgvector cosine distance on matching embedding_model."""
    _ensure_compatible_embedding_model(db, embedder.model_name)
    query_vec = embedder.embed_query(query)
    distance = PolicyChunk.embedding.cosine_distance(query_vec).label("distance")

    stmt = (
        select(PolicyChunk, distance)
        .where(
            PolicyChunk.embedding.is_not(None),
            PolicyChunk.embedding_model == embedder.model_name,
        )
        .order_by(distance.asc())
        .limit(top_k)
    )
    rows = db.execute(stmt).all()
    return [
        RetrievedChunk(
            id=chunk.id,
            source_file=chunk.source_file,
            section=chunk.section,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
            score=float(1.0 - dist),
            retrieval_method="vector",
        )
        for chunk, dist in rows
    ]


def keyword_search(
    db: Session,
    query: str,
    top_k: int = 10,
) -> list[RetrievedChunk]:
    """Full-text search using OR-joined terms so long messages match partial overlaps."""
    tsquery_str = build_or_tsquery_string(query)
    if not tsquery_str:
        return []

    tsquery = func.to_tsquery("english", tsquery_str)
    rank = func.ts_rank_cd(PolicyChunk.content_tsv, tsquery).label("rank")

    stmt = (
        select(PolicyChunk, rank)
        .where(PolicyChunk.content_tsv.op("@@")(tsquery))
        .order_by(rank.desc())
        .limit(top_k)
    )
    rows = db.execute(stmt).all()
    return [
        RetrievedChunk(
            id=chunk.id,
            source_file=chunk.source_file,
            section=chunk.section,
            chunk_index=chunk.chunk_index,
            content=chunk.content,
            score=float(score),
            retrieval_method="keyword",
        )
        for chunk, score in rows
    ]


def reciprocal_rank_fusion(
    ranked_lists: list[list[RetrievedChunk]],
    *,
    k: int = RRF_K,
) -> list[RetrievedChunk]:
    """Merge ranked candidate lists using Reciprocal Rank Fusion."""
    scores: dict[object, float] = {}
    chunks_by_id: dict[object, RetrievedChunk] = {}

    for results in ranked_lists:
        for rank_idx, item in enumerate(results, start=1):
            scores[item.id] = scores.get(item.id, 0.0) + 1.0 / (k + rank_idx)
            chunks_by_id.setdefault(item.id, item)

    ordered = sorted(scores.items(), key=lambda pair: pair[1], reverse=True)
    return [
        RetrievedChunk(
            id=chunks_by_id[chunk_id].id,
            source_file=chunks_by_id[chunk_id].source_file,
            section=chunks_by_id[chunk_id].section,
            chunk_index=chunks_by_id[chunk_id].chunk_index,
            content=chunks_by_id[chunk_id].content,
            score=rrf_score,
            retrieval_method="hybrid",
        )
        for chunk_id, rrf_score in ordered
    ]


def hybrid_search(
    db: Session,
    query: str,
    embedder: EmbeddingProvider,
    reranker: Reranker | None = None,
    *,
    top_k: int = 3,
    candidate_k: int = 10,
) -> list[RetrievedChunk]:
    """Combine vector and keyword search with RRF, then apply reranker."""
    vec_hits = vector_search(db, query, embedder, top_k=candidate_k)
    kw_hits = keyword_search(db, query, top_k=candidate_k)
    fused = reciprocal_rank_fusion([vec_hits, kw_hits])
    active_reranker = reranker or NoOpReranker()
    return active_reranker.rerank(query, fused, top_k=top_k)
