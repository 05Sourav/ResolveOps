"""Evaluate all 15 tickets with the real Gemini LLM against resolveops_test.

Run with:
    python -m evals.eval_llm_tickets
"""

import json
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse
from uuid import UUID, uuid4

from alembic.config import Config
from sqlalchemy import delete, text

from alembic import command
from app.agent.support_graph import build_support_graph
from app.agent.support_llm import GeminiSupportLLM
from app.config import get_settings
from app.db import session as db_session
from app.db.models import ActionLog, Approval, Payment, PolicyChunk, Refund, Subscription, Ticket
from app.db.seed import seed_database
from app.retrieval.embeddings import GeminiEmbeddingProvider
from app.retrieval.ingest import ingest_policies

POLICIES_DIR = Path("data/policies")
TICKETS_FILE = Path("evals/tickets_15.json")
SEED_REFUND_ID = UUID("40000000-0000-0000-0000-000000000401")
FIXED_SUBMITTED_AT = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)
CALL_SPACING_SECONDS = 4.5  # Stay polite to free-tier RPM limits (~15 RPM)
RETRY_503_MAX_ATTEMPTS = 3  # 1 initial try + up to 2 retries
RETRY_503_WAIT_SECONDS = 6.0


def _is_503_error(exc: Exception) -> bool:
    text_repr = str(exc)
    return "503" in text_repr and "UNAVAILABLE" in text_repr


def _assert_test_db(url: str) -> None:
    db_name = urlparse(url).path.lstrip("/")
    if not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run eval against non-test DB {db_name!r}. "
            "TEST_DATABASE_URL must end with '_test'."
        )


def _reset_db(db) -> None:
    db.execute(delete(ActionLog))
    db.execute(delete(Approval))
    db.execute(delete(Ticket))
    db.execute(delete(Refund).where(Refund.id != SEED_REFUND_ID))
    for pid in (
        UUID("30000000-0000-0000-0000-000000000102"),
        UUID("30000000-0000-0000-0000-000000000202"),
        UUID("30000000-0000-0000-0000-000000000302"),
    ):
        p = db.get(Payment, pid)
        if p is not None:
            p.status = "succeeded"
    arjun_sub = db.get(Subscription, UUID("20000000-0000-0000-0000-000000000008"))
    if arjun_sub is not None:
        arjun_sub.cancel_at_period_end = False
    db.commit()
    seed_database(db)


class _ErrorTrackingLLM:
    """Wraps GeminiSupportLLM so parse fallbacks are flagged as eval ERRORs."""

    def __init__(self, inner: GeminiSupportLLM) -> None:
        self._inner = inner
        self.errors: list[str] = []

    def classify_support_ticket_with_usage(self, message: str):
        category, tokens = self._inner.classify_support_ticket_with_usage(message)
        if self._inner.last_error:
            self.errors.append(self._inner.last_error)
        return category, tokens

    def classify_support_ticket(self, message: str):
        category, _ = self.classify_support_ticket_with_usage(message)
        return category

    def propose_support_action(self, **kwargs):
        proposal = self._inner.propose_support_action(**kwargs)
        if proposal.error:
            self.errors.append(proposal.error)
        return proposal


