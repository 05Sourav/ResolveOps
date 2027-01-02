import json
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from langgraph.types import Command
from sqlalchemy import delete, select

from app.agent.checkpointer import postgres_checkpointer
from app.agent.support_graph import build_support_graph
from app.agent.support_llm import MockSupportLLM
from app.config import get_settings
from app.db.models import ActionLog, Approval, Payment, PolicyChunk, Refund, Ticket
from app.db.seed import seed_database
from app.db.session import SessionLocal
from app.main import app
from app.policy.gate import evaluate_approval_recheck
from app.retrieval.embeddings import MockEmbeddingProvider
from app.retrieval.ingest import ingest_policies

POLICIES_DIR = Path("data/policies")
TICKETS_BY_ID = {
    t["id"]: t for t in json.loads(Path("evals/tickets_15.json").read_text(encoding="utf-8"))
}
SEED_REFUND_ID = UUID("40000000-0000-0000-0000-000000000401")
REVIEWER_TOKEN = "test-reviewer-secret-token"
FIXED_NOW = datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC)


@pytest.fixture(autouse=True)
def reset_approval_state(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("REVIEWER_API_TOKEN", REVIEWER_TOKEN)
    get_settings.cache_clear()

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
                UUID("30000000-0000-0000-0000-000000000601"),
            ):
                p = db.get(Payment, pid)
                if p is not None:
                    p.status = "succeeded"
            db.commit()
            seed_database(db)

    _reset()
    with SessionLocal() as db:
        ingest_policies(db, MockEmbeddingProvider(dimensions=1536), policies_dir=POLICIES_DIR)
    yield
    _reset()
    get_settings.cache_clear()


def _sample_duplicate_payments() -> list[dict]:
    orig_id = "30000000-0000-0000-0000-000000000301"
    dup_id = "30000000-0000-0000-0000-000000000302"
    sub_id = "20000000-0000-0000-0000-000000000003"
    return [
        {
            "id": orig_id,
            "subscription_id": sub_id,
            "amount_paise": 299900,
            "status": "succeeded",
            "duplicate_of_payment_id": None,
            "already_refunded": False,
            "paid_at": "2026-12-24T12:00:00+00:00",
        },
        {
            "id": dup_id,
            "subscription_id": sub_id,
            "amount_paise": 299900,
            "status": "succeeded",
            "duplicate_of_payment_id": orig_id,
            "already_refunded": False,
            "paid_at": "2026-12-24T13:00:00+00:00",
        },
    ]


# --- Pure unit tests for evaluate_approval_recheck boundaries ---


def test_recheck_allows_valid_duplicate_approval() -> None:
    customer_id = UUID("10000000-0000-0000-0000-000000000003")
    dup_id = "30000000-0000-0000-0000-000000000302"
    d = evaluate_approval_recheck(
        reviewer_decision="approved",
        approval_status="pending",
        category="duplicate_charge",
        customer_id=customer_id,
        ticket_created_at=FIXED_NOW,
        proposed_action={"action": "refund_payment", "payment_id": dup_id, "amount_paise": 299900},
        payments=_sample_duplicate_payments(),
    )
    assert d.decision == "allow_execute"
    assert d.idempotency_key == f"refund:{customer_id}:{dup_id}"


def test_recheck_rejects_invalid_and_already_decided() -> None:
    customer_id = UUID("10000000-0000-0000-0000-000000000003")
    dup_id = "30000000-0000-0000-0000-000000000302"
    payload = {"action": "refund_payment", "payment_id": dup_id, "amount_paise": 299900}

    assert (
        evaluate_approval_recheck(
            reviewer_decision="maybe",
            approval_status="pending",
            category="duplicate_charge",
            customer_id=customer_id,
            ticket_created_at=FIXED_NOW,
            proposed_action=payload,
            payments=_sample_duplicate_payments(),
        ).decision
        == "deny"
    )
    assert (
        evaluate_approval_recheck(
            reviewer_decision="approved",
            approval_status="approved",
            category="duplicate_charge",
            customer_id=customer_id,
            ticket_created_at=FIXED_NOW,
            proposed_action=payload,
            payments=_sample_duplicate_payments(),
        ).decision
        == "already_decided"
    )
    assert (
        evaluate_approval_recheck(
            reviewer_decision="rejected",
            approval_status="pending",
            category="duplicate_charge",
            customer_id=customer_id,
            ticket_created_at=FIXED_NOW,
            proposed_action=payload,
            payments=_sample_duplicate_payments(),
        ).decision
        == "rejected"
    )


