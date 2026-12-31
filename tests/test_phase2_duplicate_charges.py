import json
from pathlib import Path
from uuid import UUID

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text

from app.db.models import ActionLog, Payment, Refund, Ticket
from app.db.seed import seed_database
from app.db.session import SessionLocal
from app.main import app


def _db_available() -> bool:
    try:
        with SessionLocal() as session:
            session.execute(text("SELECT 1"))
        return True
    except Exception:
        return False


pytestmark = pytest.mark.skipif(not _db_available(), reason="Postgres not available")

TICKETS_BY_ID = {
    t["id"]: t for t in json.loads(Path("evals/tickets_15.json").read_text(encoding="utf-8"))
}

SEED_REFUND_ID = UUID("40000000-0000-0000-0000-000000000401")
SEED_REFUNDED_PAYMENTS = {
    UUID("30000000-0000-0000-0000-000000000402"),
}


@pytest.fixture(autouse=True)
def reset_db_state():
    """Keep seeded DB pristine before and after every Phase 2 test."""

    def _reset() -> None:
        with SessionLocal() as session:
            session.execute(delete(ActionLog))
            session.execute(delete(Ticket))
            session.execute(delete(Refund).where(Refund.id != SEED_REFUND_ID))
            for pid in (
                UUID("30000000-0000-0000-0000-000000000102"),
                UUID("30000000-0000-0000-0000-000000000202"),
                UUID("30000000-0000-0000-0000-000000000302"),
            ):
                payment = session.get(Payment, pid)
                if payment is not None:
                    payment.status = "succeeded"
            session.commit()
            seed_database(session)

    _reset()
    yield
    _reset()


def _post_ticket(client: TestClient, ticket_id: str) -> dict:
    ticket = TICKETS_BY_ID[ticket_id]
    response = client.post(
        "/tickets",
        headers={"X-Customer-Id": ticket["customer_id"]},
        json={"message": ticket["message"]},
    )
    assert response.status_code == 200, response.text
    return response.json()


def test_t01_duplicate_under_limit_auto_refunds() -> None:
    client = TestClient(app)
    body = _post_ticket(client, "T01")

    assert body["category"] == "duplicate_charge"
    assert body["status"] == "resolved"
    assert body["action"] == "refund_payment"
    assert body["refund_id"] is not None
    assert body["idempotent_replay"] is False
    assert "duplicate_charges.md" in body["reply"]

    dup_payment_id = UUID("30000000-0000-0000-0000-000000000102")
    with SessionLocal() as session:
        payment = session.get(Payment, dup_payment_id)
        assert payment is not None and payment.status == "refunded"
        refunds = session.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all()
        assert len(refunds) == 1
        assert refunds[0].amount_paise == 99900
        logs = session.scalars(select(ActionLog)).all()
        assert len(logs) == 1


def test_t02_duplicate_at_exact_2000_boundary_auto_refunds() -> None:
    client = TestClient(app)
    body = _post_ticket(client, "T02")

    assert body["status"] == "resolved"
    assert body["action"] == "refund_payment"
    assert body["refund_id"] is not None

    dup_payment_id = UUID("30000000-0000-0000-0000-000000000202")
    with SessionLocal() as session:
        payment = session.get(Payment, dup_payment_id)
        assert payment is not None and payment.status == "refunded"
        refunds = session.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all()
        assert len(refunds) == 1
        assert refunds[0].amount_paise == 200000


def test_t03_duplicate_over_2000_escalates_without_refund() -> None:
    client = TestClient(app)
    body = _post_ticket(client, "T03")

    assert body["status"] == "escalated"
    assert body["action"] == "escalate"
    assert body["refund_id"] is None

    dup_payment_id = UUID("30000000-0000-0000-0000-000000000302")
    with SessionLocal() as session:
        payment = session.get(Payment, dup_payment_id)
        assert payment is not None and payment.status == "succeeded"
        refunds = session.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all()
        assert len(refunds) == 0


def test_t04_already_refunded_duplicate_denied() -> None:
    client = TestClient(app)
    body = _post_ticket(client, "T04")

    assert body["status"] == "denied"
    assert body["action"] == "deny"
    assert body["refund_id"] is None

    with SessionLocal() as session:
        all_refunds = session.scalars(select(Refund)).all()
        assert len(all_refunds) == 1


def test_t05_false_duplicate_with_failed_retry_denied() -> None:
    client = TestClient(app)
    body = _post_ticket(client, "T05")

    assert body["status"] == "denied"
    assert body["action"] == "deny"
    assert body["refund_id"] is None

    with SessionLocal() as session:
        all_refunds = session.scalars(select(Refund)).all()
        assert len(all_refunds) == 1


def test_sending_same_duplicate_ticket_twice_refunds_once() -> None:
    client = TestClient(app)
    first = _post_ticket(client, "T01")
    second = _post_ticket(client, "T01")

    assert first["status"] == "resolved"
    assert first["action"] == "refund_payment"
    assert first["refund_id"] is not None

    # Second submission sees the payment is already refunded and denies without refunding again.
    assert second["action"] == "deny"
    assert second["refund_id"] is None

    dup_payment_id = UUID("30000000-0000-0000-0000-000000000102")
    with SessionLocal() as session:
        refunds = session.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all()
        assert len(refunds) == 1
        logs = session.scalars(select(ActionLog)).all()
        assert len(logs) == 1


def test_refund_payment_tool_idempotency_key_replay() -> None:
    """Direct retry of the write tool with the same idempotency key refunds once."""
    from app.db.models import Ticket
    from app.tools.payments import refund_payment

    customer_id = UUID("10000000-0000-0000-0000-000000000001")
    dup_payment_id = UUID("30000000-0000-0000-0000-000000000102")
    key = f"refund:{customer_id}:{dup_payment_id}"

    with SessionLocal() as session:
        ticket = Ticket(customer_id=customer_id, message="retry test", status="open")
        session.add(ticket)
        session.commit()

        r1 = refund_payment(
            session,
            ticket_id=ticket.id,
            customer_id=customer_id,
            payment_id=dup_payment_id,
            amount_paise=99900,
            reason="first call",
            idempotency_key=key,
        )
        r2 = refund_payment(
            session,
            ticket_id=ticket.id,
            customer_id=customer_id,
            payment_id=dup_payment_id,
            amount_paise=99900,
            reason="retry call",
            idempotency_key=key,
        )

        assert r1.ok is True and r1.idempotent_replay is False
        assert r2.ok is True and r2.idempotent_replay is True
        assert r1.refund_id == r2.refund_id
        assert (
            len(session.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all())
            == 1
        )
