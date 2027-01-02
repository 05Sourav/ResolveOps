from datetime import UTC
from uuid import uuid4

import pytest
from sqlalchemy.exc import IntegrityError

from app.db.models import ActionLog, Approval, Customer, Payment, Refund, Subscription, Ticket
from app.db.seed import seed_database
from app.db.session import SessionLocal


def test_seed_is_idempotent() -> None:
    with SessionLocal() as session:
        first = seed_database(session)
        second = seed_database(session)
        assert first == second
        assert first["customers"] == 10
        assert first["subscriptions"] == 10
        assert first["payments"] == 15
        assert first["refunds"] == 1


def test_refund_unique_per_payment_constraint() -> None:
    with SessionLocal() as session:
        customer = Customer(id=uuid4(), email=f"{uuid4()}@example.com", name="Test User")
        session.add(customer)
        session.flush()

        from datetime import datetime

        now = datetime.now(UTC)
        sub = Subscription(
            id=uuid4(),
            customer_id=customer.id,
            plan="starter",
            billing_cycle="monthly",
            amount_paise=99900,
            status="active",
            current_period_start=now,
            current_period_end=now,
        )
        session.add(sub)
        session.flush()

        payment = Payment(
            id=uuid4(),
            customer_id=customer.id,
            subscription_id=sub.id,
            amount_paise=99900,
            currency="INR",
            status="succeeded",
            provider_ref=f"ref_{uuid4()}",
            paid_at=now,
        )
        session.add(payment)
        session.flush()

        session.add(
            Refund(
                id=uuid4(),
                payment_id=payment.id,
                customer_id=customer.id,
                amount_paise=99900,
                reason="first refund",
                status="completed",
            )
        )
        session.flush()

        session.add(
            Refund(
                id=uuid4(),
                payment_id=payment.id,
                customer_id=customer.id,
                amount_paise=99900,
                reason="duplicate refund attempt",
                status="completed",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_action_log_idempotency_key_unique_constraint() -> None:
    with SessionLocal() as session:
        customer = Customer(id=uuid4(), email=f"{uuid4()}@example.com", name="Test User")
        session.add(customer)
        session.flush()

        ticket = Ticket(id=uuid4(), customer_id=customer.id, message="test ticket")
        session.add(ticket)
        session.flush()

        key = f"idem_{uuid4()}"
        session.add(
            ActionLog(
                id=uuid4(),
                ticket_id=ticket.id,
                action_type="refund_payment",
                idempotency_key=key,
                request_payload={"amount_paise": 99900},
                status="succeeded",
            )
        )
        session.flush()

        session.add(
            ActionLog(
                id=uuid4(),
                ticket_id=ticket.id,
                action_type="refund_payment",
                idempotency_key=key,
                request_payload={"amount_paise": 99900},
                status="succeeded",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_approval_unique_per_ticket_constraint() -> None:
    with SessionLocal() as session:
        customer = Customer(id=uuid4(), email=f"{uuid4()}@example.com", name="Approval User")
        session.add(customer)
        session.flush()

        ticket = Ticket(id=uuid4(), customer_id=customer.id, message="needs approval")
        session.add(ticket)
        session.flush()

        session.add(
            Approval(
                id=uuid4(),
                ticket_id=ticket.id,
                proposed_action={"action": "refund_payment"},
                policy_reason="first approval",
                status="pending",
            )
        )
        session.flush()

        session.add(
            Approval(
                id=uuid4(),
                ticket_id=ticket.id,
                proposed_action={"action": "refund_payment"},
                policy_reason="duplicate approval attempt",
                status="pending",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()
