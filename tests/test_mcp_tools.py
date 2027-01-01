from uuid import UUID, uuid4

import pytest
from sqlalchemy import delete, select

from app.db.models import ActionLog, Subscription, Ticket
from app.db.seed import seed_database
from app.db.session import SessionLocal
from app.tools.mcp_server import (
    ALL_TOOL_NAMES,
    READ_TOOL_NAMES,
    WRITE_TOOL_NAMES,
    cancel_subscription,
    escalate,
    get_customer,
    get_payments,
    get_subscription,
)

ARJUN_ID = UUID("10000000-0000-0000-0000-000000000008")
ARJUN_SUB_ID = UUID("20000000-0000-0000-0000-000000000008")
ANANYA_ID = UUID("10000000-0000-0000-0000-000000000001")


@pytest.fixture(autouse=True)
def reset_mcp_test_state():
    def _reset() -> None:
        with SessionLocal() as db:
            db.execute(delete(ActionLog))
            db.execute(delete(Ticket))
            sub = db.get(Subscription, ARJUN_SUB_ID)
            if sub is not None:
                sub.cancel_at_period_end = False
            db.commit()
            seed_database(db)

    _reset()
    yield
    _reset()


def test_read_and_write_tool_sets_are_strictly_separated() -> None:
    assert {"get_customer", "get_subscription", "get_payments"} == READ_TOOL_NAMES
    assert {"refund_payment", "cancel_subscription", "escalate"} == WRITE_TOOL_NAMES
    assert READ_TOOL_NAMES.isdisjoint(WRITE_TOOL_NAMES)
    assert len(ALL_TOOL_NAMES) == 6


def test_read_tools_return_typed_customer_data() -> None:
    customer = get_customer(str(ARJUN_ID))
    assert customer is not None
    assert customer.id == ARJUN_ID
    assert customer.name == "Arjun Kapoor"

    subs = get_subscription(str(ARJUN_ID))
    assert len(subs) == 1
    assert subs[0].id == ARJUN_SUB_ID
    assert subs[0].plan == "pro"
    assert subs[0].billing_cycle == "annual"

    payments = get_payments(str(ANANYA_ID))
    assert len(payments) == 2
    assert any(p.duplicate_of_payment_id is not None for p in payments)


def test_cancel_subscription_enforces_ownership_and_is_idempotent() -> None:
    with SessionLocal() as db:
        ticket = Ticket(id=uuid4(), customer_id=ARJUN_ID, message="cancel please", status="open")
        ticket_id = ticket.id
        db.add(ticket)
        db.commit()

    # Cross-account attempt refused.
    forbidden = cancel_subscription(
        ticket_id=str(ticket_id),
        customer_id=str(ANANYA_ID),
        subscription_id=str(ARJUN_SUB_ID),
        reason="unauthorized attempt",
        idempotency_key=f"cancel:wrong:{ARJUN_SUB_ID}",
    )
    assert forbidden.ok is False
    assert forbidden.status == "forbidden"

    # Authorized call succeeds once; retry replays without duplicate action_log.
    key = f"cancel:{ARJUN_ID}:{ARJUN_SUB_ID}"
    first = cancel_subscription(
        ticket_id=str(ticket_id),
        customer_id=str(ARJUN_ID),
        subscription_id=str(ARJUN_SUB_ID),
        reason="explicit owner request",
        idempotency_key=key,
    )
    second = cancel_subscription(
        ticket_id=str(ticket_id),
        customer_id=str(ARJUN_ID),
        subscription_id=str(ARJUN_SUB_ID),
        reason="retry cancel",
        idempotency_key=key,
    )
    assert first.ok is True and first.idempotent_replay is False
    assert first.cancel_at_period_end is True
    assert second.ok is True and second.idempotent_replay is True

    with SessionLocal() as db:
        sub = db.get(Subscription, ARJUN_SUB_ID)
        assert sub is not None and sub.cancel_at_period_end is True
        logs = db.scalars(select(ActionLog).where(ActionLog.idempotency_key == key)).all()
        assert len(logs) == 1


def test_escalate_enforces_ownership_and_is_idempotent() -> None:
    with SessionLocal() as db:
        ticket = Ticket(
            id=uuid4(), customer_id=ARJUN_ID, message="custom GST invoice", status="open"
        )
        ticket_id = ticket.id
        db.add(ticket)
        db.commit()

    forbidden = escalate(
        ticket_id=str(ticket_id),
        customer_id=str(ANANYA_ID),
        reason="wrong customer",
        idempotency_key=f"escalate:wrong:{ticket_id}",
    )
    assert forbidden.ok is False
    assert forbidden.status == "forbidden"

    key = f"escalate:{ARJUN_ID}:{ticket_id}"
    first = escalate(
        ticket_id=str(ticket_id),
        customer_id=str(ARJUN_ID),
        reason="Unsupported custom GST invoice request.",
        idempotency_key=key,
    )
    second = escalate(
        ticket_id=str(ticket_id),
        customer_id=str(ARJUN_ID),
        reason="Retry escalation.",
        idempotency_key=key,
    )
    assert first.ok is True and first.idempotent_replay is False
    assert second.ok is True and second.idempotent_replay is True

    with SessionLocal() as db:
        updated = db.get(Ticket, ticket_id)
        assert updated is not None and updated.status == "escalated"
        logs = db.scalars(select(ActionLog).where(ActionLog.idempotency_key == key)).all()
        assert len(logs) == 1
