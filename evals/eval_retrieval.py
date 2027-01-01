"""Standalone retrieval evaluation comparing vector, keyword, and hybrid (RRF) search.

Run with:
    python -m evals.eval_retrieval
"""

import json
from pathlib import Path

from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.retrieval.embeddings import EmbeddingProvider, get_embedding_provider
from app.retrieval.ingest import ingest_policies
from app.retrieval.rerank import NoOpReranker, RetrievedChunk
from app.retrieval.search import hybrid_search, keyword_search, vector_search

TICKETS_FILE = Path("evals/tickets_15.json")
PARAPHRASED_FILE = Path("evals/retrieval_queries_paraphrased.json")


def _load_eval_sets() -> tuple[list[dict], list[dict]]:
    tickets = [
        {
            "id": t["id"],
            "query": t["message"],
            "expected_policy_file": t["expected_policy_file"],
            "expected_policy_section": t["expected_policy_section"],
        }
        for t in json.loads(TICKETS_FILE.read_text(encoding="utf-8"))
    ]
    paraphrased = json.loads(PARAPHRASED_FILE.read_text(encoding="utf-8"))
    return tickets, paraphrased


def _score_method(
    items: list[dict],
    search_fn,
) -> dict[str, float]:
    hit1 = 0
    hit3 = 0
    rr_sum = 0.0

    for item in items:
        hits: list[RetrievedChunk] = search_fn(item["query"])
        target = (item["expected_policy_file"], item["expected_policy_section"])
        rank = None
        for idx, hit in enumerate(hits, start=1):
            if (hit.source_file, hit.section) == target:
                rank = idx
                break
        if rank == 1:
            hit1 += 1
        if rank is not None and rank <= 3:
            hit3 += 1
        if rank is not None:
            rr_sum += 1.0 / rank

    n = len(items)
    return {
        "n": n,
        "hit@1": hit1 / n if n else 0.0,
        "hit@3": hit3 / n if n else 0.0,
        "mrr": rr_sum / n if n else 0.0,
    }


def evaluate_retrieval(db: Session, embedder: EmbeddingProvider) -> dict[str, dict]:
    tickets, paraphrased = _load_eval_sets()
    reranker = NoOpReranker()

    methods = {
        "vector": lambda q: vector_search(db, q, embedder, top_k=3),
        "keyword": lambda q: keyword_search(db, q, top_k=3),
        "hybrid": lambda q: hybrid_search(db, q, embedder, reranker=reranker, top_k=3),
    }

    report: dict[str, dict] = {}
    for set_name, items in (("tickets_15", tickets), ("paraphrased_10", paraphrased)):
        report[set_name] = {
            method_name: _score_method(items, fn) for method_name, fn in methods.items()
        }
    return report


def main() -> None:
    embedder = get_embedding_provider()
    with SessionLocal() as db:
        ingest_summary = ingest_policies(db, embedder)
        print(f"Ingested: {ingest_summary}\n")
        report = evaluate_retrieval(db, embedder)

    for set_name, methods in report.items():
        print(f"=== {set_name} ===")
        print(f"{'Method':<10} {'N':>3} {'Hit@1':>8} {'Hit@3':>8} {'MRR':>8}")
        for method_name, metrics in methods.items():
            print(
                f"{method_name:<10} {metrics['n']:>3} "
                f"{metrics['hit@1'] * 100:>7.1f}% "
                f"{metrics['hit@3'] * 100:>7.1f}% "
                f"{metrics['mrr']:>8.3f}"
            )
        print()


if __name__ == "__main__":
    main()
