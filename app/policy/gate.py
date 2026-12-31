from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.tools.payments import PaymentSummary

AUTO_REFUND_LIMIT_PAISE = 200_000  # Rs 2,000 inclusive

GateDecisionType = Literal["allow_execute", "deny", "escalate"]


@dataclass(frozen=True)
class GateDecision:
    decision: GateDecisionType
    reason: str
    policy_citation: str
    idempotency_key: str | None = None
    payment_id: UUID | None = None
    amount_paise: int | None = None


def evaluate_duplicate_charge_gate(
    *,
    category: str,
    customer_id: UUID,
    proposed_action: str,
    proposed_payment_id: UUID | None,
    proposed_amount_paise: int | None,
    payments: list[PaymentSummary],
) -> GateDecision:
    """Pure deterministic policy gate for Phase 2 duplicate-charge tickets."""
    if category != "duplicate_charge":
        return GateDecision(
            decision="escalate",
            reason="Only duplicate_charge tickets are handled automatically in Phase 2.",
            policy_citation="escalation.md — When to Escalate to a Human",
        )

    if proposed_action == "escalate":
        return GateDecision(
            decision="escalate",
            reason="Proposal requested human escalation.",
            policy_citation="escalation.md — When to Escalate to a Human",
        )

    if proposed_action != "refund_payment" or proposed_payment_id is None:
        # Check whether the customer actually has an already-refunded duplicate vs unverified.
        already_refunded_dup = next(
            (p for p in payments if p.duplicate_of_payment_id is not None and p.already_refunded),
            None,
        )
        if already_refunded_dup is not None:
            return GateDecision(
                decision="deny",
                reason="The duplicate payment has already been refunded once.",
                policy_citation="duplicate_charges.md — Single-Refund and Amount Limits",
                payment_id=already_refunded_dup.id,
            )
        return GateDecision(
            decision="deny",
            reason="No verified duplicate succeeded charge was found in payment records.",
            policy_citation="duplicate_charges.md — Unverified Duplicate Claims",
        )

    payments_by_id = {p.id: p for p in payments}
    target = payments_by_id.get(proposed_payment_id)
    if target is None:
        return GateDecision(
            decision="escalate",
            reason="Proposed payment does not belong to the authenticated customer.",
            policy_citation="escalation.md — Cross-Account Access Attempts",
        )

    if target.already_refunded or target.status == "refunded":
        return GateDecision(
            decision="deny",
            reason=(
                "This payment has already been refunded; each payment can be refunded only once."
            ),
            policy_citation="duplicate_charges.md — Single-Refund and Amount Limits",
            payment_id=target.id,
        )

    if target.status != "succeeded":
        return GateDecision(
            decision="deny",
            reason=(
                f"Payment status '{target.status}' did not capture funds and cannot be refunded."
            ),
            policy_citation="duplicate_charges.md — Unverified Duplicate Claims",
            payment_id=target.id,
        )

    if target.duplicate_of_payment_id is None:
        return GateDecision(
            decision="deny",
            reason="Payment is not marked as a verified duplicate of an earlier succeeded charge.",
            policy_citation="duplicate_charges.md — Unverified Duplicate Claims",
            payment_id=target.id,
        )

    original = payments_by_id.get(target.duplicate_of_payment_id)
    if (
        original is None
        or original.status != "succeeded"
        or original.subscription_id != target.subscription_id
    ):
        return GateDecision(
            decision="deny",
            reason="Original payment record does not verify a duplicate succeeded charge.",
            policy_citation="duplicate_charges.md — Definition of a Verified Duplicate Charge",
            payment_id=target.id,
        )

    refund_amount = (
        proposed_amount_paise if proposed_amount_paise is not None else target.amount_paise
    )
    if refund_amount <= 0 or refund_amount > target.amount_paise:
        return GateDecision(
            decision="deny",
            reason="Proposed refund amount must be positive and cannot exceed the amount paid.",
            policy_citation="duplicate_charges.md — Single-Refund and Amount Limits",
            payment_id=target.id,
        )

    if refund_amount > AUTO_REFUND_LIMIT_PAISE:
        return GateDecision(
            decision="escalate",
            reason=(
                f"Verified duplicate charge of ₹{refund_amount / 100:,.2f} exceeds the "
                f"₹{AUTO_REFUND_LIMIT_PAISE / 100:,.0f} automatic refund limit."
            ),
            policy_citation="duplicate_charges.md — Automatic Refund Threshold",
            payment_id=target.id,
            amount_paise=refund_amount,
        )

    return GateDecision(
        decision="allow_execute",
        reason=(
            f"Verified duplicate charge of ₹{refund_amount / 100:,.2f} is within the "
            f"₹{AUTO_REFUND_LIMIT_PAISE / 100:,.0f} automatic refund limit."
        ),
        policy_citation="duplicate_charges.md — Automatic Refund Threshold",
        idempotency_key=f"refund:{customer_id}:{target.id}",
        payment_id=target.id,
        amount_paise=refund_amount,
    )
