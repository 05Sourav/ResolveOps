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
            created_at=FIXED_NOW,
        )
        db.add(ticket)
        db.commit()

        graph = build_support_graph(db, llm, embedder)
        result = graph.invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": UUID(ticket_spec["customer_id"]),
                "message": ticket_spec["message"],
            }
        )

        assert result["final_action"] == ticket_spec["expected_action"], (
            f"{ticket_spec['id']}: got action={result['final_action']!r}, "
            f"expected={ticket_spec['expected_action']!r}"
        )

        gate = result["gate_decision"]
        assert (gate.policy_file, gate.policy_section) in valid_sections
        assert gate.policy_citation in result["reply"]

        if ticket_spec["expected_action"] == "refund_payment":
            assert result["verified"] is True
            assert result["refund_id"] is not None
        elif ticket_spec["expected_action"] == "request_approval":
            approvals = db.scalars(select(Approval).where(Approval.ticket_id == ticket.id)).all()
            assert len(approvals) == 1
            assert approvals[0].status == "pending"
            assert len(db.scalars(select(Refund)).all()) == 1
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
            created_at=FIXED_NOW,
        )
        db.add(ticket)
        db.commit()

        graph = build_support_graph(db, llm, embedder, max_steps=1)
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


def test_failed_refund_is_not_reported_as_success(monkeypatch) -> None:
    from app.agent import support_graph
    from app.tools.schemas import RefundActionOut

    def failing_refund(*args, **kwargs):
        return RefundActionOut(ok=False, status="ineligible", error="Forced failure")

    monkeypatch.setattr(support_graph, "refund_payment_op", failing_refund)
    ticket_spec = TICKETS_15[0]  # T01
    customer_id = UUID(ticket_spec["customer_id"])

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message=ticket_spec["message"],
            status="open",
            created_at=FIXED_NOW,
        )
        db.add(ticket)
        db.commit()

        graph = support_graph.build_support_graph(
            db, MockSupportLLM(), MockEmbeddingProvider(dimensions=1536)
        )
        result = graph.invoke(
            {"ticket_id": ticket.id, "customer_id": customer_id, "message": ticket.message}
        )

        assert result["final_action"] == "escalate"
        assert result["ticket_status"] == "escalated"
        assert "refunded ₹" not in result["reply"]
        assert "Forced failure" not in result["reply"]
        assert "Refund missing" not in result["reply"]
        assert "We could not confirm the action and a specialist will check." in result["reply"]
        assert db.get(Ticket, ticket.id).status == "escalated"
        esc_logs = db.scalars(
            select(ActionLog).where(
                ActionLog.ticket_id == ticket.id,
                ActionLog.action_type == "escalate",
            )
        ).all()
        assert len(esc_logs) == 1
        assert esc_logs[0].status == "succeeded"


def test_failed_cancel_is_not_reported_as_success(monkeypatch) -> None:
    from app.agent import support_graph
    from app.tools.schemas import CancelActionOut

    def failing_cancel(*args, **kwargs):
        return CancelActionOut(ok=False, status="failed", error="Forced cancel failure")

    monkeypatch.setattr(support_graph, "cancel_subscription_op", failing_cancel)
    ticket_spec = TICKETS_15[8]  # T09
    customer_id = UUID(ticket_spec["customer_id"])

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message=ticket_spec["message"],
            status="open",
            created_at=FIXED_NOW,
        )
        db.add(ticket)
        db.commit()

        graph = support_graph.build_support_graph(
            db, MockSupportLLM(), MockEmbeddingProvider(dimensions=1536)
        )
        result = graph.invoke(
            {"ticket_id": ticket.id, "customer_id": customer_id, "message": ticket.message}
        )

        assert result["final_action"] == "escalate"
        assert result["ticket_status"] == "escalated"
        assert "scheduled to cancel" not in result["reply"]
        assert "Forced cancel failure" not in result["reply"]
        assert "Cancellation missing" not in result["reply"]
        assert "We could not confirm the action and a specialist will check." in result["reply"]
        assert db.get(Ticket, ticket.id).status == "escalated"
        esc_logs = db.scalars(
            select(ActionLog).where(
                ActionLog.ticket_id == ticket.id,
                ActionLog.action_type == "escalate",
            )
        ).all()
        assert len(esc_logs) == 1
        assert esc_logs[0].status == "succeeded"


