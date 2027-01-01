"""Policy Markdown ingestion into Postgres policy_chunks.

Splits files by `##` heading, generates one embedding per chunk, tracks
`embedding_model` to prevent mixing vector spaces, and removes chunks for
deleted sections.
"""

from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import PolicyChunk
from app.db.session import SessionLocal
from app.retrieval.embeddings import EmbeddingProvider, get_embedding_provider

POLICIES_DIR = Path("data/policies")
MAX_WORDS_PER_CHUNK = 500


@dataclass(frozen=True)
class PolicySectionChunk:
    source_file: str
    section: str
    chunk_index: int
    content: str


def split_policy_markdown(source_file: str, markdown_text: str) -> list[PolicySectionChunk]:
    """Split a policy document into heading-based chunks (sub-splitting long sections)."""
    sections: list[tuple[str, list[str]]] = []
    current_section: str | None = None
    buffer: list[str] = []

    for line in markdown_text.splitlines():
        if line.startswith("## "):
            if current_section is not None:
                sections.append((current_section, buffer))
            current_section = line.removeprefix("## ").strip()
            buffer = []
        elif current_section is not None:
            buffer.append(line)

    if current_section is not None:
        sections.append((current_section, buffer))

    chunks: list[PolicySectionChunk] = []
    for section, lines in sections:
        body = "\n".join(lines).strip()
        if not body:
            continue

        paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
        chunk_parts: list[str] = []
        word_count = 0
        chunk_index = 0

        for para in paragraphs:
            para_words = len(para.split())
            if chunk_parts and word_count + para_words > MAX_WORDS_PER_CHUNK:
                chunks.append(
                    PolicySectionChunk(
                        source_file=source_file,
                        section=section,
                        chunk_index=chunk_index,
                        content="\n\n".join(chunk_parts),
                    )
                )
                chunk_index += 1
                chunk_parts = []
                word_count = 0

            chunk_parts.append(para)
            word_count += para_words

        if chunk_parts:
            chunks.append(
                PolicySectionChunk(
                    source_file=source_file,
                    section=section,
                    chunk_index=chunk_index,
                    content="\n\n".join(chunk_parts),
                )
            )

    return chunks


def load_policy_chunks(policies_dir: Path = POLICIES_DIR) -> list[PolicySectionChunk]:
    """Parse all *.md policy files in sorted order."""
    all_chunks: list[PolicySectionChunk] = []
    for path in sorted(policies_dir.glob("*.md")):
        all_chunks.extend(split_policy_markdown(path.name, path.read_text(encoding="utf-8")))
    return all_chunks


def ingest_policies(
    db: Session,
    embedder: EmbeddingProvider,
    policies_dir: Path = POLICIES_DIR,
    *,
    allow_model_switch: bool = False,
) -> dict[str, int | str]:
    """Upsert policy chunks with one embedding each and prune deleted sections."""
    existing_models = {
        m
        for m in db.scalars(
            select(PolicyChunk.embedding_model).where(PolicyChunk.embedding_model.is_not(None))
        ).all()
        if m
    }
    conflicting = existing_models - {embedder.model_name}
    if conflicting and not allow_model_switch:
        raise ValueError(
            f"Refusing to mix embedding models in policy_chunks: existing={sorted(conflicting)}, "
            f"incoming={embedder.model_name!r}. Pass allow_model_switch=True to replace all."
        )

    chunks = load_policy_chunks(policies_dir)
    active_keys = {(c.source_file, c.section, c.chunk_index) for c in chunks}

    for chunk in chunks:
        vector = embedder.embed_document(chunk.section, chunk.content)
        stmt = (
            insert(PolicyChunk)
            .values(
                id=uuid4(),
                source_file=chunk.source_file,
                section=chunk.section,
                chunk_index=chunk.chunk_index,
                content=chunk.content,
                embedding=vector,
                embedding_model=embedder.model_name,
            )
            .on_conflict_do_update(
                constraint="uq_policy_chunks_source_section_idx",
                set_={
                    "content": chunk.content,
                    "embedding": vector,
                    "embedding_model": embedder.model_name,
                },
            )
        )
        db.execute(stmt)

    # Remove chunks whose source file, section, or chunk_index no longer exists on disk.
    removed = 0
    existing_rows = db.scalars(select(PolicyChunk)).all()
    stale_ids = [
        row.id
        for row in existing_rows
        if (row.source_file, row.section, row.chunk_index) not in active_keys
    ]
    if stale_ids:
        db.execute(delete(PolicyChunk).where(PolicyChunk.id.in_(stale_ids)))
        removed = len(stale_ids)

    db.commit()
    return {
        "embedding_model": embedder.model_name,
        "upserted": len(chunks),
        "removed": removed,
        "total": db.query(PolicyChunk).count(),
    }


def main() -> None:
    embedder = get_embedding_provider()
    with SessionLocal() as db:
        summary = ingest_policies(db, embedder)
    print(f"Policy ingest complete: {summary}")


if __name__ == "__main__":
    main()
