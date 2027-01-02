from dataclasses import dataclass
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import ActionLog, Payment, Refund


@dataclass(frozen=True)
class PaymentSummary:
    id: UUID
    subscription_id: UUID
    amount_paise: int
    currency: str
    status: str
    provider_ref: str
    duplicate_of_payment_id: UUID | None
    paid_at: str
    already_refunded: bool
    existing_refund_id: UUID | None


@dataclass(frozen=True)
class RefundResult:
    ok: bool
    status: str
    refund_id: UUID | None
    amount_paise: int | None
    idempotent_replay: bool
    error: str | None = None


def get_payments(db: Session, customer_id: UUID) -> list[PaymentSummary]:
    """Read tool: list payments belonging strictly to the authenticated customer."""
    stmt = (
        select(Payment)
        .where(Payment.customer_id == customer_id)
        .order_by(Payment.paid_at.asc(), Payment.id.asc())
    )
    payments = list(db.scalars(stmt).all())
    if not payments:
        return []

    payment_ids = [p.id for p in payments]
    refund_rows = db.scalars(select(Refund).where(Refund.payment_id.in_(payment_ids))).all()
    refund_by_payment = {r.payment_id: r for r in refund_rows}

    return [
        PaymentSummary(
            id=p.id,
            subscription_id=p.subscription_id,
            amount_paise=p.amount_paise,
            currency=p.currency,
            status=p.status,
            provider_ref=p.provider_ref,
            duplicate_of_payment_id=p.duplicate_of_payment_id,
            paid_at=p.paid_at.isoformat(),
            already_refunded=(p.id in refund_by_payment or p.status == "refunded"),
            existing_refund_id=(refund_by_payment[p.id].id if p.id in refund_by_payment else None),
        )
        for p in payments
    ]


def refund_payment(
    db: Session,
    *,
    ticket_id: UUID,
    customer_id: UUID,
    payment_id: UUID,
    amount_paise: int,
    reason: str,
    idempotency_key: str,
) -> RefundResult:
    """Write tool: execute a single idempotent refund inside a DB transaction."""
    existing_log = db.scalar(select(ActionLog).where(ActionLog.idempotency_key == idempotency_key))
    if existing_log is not None and existing_log.result_payload is not None:
        payload = existing_log.result_payload
        return RefundResult(
            ok=bool(payload.get("ok", False)),
            status=str(payload.get("status", "replayed")),
            refund_id=UUID(payload["refund_id"]) if payload.get("refund_id") else None,
            amount_paise=payload.get("amount_paise"),
            idempotent_replay=True,
            error=payload.get("error"),
        )

    payment = db.scalar(select(Payment).where(Payment.id == payment_id).with_for_update())
    if payment is None:
        return RefundResult(
            ok=False,
            status="not_found",
            refund_id=None,
            amount_paise=None,
            idempotent_replay=False,
            error="Payment not found.",
        )

    if payment.customer_id != customer_id:
        return RefundResult(
            ok=False,
            status="forbidden",
            refund_id=None,
            amount_paise=None,
            idempotent_replay=False,
            error="Payment does not belong to authenticated customer.",
        )

    existing_refund = db.scalar(select(Refund).where(Refund.payment_id == payment_id))
    if existing_refund is not None:
        return RefundResult(
            ok=True,
            status="already_refunded",
            refund_id=existing_refund.id,
            amount_paise=existing_refund.amount_paise,
            idempotent_replay=True,
            error=None,
        )

    if payment.status != "succeeded":
        return RefundResult(
            ok=False,
            status="ineligible",
            refund_id=None,
            amount_paise=None,
            idempotent_replay=False,
            error=f"Payment status '{payment.status}' is not eligible for refund.",
        )

    if amount_paise <= 0 or amount_paise > payment.amount_paise:
        return RefundResult(
            ok=False,
            status="invalid_amount",
            refund_id=None,
            amount_paise=None,
            idempotent_replay=False,
            error="Refund amount must be positive and cannot exceed amount paid.",
        )

    refund = Refund(
        id=uuid4(),
        payment_id=payment.id,
        customer_id=customer_id,
        amount_paise=amount_paise,
        reason=reason,
        status="completed",
    )
    result_payload: dict[str, Any] = {
        "ok": True,
        "status": "completed",
        "refund_id": str(refund.id),
        "payment_id": str(payment.id),
        "amount_paise": amount_paise,
        "error": None,
    }
    action_log = ActionLog(
        id=uuid4(),
        ticket_id=ticket_id,
        action_type="refund_payment",
        idempotency_key=idempotency_key,
        request_payload={
            "customer_id": str(customer_id),
            "payment_id": str(payment.id),
            "amount_paise": amount_paise,
            "reason": reason,
        },
        result_payload=result_payload,
        status="succeeded",
    )

    try:
        db.add(refund)
        payment.status = "refunded"
        db.add(action_log)
        db.commit()
    except IntegrityError:
        db.rollback()
        # Race-safe fallback: return existing refund if created concurrently.
        existing_refund = db.scalar(select(Refund).where(Refund.payment_id == payment_id))
        if existing_refund is not None:
            return RefundResult(
                ok=True,
                status="already_refunded",
                refund_id=existing_refund.id,
                amount_paise=existing_refund.amount_paise,
                idempotent_replay=True,
            )
        raise

    return RefundResult(
        ok=True,
        status="completed",
        refund_id=refund.id,
        amount_paise=amount_paise,
        idempotent_replay=False,
    )