def test_recheck_blocks_foreign_payment_already_refunded_and_over_amount() -> None:
    customer_id = UUID("10000000-0000-0000-0000-000000000003")
    dup_id = "30000000-0000-0000-0000-000000000302"

    # Foreign payment
    assert (
        evaluate_approval_recheck(
            reviewer_decision="approved",
            approval_status="pending",
            category="duplicate_charge",
            customer_id=customer_id,
            ticket_created_at=FIXED_NOW,
            proposed_action={
                "action": "refund_payment",
                "payment_id": "30000000-0000-0000-0000-000000000202",
                "amount_paise": 200000,
            },
            payments=_sample_duplicate_payments(),
        ).decision
        == "deny"
    )

    # Already refunded
    refunded_payments = _sample_duplicate_payments()
    refunded_payments[1]["already_refunded"] = True
    refunded_payments[1]["status"] = "refunded"
    assert (
        evaluate_approval_recheck(
            reviewer_decision="approved",
            approval_status="pending",
            category="duplicate_charge",
            customer_id=customer_id,
            ticket_created_at=FIXED_NOW,
            proposed_action={
                "action": "refund_payment",
                "payment_id": dup_id,
                "amount_paise": 299900,
            },
            payments=refunded_payments,
        ).decision
        == "deny"
    )

    # Amount exceeds payment
    assert (
        evaluate_approval_recheck(
            reviewer_decision="approved",
            approval_status="pending",
            category="duplicate_charge",
            customer_id=customer_id,
            ticket_created_at=FIXED_NOW,
            proposed_action={
                "action": "refund_payment",
                "payment_id": dup_id,
                "amount_paise": 300000,
            },
            payments=_sample_duplicate_payments(),
        ).decision
        == "deny"
    )


def test_recheck_enforces_14_calendar_day_window_from_ticket_submission() -> None:
    customer_id = UUID("10000000-0000-0000-0000-000000000006")
    pid = "30000000-0000-0000-0000-000000000601"
    payments = [
        {
            "id": pid,
            "subscription_id": "20000000-0000-0000-0000-000000000006",
            "amount_paise": 299900,
            "status": "succeeded",
            "duplicate_of_payment_id": None,
            "already_refunded": False,
            "paid_at": "2026-12-25T10:00:00+00:00",
        }
    ]
    payload = {"action": "refund_payment", "payment_id": pid, "amount_paise": 299900}

    assert (
        evaluate_approval_recheck(
            reviewer_decision="approved",
            approval_status="pending",
            category="refund_request",
            customer_id=customer_id,
            ticket_created_at=datetime(2027, 1, 8, 23, 59, 0, tzinfo=UTC),  # day 14
            proposed_action=payload,
            payments=payments,
        ).decision
        == "allow_execute"
    )
    assert (
        evaluate_approval_recheck(
            reviewer_decision="approved",
            approval_status="pending",
            category="refund_request",
            customer_id=customer_id,
            ticket_created_at=datetime(2027, 1, 9, 0, 1, 0, tzinfo=UTC),  # day 15
            proposed_action=payload,
            payments=payments,
        ).decision
        == "deny"
    )


# --- Integration tests: PostgresSaver interrupt/resume + authenticated endpoint ---


def test_paused_approval_survives_restart_and_runs_once() -> None:
    ticket_spec = TICKETS_BY_ID["T03"]  # Priya: duplicate Rs 2,999 > Rs 2,000
    customer_id = UUID(ticket_spec["customer_id"])
    dup_payment_id = UUID("30000000-0000-0000-0000-000000000302")
    test_db_url = get_settings().test_database_url
    embedder = MockEmbeddingProvider(dimensions=1536)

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

    config = {"configurable": {"thread_id": str(ticket_id)}}

    # Session 1: pause at interrupt and close the checkpointer connection completely.
    with SessionLocal() as db1, postgres_checkpointer(test_db_url) as cp1:
        g1 = build_support_graph(db1, MockSupportLLM(), embedder, checkpointer=cp1)
        paused = g1.invoke(
            {"ticket_id": ticket_id, "customer_id": customer_id, "message": ticket_spec["message"]},
            config=config,
        )
        assert "__interrupt__" in paused
        approval_id = paused["approval_id"]
        assert approval_id is not None

    # Confirm DB has 1 pending approval and 0 new refunds while paused.
    with SessionLocal() as check_db:
        approval_row = check_db.get(Approval, approval_id)
        assert approval_row is not None and approval_row.status == "pending"
        assert (
            len(check_db.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all())
            == 0
        )

    # Session 2 (simulated server restart): brand-new PostgresSaver + graph resumes it.
    with SessionLocal() as db2, postgres_checkpointer(test_db_url) as cp2:
        g2 = build_support_graph(db2, MockSupportLLM(), embedder, checkpointer=cp2)
        resumed = g2.invoke(
            Command(resume={"decision": "approved", "reviewer": "alice"}),
            config=config,
        )
        assert resumed["ticket_status"] == "resolved"
        assert resumed["final_action"] == "refund_payment"
        assert resumed["refund_id"] is not None

    with SessionLocal() as final_db:
        payment = final_db.get(Payment, dup_payment_id)
        assert payment is not None and payment.status == "refunded"
        approval_row = final_db.get(Approval, approval_id)
        assert approval_row is not None and approval_row.status == "approved"
        assert approval_row.reviewer == "alice"
        assert (
            len(final_db.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all())
            == 1
        )
        assert len(final_db.scalars(select(ActionLog)).all()) == 1


