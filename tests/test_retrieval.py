import json
from pathlib import Path

import pytest
from sqlalchemy import delete, select

from app.db.models import PolicyChunk
from app.db.session import SessionLocal
from app.retrieval.embeddings import (
    MOCK_EMBEDDING_MODEL,
    MockEmbeddingProvider,
    format_document_input,
    format_query_input,
)
from app.retrieval.ingest import ingest_policies, split_policy_markdown
from app.retrieval.rerank import NoOpReranker
from app.retrieval.search import (
    build_or_tsquery_string,
    hybrid_search,
    keyword_search,
    vector_search,
)

POLICIES_DIR = Path("data/policies")
PARAPHRASED_FILE = Path("evals/retrieval_queries_paraphrased.json")


@pytest.fixture(autouse=True)
def clean_policy_chunks():
    with SessionLocal() as db:
        db.execute(delete(PolicyChunk))
        db.commit()
    yield
    with SessionLocal() as db:
        db.execute(delete(PolicyChunk))
        db.commit()


def test_task_prefix_formatting() -> None:
    assert (
        format_document_input("Refunds", "Within 14 days")
        == "title: Refunds | text: Within 14 days"
    )
    assert (
        format_query_input("Can I get a refund?")
        == "task: search result | query: Can I get a refund?"
    )


def test_paraphrased_queries_valid_and_reference_real_sections() -> None:
    items = json.loads(PARAPHRASED_FILE.read_text(encoding="utf-8"))
    assert len(items) == 10
    seen_ids: set[str] = set()
    for item in items:
        assert item["id"] not in seen_ids
        seen_ids.add(item["id"])
        policy_path = POLICIES_DIR / item["expected_policy_file"]
        assert policy_path.is_file()
        headings = {
            line.removeprefix("## ").strip()
            for line in policy_path.read_text(encoding="utf-8").splitlines()
            if line.startswith("## ")
        }
        assert item["expected_policy_section"] in headings


def test_or_tsquery_handles_long_messages() -> None:
    long_msg = (
        "Hi there, I noticed on my bank statement that money left my account twice "
        "earlier this week for my monthly subscription and I really need help "
        "figuring out whether a duplicate refund under 2000 happens automatically!"
    )
    tsq = build_or_tsquery_string(long_msg)
    assert " | " in tsq
    assert "duplicate" in tsq
    assert "refund" in tsq
    assert "the" not in tsq.split(" | ")


def test_split_policy_markdown_by_heading() -> None:
    md = "# Title\n\n## Section One\nFirst body.\n\n## Section Two\nSecond body.\n"
    chunks = split_policy_markdown("sample.md", md)
    assert len(chunks) == 2
    assert chunks[0].section == "Section One"
    assert chunks[1].section == "Section Two"
    assert chunks[0].chunk_index == 0


def test_ingest_stores_model_and_removes_deleted_sections(tmp_path: Path) -> None:
    policy_file = tmp_path / "demo.md"
    policy_file.write_text(
        "# Demo\n\n## Keep Me\nKeep body.\n\n## Delete Me\nOld body.\n",
        encoding="utf-8",
    )
    embedder = MockEmbeddingProvider(dimensions=1536)

    with SessionLocal() as db:
        first = ingest_policies(db, embedder, policies_dir=tmp_path)
        assert first["upserted"] == 2
        assert first["removed"] == 0
        assert first["total"] == 2

        models = set(db.scalars(select(PolicyChunk.embedding_model)).all())
        assert models == {MOCK_EMBEDDING_MODEL}

        # Delete one section and re-ingest; stale chunk must be removed.
        policy_file.write_text("# Demo\n\n## Keep Me\nUpdated body.\n", encoding="utf-8")
        second = ingest_policies(db, embedder, policies_dir=tmp_path)
        assert second["upserted"] == 1
        assert second["removed"] == 1
        assert second["total"] == 1

        remaining = db.scalars(select(PolicyChunk)).all()
        assert len(remaining) == 1
        assert remaining[0].section == "Keep Me"
        assert remaining[0].content == "Updated body."


def test_never_mix_mock_and_real_embedding_models() -> None:
    mock_embedder = MockEmbeddingProvider(dimensions=1536)

    class _FakeRealEmbedder:
        model_name = "gemini-embedding-2"
        dimensions = 1536

        def embed_document(self, title: str, text: str) -> list[float]:
            return [0.01] * 1536

        def embed_query(self, query: str) -> list[float]:
            return [0.01] * 1536

    with SessionLocal() as db:
        ingest_policies(db, mock_embedder, policies_dir=POLICIES_DIR)

        with pytest.raises(ValueError, match="Refusing to mix embedding models"):
            ingest_policies(db, _FakeRealEmbedder(), policies_dir=POLICIES_DIR)

        with pytest.raises(ValueError, match="Vector space mismatch"):
            vector_search(db, "duplicate charge", _FakeRealEmbedder())


def test_keyword_and_hybrid_search_return_real_sections() -> None:
    embedder = MockEmbeddingProvider(dimensions=1536)
    with SessionLocal() as db:
        ingest_policies(db, embedder, policies_dir=POLICIES_DIR)

        long_query = (
            "Hello support team, my coworker thinks our subscription was billed "
            "twice on the same card under 2000 rupees and we want an automatic refund "
            "if that is possible without waiting for someone."
        )
        kw_hits = keyword_search(db, long_query, top_k=3)
        assert len(kw_hits) > 0
        assert any(h.source_file == "duplicate_charges.md" for h in kw_hits)

        hyb_hits = hybrid_search(db, long_query, embedder, reranker=NoOpReranker(), top_k=3)
        assert len(hyb_hits) == 3
        assert hyb_hits[0].retrieval_method == "hybrid"
        assert any(h.source_file == "duplicate_charges.md" for h in hyb_hits)