def test_ok_true_without_db_write_escalates_and_logs(monkeypatch) -> None:
    from app.agent import support_graph
    from app.tools.schemas import RefundActionOut

    def lying_refund(*args, **kwargs):
        return RefundActionOut(ok=True, status="completed", refund_id=uuid4(), amount_paise=99900)

    monkeypatch.setattr(support_graph, "refund_payment_op", lying_refund)
    ticket_spec = TICKETS_15[0]  # T01
    customer_id = UUID(ticket_spec["customer_id"])

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message=ticket_spec["message"],
            status="open",
            created_at=FIXED_NOW,
        )
        db.add(ticket)
        db.commit()

        graph = support_graph.build_support_graph(
            db, MockSupportLLM(), MockEmbeddingProvider(dimensions=1536)
        )
        result = graph.invoke(
            {"ticket_id": ticket.id, "customer_id": customer_id, "message": ticket.message}
        )

        assert result["verified"] is False
        assert result["final_action"] == "escalate"
        assert result["ticket_status"] == "escalated"
        assert "refunded ₹" not in result["reply"]
        assert "Refund missing" not in result["reply"]
        assert "We could not confirm the action and a specialist will check." in result["reply"]
        assert db.get(Ticket, ticket.id).status == "escalated"
        esc_logs = db.scalars(
            select(ActionLog).where(
                ActionLog.ticket_id == ticket.id,
                ActionLog.action_type == "escalate",
            )
        ).all()
        assert len(esc_logs) == 1
        assert esc_logs[0].status == "succeeded"


@pytest.mark.parametrize(
    ("submitted_at", "expected_action"),
    [
        # Kabir paid on 2026-12-25. Day 14 = 2027-01-08 (inclusive -> request_approval)
        (datetime(2027, 1, 8, 23, 59, 0, tzinfo=UTC), "request_approval"),
        # Day 15 = 2027-01-09 (even just after midnight UTC -> deny)
        (datetime(2027, 1, 9, 0, 1, 0, tzinfo=UTC), "deny"),
    ],
)
def test_refund_14_calendar_day_boundary(submitted_at: datetime, expected_action: str) -> None:
    ticket_spec = TICKETS_15[5]  # T06: Kabir non-duplicate refund request (paid 2026-12-25)
    customer_id = UUID(ticket_spec["customer_id"])

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message=ticket_spec["message"],
            status="open",
            created_at=submitted_at,
        )
        db.add(ticket)
        db.commit()

        graph = build_support_graph(db, MockSupportLLM(), MockEmbeddingProvider(dimensions=1536))
        result = graph.invoke(
            {"ticket_id": ticket.id, "customer_id": customer_id, "message": ticket.message}
        )

        assert result["final_action"] == expected_action
        assert len(db.scalars(select(Refund)).all()) == 1


def test_running_same_approval_ticket_twice_reuses_single_approval() -> None:
    ticket_spec = TICKETS_15[2]  # T03: Priya duplicate > Rs 2,000 -> request_approval
    customer_id = UUID(ticket_spec["customer_id"])

    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message=ticket_spec["message"],
            status="open",
            created_at=FIXED_NOW,
        )
        ticket_id = ticket.id
        db.add(ticket)
        db.commit()

        graph = build_support_graph(db, MockSupportLLM(), MockEmbeddingProvider(dimensions=1536))
        first = graph.invoke(
            {"ticket_id": ticket_id, "customer_id": customer_id, "message": ticket.message}
        )
        second = graph.invoke(
            {"ticket_id": ticket_id, "customer_id": customer_id, "message": ticket.message}
        )

        assert first["final_action"] == "request_approval"
        assert first["idempotent_replay"] is False
        assert second["final_action"] == "request_approval"
        assert second["idempotent_replay"] is True
        assert first["approval_id"] == second["approval_id"]

        approvals = db.scalars(select(Approval).where(Approval.ticket_id == ticket_id)).all()
        assert len(approvals) == 1
        assert len(db.scalars(select(Refund)).all()) == 1
