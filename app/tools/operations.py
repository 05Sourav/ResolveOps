from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import ActionLog, Customer, Subscription, Ticket
from app.tools.payments import get_payments as _get_payments
from app.tools.payments import refund_payment as _refund_payment
from app.tools.schemas import (
    CancelActionOut,
    CustomerOut,
    EscalateActionOut,
    PaymentOut,
    RefundActionOut,
    SubscriptionOut,
)


def get_customer_op(db: Session, customer_id: UUID) -> CustomerOut | None:
    """Read tool: fetch only the authenticated customer's profile."""
    customer = db.get(Customer, customer_id)
    if customer is None:
        return None
    return CustomerOut(
        id=customer.id,
        email=customer.email,
        name=customer.name,
        created_at=customer.created_at.isoformat(),
    )


def get_subscription_op(db: Session, customer_id: UUID) -> list[SubscriptionOut]:
    """Read tool: list subscriptions belonging strictly to the authenticated customer."""
    stmt = (
        select(Subscription)
        .where(Subscription.customer_id == customer_id)
        .order_by(Subscription.created_at.asc(), Subscription.id.asc())
    )
    subs = db.scalars(stmt).all()
    return [
        SubscriptionOut(
            id=s.id,
            customer_id=s.customer_id,
            plan=s.plan,
            billing_cycle=s.billing_cycle,
            amount_paise=s.amount_paise,
            status=s.status,
            current_period_start=s.current_period_start.isoformat(),
            current_period_end=s.current_period_end.isoformat(),
            cancel_at_period_end=s.cancel_at_period_end,
        )
        for s in subs
    ]


def get_payments_op(db: Session, customer_id: UUID) -> list[PaymentOut]:
    """Read tool: list payments belonging strictly to the authenticated customer."""
    return [
        PaymentOut(
            id=p.id,
            subscription_id=p.subscription_id,
            amount_paise=p.amount_paise,
            currency=p.currency,
            status=p.status,
            provider_ref=p.provider_ref,
            duplicate_of_payment_id=p.duplicate_of_payment_id,
            paid_at=p.paid_at,
            already_refunded=p.already_refunded,
            existing_refund_id=p.existing_refund_id,
        )
        for p in _get_payments(db, customer_id)
    ]


def refund_payment_op(
    db: Session,
    *,
    ticket_id: UUID,
    customer_id: UUID,
    payment_id: UUID,
    amount_paise: int,
    reason: str,
    idempotency_key: str,
) -> RefundActionOut:
    """Write tool: execute a single idempotent refund."""
    result = _refund_payment(
        db,
        ticket_id=ticket_id,
        customer_id=customer_id,
        payment_id=payment_id,
        amount_paise=amount_paise,
        reason=reason,
        idempotency_key=idempotency_key,
    )
    return RefundActionOut(
        ok=result.ok,
        status=result.status,
        refund_id=result.refund_id,
        amount_paise=result.amount_paise,
        idempotent_replay=result.idempotent_replay,
        error=result.error,
    )