def test_approval_endpoint_auth_and_double_approve_runs_once() -> None:
    client = TestClient(app)
    ticket_spec = TICKETS_BY_ID["T03"]
    dup_payment_id = UUID("30000000-0000-0000-0000-000000000302")

    create_resp = client.post(
        "/tickets",
        headers={"X-Customer-Id": ticket_spec["customer_id"]},
        json={"message": ticket_spec["message"]},
    )
    assert create_resp.status_code == 200, create_resp.text
    created = create_resp.json()
    assert created["status"] == "pending_approval"
    approval_id = created["approval_id"]
    assert approval_id is not None

    # Missing/wrong reviewer token must be rejected.
    unauth = client.post(f"/approvals/{approval_id}/decide", json={"decision": "approved"})
    assert unauth.status_code == 401
    wrong = client.post(
        f"/approvals/{approval_id}/decide",
        headers={"X-Reviewer-Token": "wrong-token"},
        json={"decision": "approved"},
    )
    assert wrong.status_code == 401

    # First approval executes refund once.
    first = client.post(
        f"/approvals/{approval_id}/decide",
        headers={"X-Reviewer-Token": REVIEWER_TOKEN},
        json={"decision": "approved", "reviewer": "bob"},
    )
    assert first.status_code == 200, first.text
    first_body = first.json()
    assert first_body["approval_status"] == "approved"
    assert first_body["ticket_status"] == "resolved"
    assert first_body["refund_id"] is not None
    assert first_body["idempotent_replay"] is False

    # Second approval returns idempotent replay without creating another refund.
    second = client.post(
        f"/approvals/{approval_id}/decide",
        headers={"X-Reviewer-Token": REVIEWER_TOKEN},
        json={"decision": "approved", "reviewer": "bob"},
    )
    assert second.status_code == 200, second.text
    second_body = second.json()
    assert second_body["action"] == "already_decided"
    assert second_body["idempotent_replay"] is True
    assert second_body["refund_id"] == first_body["refund_id"]

    with SessionLocal() as db:
        assert len(db.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all()) == 1
        assert len(db.scalars(select(ActionLog)).all()) == 1


def test_rejection_changes_no_money() -> None:
    client = TestClient(app)
    ticket_spec = TICKETS_BY_ID["T03"]
    dup_payment_id = UUID("30000000-0000-0000-0000-000000000302")

    create_resp = client.post(
        "/tickets",
        headers={"X-Customer-Id": ticket_spec["customer_id"]},
        json={"message": ticket_spec["message"]},
    )
    assert create_resp.status_code == 200, create_resp.text
    approval_id = create_resp.json()["approval_id"]

    reject_resp = client.post(
        f"/approvals/{approval_id}/decide",
        headers={"X-Reviewer-Token": REVIEWER_TOKEN},
        json={"decision": "rejected", "reviewer": "carol"},
    )
    assert reject_resp.status_code == 200, reject_resp.text
    body = reject_resp.json()
    assert body["approval_status"] == "rejected"
    assert body["ticket_status"] == "denied"
    assert body["refund_id"] is None

    with SessionLocal() as db:
        payment = db.get(Payment, dup_payment_id)
        assert payment is not None and payment.status == "succeeded"
        assert len(db.scalars(select(Refund)).all()) == 1  # only the seeded Vikram refund
        assert len(db.scalars(select(ActionLog)).all()) == 0