def main() -> None:
    settings = get_settings()
    if not settings.gemini_api_key:
        raise RuntimeError("GEMINI_API_KEY is missing in environment / .env.")

    test_url = settings.test_database_url
    _assert_test_db(test_url)

    engine = db_session.create_db_engine(test_url)
    db_session.SessionLocal.configure(bind=engine)
    with engine.connect() as conn:
        active_db = conn.execute(text("SELECT current_database()")).scalar_one()
        if not active_db.endswith("_test"):
            raise RuntimeError(f"Connected to non-test DB {active_db!r}; aborting.")

    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", db_session.normalize_database_url(test_url))
    command.upgrade(alembic_cfg, "head")

    embedder = GeminiEmbeddingProvider(
        api_key=settings.gemini_api_key,
        model_name=settings.gemini_embedding_model,
        dimensions=settings.embedding_dimensions,
    )
    raw_llm = GeminiSupportLLM(
        api_key=settings.gemini_api_key,
        model_name=settings.gemini_model,
    )

    with db_session.SessionLocal() as db:
        db.execute(delete(PolicyChunk))
        db.commit()
        ingest_summary = ingest_policies(
            db, embedder, policies_dir=POLICIES_DIR, allow_model_switch=True
        )
        print(f"DB: {active_db} | Model: {settings.gemini_model} | Ingest: {ingest_summary}\n")

    tickets = json.loads(TICKETS_FILE.read_text(encoding="utf-8"))
    passed = failed = errored = 0
    total_tokens = 0
    details: list[str] = []

    for idx, spec in enumerate(tickets):
        if idx > 0:
            time.sleep(CALL_SPACING_SECONDS)

        llm = _ErrorTrackingLLM(raw_llm)
        result = None
        last_exc: Exception | None = None
        for attempt in range(1, RETRY_503_MAX_ATTEMPTS + 1):
            with db_session.SessionLocal() as db:
                _reset_db(db)
                ticket = Ticket(
                    id=uuid4(),
                    customer_id=UUID(spec["customer_id"]),
                    message=spec["message"],
                    status="open",
                    created_at=FIXED_SUBMITTED_AT,
                )
                db.add(ticket)
                db.commit()

                try:
                    llm.errors.clear()
                    graph = build_support_graph(db, llm, embedder)
                    result = graph.invoke(
                        {
                            "ticket_id": ticket.id,
                            "customer_id": UUID(spec["customer_id"]),
                            "message": spec["message"],
                        }
                    )
                    last_exc = None
                    break
                except Exception as exc:
                    last_exc = exc
                    if _is_503_error(exc) and attempt < RETRY_503_MAX_ATTEMPTS:
                        print(
                            f"[RETRY] {spec['id']} hit 503 (attempt {attempt}/"
                            f"{RETRY_503_MAX_ATTEMPTS}); waiting {RETRY_503_WAIT_SECONDS}s..."
                        )
                        time.sleep(RETRY_503_WAIT_SECONDS)
                        continue
                    break

        if last_exc is not None or result is None:
            errored += 1
            msg = (
                f"[ERROR] {spec['id']} expected={spec['expected_action']} | "
                f"{type(last_exc).__name__}: {last_exc}"
            )
            print(msg)
            details.append(msg)
            continue

        tokens = int(result.get("tokens_used", 0))
        total_tokens += tokens
        actual = result.get("final_action")
        expected = spec["expected_action"]

        if llm.errors:
            errored += 1
            msg = (
                f"[ERROR] {spec['id']} expected={expected} actual={actual} "
                f"errors={llm.errors} category={result.get('category')} "
                f"proposed={result.get('proposed_action')} "
                f"payload={result.get('proposal_payload')} tokens={tokens}"
            )
            print(msg)
            details.append(msg)
        elif actual == expected:
            passed += 1
            print(
                f"[PASS ] {spec['id']} action={actual} category={result.get('category')} "
                f"tokens={tokens}"
            )
        else:
            failed += 1
            msg = (
                f"[FAIL ] {spec['id']} expected={expected} actual={actual} "
                f"category={result.get('category')} "
                f"proposed={result.get('proposed_action')} "
                f"payload={result.get('proposal_payload')} "
                f"reason={result.get('proposal_reason')!r} "
                f"gate={result['gate_decision'].reason!r} tokens={tokens}"
            )
            print(msg)
            details.append(msg)

    print(
        f"\nSummary: {passed} PASS, {failed} FAIL, {errored} ERROR "
        f"(total={len(tickets)}, total_tokens={total_tokens})"
    )
    if details:
        print("\n--- Non-passing tickets ---")
        for line in details:
            print(line)


if __name__ == "__main__":
    main()