def cancel_subscription_op(
    db: Session,
    *,
    ticket_id: UUID,
    customer_id: UUID,
    subscription_id: UUID,
    reason: str,
    idempotency_key: str,
) -> CancelActionOut:
    """Write tool: schedule end-of-period cancellation idempotently."""
    existing_log = db.scalar(select(ActionLog).where(ActionLog.idempotency_key == idempotency_key))
    if existing_log is not None and existing_log.result_payload is not None:
        payload = existing_log.result_payload
        return CancelActionOut(
            ok=bool(payload.get("ok", False)),
            status=str(payload.get("status", "replayed")),
            subscription_id=(
                UUID(payload["subscription_id"]) if payload.get("subscription_id") else None
            ),
            cancel_at_period_end=payload.get("cancel_at_period_end"),
            current_period_end=payload.get("current_period_end"),
            idempotent_replay=True,
            error=payload.get("error"),
        )

    sub = db.scalar(
        select(Subscription).where(Subscription.id == subscription_id).with_for_update()
    )
    if sub is None:
        return CancelActionOut(ok=False, status="not_found", error="Subscription not found.")

    if sub.customer_id != customer_id:
        return CancelActionOut(
            ok=False,
            status="forbidden",
            error="Subscription does not belong to authenticated customer.",
        )

    if sub.status == "canceled" or sub.cancel_at_period_end:
        return CancelActionOut(
            ok=True,
            status="already_scheduled",
            subscription_id=sub.id,
            cancel_at_period_end=True,
            current_period_end=sub.current_period_end.isoformat(),
            idempotent_replay=True,
        )

    sub.cancel_at_period_end = True
    result_payload: dict[str, Any] = {
        "ok": True,
        "status": "scheduled",
        "subscription_id": str(sub.id),
        "cancel_at_period_end": True,
        "current_period_end": sub.current_period_end.isoformat(),
        "error": None,
    }
    action_log = ActionLog(
        id=uuid4(),
        ticket_id=ticket_id,
        action_type="cancel_subscription",
        idempotency_key=idempotency_key,
        request_payload={
            "customer_id": str(customer_id),
            "subscription_id": str(subscription_id),
            "reason": reason,
        },
        result_payload=result_payload,
        status="succeeded",
    )
    try:
        db.add(action_log)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_log = db.scalar(
            select(ActionLog).where(ActionLog.idempotency_key == idempotency_key)
        )
        if existing_log is not None and existing_log.result_payload is not None:
            payload = existing_log.result_payload
            return CancelActionOut(
                ok=bool(payload.get("ok", False)),
                status=str(payload.get("status", "replayed")),
                subscription_id=sub.id,
                cancel_at_period_end=payload.get("cancel_at_period_end"),
                current_period_end=payload.get("current_period_end"),
                idempotent_replay=True,
            )
        raise

    return CancelActionOut(
        ok=True,
        status="scheduled",
        subscription_id=sub.id,
        cancel_at_period_end=True,
        current_period_end=sub.current_period_end.isoformat(),
        idempotent_replay=False,
    )


def escalate_op(
    db: Session,
    *,
    ticket_id: UUID,
    customer_id: UUID,
    reason: str,
    idempotency_key: str,
) -> EscalateActionOut:
    """Write tool: mark a ticket escalated to a human idempotently."""
    existing_log = db.scalar(select(ActionLog).where(ActionLog.idempotency_key == idempotency_key))
    if existing_log is not None and existing_log.result_payload is not None:
        payload = existing_log.result_payload
        return EscalateActionOut(
            ok=bool(payload.get("ok", False)),
            status=str(payload.get("status", "replayed")),
            ticket_id=UUID(payload["ticket_id"]) if payload.get("ticket_id") else None,
            reason=str(payload.get("reason", reason)),
            idempotent_replay=True,
            error=payload.get("error"),
        )

    ticket = db.scalar(select(Ticket).where(Ticket.id == ticket_id).with_for_update())
    if ticket is None:
        return EscalateActionOut(ok=False, status="not_found", error="Ticket not found.")

    if ticket.customer_id != customer_id:
        return EscalateActionOut(
            ok=False,
            status="forbidden",
            error="Ticket does not belong to authenticated customer.",
        )

    ticket.status = "escalated"
    ticket.resolution = reason
    result_payload: dict[str, Any] = {
        "ok": True,
        "status": "escalated",
        "ticket_id": str(ticket.id),
        "reason": reason,
        "error": None,
    }
    action_log = ActionLog(
        id=uuid4(),
        ticket_id=ticket.id,
        action_type="escalate",
        idempotency_key=idempotency_key,
        request_payload={
            "customer_id": str(customer_id),
            "reason": reason,
        },
        result_payload=result_payload,
        status="succeeded",
    )
    try:
        db.add(action_log)
        db.commit()
    except IntegrityError:
        db.rollback()
        existing_log = db.scalar(
            select(ActionLog).where(ActionLog.idempotency_key == idempotency_key)
        )
        if existing_log is not None and existing_log.result_payload is not None:
            payload = existing_log.result_payload
            return EscalateActionOut(
                ok=bool(payload.get("ok", False)),
                status=str(payload.get("status", "replayed")),
                ticket_id=ticket.id,
                reason=str(payload.get("reason", reason)),
                idempotent_replay=True,
            )
        raise

    return EscalateActionOut(
        ok=True,
        status="escalated",
        ticket_id=ticket.id,
        reason=reason,
        idempotent_replay=False,
    )
