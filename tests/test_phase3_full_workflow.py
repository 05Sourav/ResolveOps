import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

from app.agent.support_graph import build_support_graph
from app.agent.support_llm import MockSupportLLM
from app.db.models import ActionLog, Approval, Payment, PolicyChunk, Refund, Subscription, Ticket
from app.db.seed import seed_database
from app.db.session import SessionLocal
from app.retrieval.embeddings import MockEmbeddingProvider
from app.retrieval.ingest import ingest_policies

POLICIES_DIR = Path("data/policies")
TICKETS_15 = json.loads(Path("evals/tickets_15.json").read_text(encoding="utf-8"))
SEED_REFUND_ID = UUID("40000000-0000-0000-0000-000000000401")
FIXED_NOW = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def reset_db_and_policies():
    embedder = MockEmbeddingProvider(dimensions=1536)

    def _reset() -> None:
        with SessionLocal() as db:
            db.execute(delete(ActionLog))
            db.execute(delete(Approval))
            db.execute(delete(Ticket))
            db.execute(delete(Refund).where(Refund.id != SEED_REFUND_ID))
            db.execute(delete(PolicyChunk))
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

    _reset()
    with SessionLocal() as db:
        ingest_policies(db, embedder, policies_dir=POLICIES_DIR)
    yield
    _reset()


def _valid_policy_sections() -> set[tuple[str, str]]:
    valid: set[tuple[str, str]] = set()
    for path in POLICIES_DIR.glob("*.md"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("## "):
                valid.add((path.name, line.removeprefix("## ").strip()))
    return valid


@pytest.mark.parametrize("ticket_spec", TICKETS_15, ids=[t["id"] for t in TICKETS_15])
def test_all_15_tickets_end_in_expected_state_with_real_citation(ticket_spec: dict) -> None:
    llm = MockSupportLLM()
    embedder = MockEmbeddingProvider(dimensions=1536)
    valid_sections = _valid_policy_sections()

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=UUID(ticket_spec["customer_id"]),
            message=ticket_spec["message"],
            status="open",
        )
        db.add(ticket)
        db.commit()

        graph = build_support_graph(db, llm, embedder, now=FIXED_NOW)
        result = graph.invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": UUID(ticket_spec["customer_id"]),
                "message": ticket_spec["message"],
            }
        )

        # Action must match tickets_15.json exactly.
        assert result["final_action"] == ticket_spec["expected_action"], (
            f"{ticket_spec['id']}: got action={result['final_action']!r}, "
            f"expected={ticket_spec['expected_action']!r}"
        )

        # Every reply must cite a REAL policy file and ## heading section.
        gate = result["gate_decision"]
        assert (gate.policy_file, gate.policy_section) in valid_sections
        assert gate.policy_citation in result["reply"]

        # Verify key DB side effects per action type.
        if ticket_spec["expected_action"] == "refund_payment":
            assert result["verified"] is True
            assert result["refund_id"] is not None
        elif ticket_spec["expected_action"] == "request_approval":
            approvals = db.scalars(select(Approval).where(Approval.ticket_id == ticket.id)).all()
            assert len(approvals) == 1
            assert approvals[0].status == "pending"
            assert len(db.scalars(select(Refund)).all()) == 1  # no new refund executed!
        elif ticket_spec["expected_action"] == "cancel_subscription":
            assert result["verified"] is True
            sub = db.get(Subscription, UUID("20000000-0000-0000-0000-000000000008"))
            assert sub is not None and sub.cancel_at_period_end is True
        elif ticket_spec["expected_action"] == "escalate":
            saved = db.get(Ticket, ticket.id)
            assert saved is not None and saved.status == "escalated"


def test_step_budget_limit_escalates_safely() -> None:
    llm = MockSupportLLM()
    embedder = MockEmbeddingProvider(dimensions=1536)

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=UUID("10000000-0000-0000-0000-000000000001"),
            message="I was charged ₹999 twice on December 20. Please refund.",
            status="open",
        )
        db.add(ticket)
        db.commit()

        # Force tiny step budget so the graph escalates without moving money.
        graph = build_support_graph(db, llm, embedder, max_steps=1, now=FIXED_NOW)
        result = graph.invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": UUID("10000000-0000-0000-0000-000000000001"),
                "message": ticket.message,
            }
        )

        assert result["final_action"] == "escalate"
        assert result["budget_exceeded"] is True
        assert len(db.scalars(select(Refund)).all()) == 1
