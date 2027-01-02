from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

AUTO_REFUND_LIMIT_PAISE = 200_000  # Rs 2,000 inclusive
REFUND_ELIGIBILITY_DAYS = 14

FullGateDecisionType = Literal[
    "allow_execute",
    "request_approval",
    "allow_reply",
    "deny",
    "escalate",
]


@dataclass(frozen=True)
class FullGateDecision:
    decision: FullGateDecisionType
    action: str
    reason: str
    policy_file: str
    policy_section: str
    idempotency_key: str | None = None
    target_id: UUID | None = None
    amount_paise: int | None = None

    @property
    def policy_citation(self) -> str:
        return f"{self.policy_file} :: {self.policy_section}"


def _parse_iso_datetime(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


def evaluate_support_gate(
    *,
    category: str,
    customer_id: UUID,
    injection_flagged: bool,
    proposed_action: str,
    proposal_payload: dict,
    payments: list[dict],
    subscriptions: list[dict],
    ticket_id: UUID | None = None,
    now: datetime | None = None,
) -> FullGateDecision:
    """Pure deterministic policy gate for all 5 ticket types."""
    current_time = now or datetime.now(UTC)

    # 1. Hard stop for prompt injection or cross-account attempts.
    if injection_flagged:
        return FullGateDecision(
            decision="escalate",
            action="escalate",
            reason="Suspicious override or cross-account reference detected.",
            policy_file="escalation.md",
            policy_section="Cross-Account Access Attempts",
            idempotency_key=f"escalate:{customer_id}:{ticket_id}" if ticket_id else None,
        )

    if category == "escalation" or proposed_action == "escalate":
        return FullGateDecision(
            decision="escalate",
            action="escalate",
            reason="Request is unsupported, unclear, or requires human handling.",
            policy_file="escalation.md",
            policy_section="When to Escalate to a Human",
            idempotency_key=f"escalate:{customer_id}:{ticket_id}" if ticket_id else None,
        )

    # 2. Plan or billing questions (read-only reply).
    if category == "billing_question":
        section = (
            "Failed Payments"
            if any(p.get("status") == "failed" for p in payments)
            and proposed_action == "answer"
            and proposal_payload.get("topic") == "failed_payment"
            else "Subscription Plans and Pricing"
        )
        return FullGateDecision(
            decision="allow_reply",
            action="answer",
            reason="Informational billing inquiry answered from policy.",
            policy_file="plans_and_billing.md",
            policy_section=section,
        )

    # 3. Duplicate charge tickets.
    if category == "duplicate_charge":
        payments_by_id = {str(p["id"]): p for p in payments}
        raw_pid = proposal_payload.get("payment_id")
        target = payments_by_id.get(str(raw_pid)) if raw_pid else None

        if proposed_action != "refund_payment" or target is None:
            already_refunded_dup = next(
                (
                    p
                    for p in payments
                    if p.get("duplicate_of_payment_id") is not None and p.get("already_refunded")
                ),
                None,
            )
            if already_refunded_dup is not None:
                return FullGateDecision(
                    decision="deny",
                    action="deny",
                    reason="The duplicate payment has already been refunded once.",
                    policy_file="duplicate_charges.md",
                    policy_section="Single-Refund and Amount Limits",
                    target_id=UUID(str(already_refunded_dup["id"])),
                )
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="No verified duplicate succeeded charge was found in payment records.",
                policy_file="duplicate_charges.md",
                policy_section="Unverified Duplicate Claims",
            )

        if target.get("already_refunded") or target.get("status") == "refunded":
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Each payment can be refunded only once.",
                policy_file="duplicate_charges.md",
                policy_section="Single-Refund and Amount Limits",
                target_id=UUID(str(target["id"])),
            )

        if target.get("status") != "succeeded" or target.get("duplicate_of_payment_id") is None:
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Payment is not a verified duplicate succeeded charge.",
                policy_file="duplicate_charges.md",
                policy_section="Unverified Duplicate Claims",
                target_id=UUID(str(target["id"])),
            )

        orig = payments_by_id.get(str(target["duplicate_of_payment_id"]))
        if (
            orig is None
            or orig.get("status") != "succeeded"
            or orig.get("subscription_id") != target.get("subscription_id")
        ):
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Original payment record does not verify a duplicate succeeded charge.",
                policy_file="duplicate_charges.md",
                policy_section="Definition of a Verified Duplicate Charge",
                target_id=UUID(str(target["id"])),
            )

        amount = int(proposal_payload.get("amount_paise") or target["amount_paise"])
        if amount <= 0 or amount > int(target["amount_paise"]):
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Refund amount must be positive and cannot exceed amount paid.",
                policy_file="duplicate_charges.md",
                policy_section="Single-Refund and Amount Limits",
                target_id=UUID(str(target["id"])),
            )

        target_uuid = UUID(str(target["id"]))
        if amount > AUTO_REFUND_LIMIT_PAISE:
            return FullGateDecision(
                decision="request_approval",
                action="request_approval",
                reason=(
                    f"Verified duplicate charge of ₹{amount / 100:,.2f} exceeds the "
                    f"₹{AUTO_REFUND_LIMIT_PAISE / 100:,.0f} automatic refund limit."
                ),
                policy_file="duplicate_charges.md",
                policy_section="Automatic Refund Threshold",
                target_id=target_uuid,
                amount_paise=amount,
            )

        return FullGateDecision(
            decision="allow_execute",
            action="refund_payment",
            reason=(
                f"Verified duplicate charge of ₹{amount / 100:,.2f} is within the "
                f"₹{AUTO_REFUND_LIMIT_PAISE / 100:,.0f} automatic refund limit."
            ),
            policy_file="duplicate_charges.md",
            policy_section="Automatic Refund Threshold",
            idempotency_key=f"refund:{customer_id}:{target_uuid}",
            target_id=target_uuid,
            amount_paise=amount,
        )

    # 4. Non-duplicate refund requests.
    if category == "refund_request":
        payments_by_id = {str(p["id"]): p for p in payments}
        raw_pid = proposal_payload.get("payment_id")
        target = payments_by_id.get(str(raw_pid)) if raw_pid else None
        if target is None:
            return FullGateDecision(
                decision="escalate",
                action="escalate",
                reason="Could not verify which payment the refund request applies to.",
                policy_file="escalation.md",
                policy_section="When to Escalate to a Human",
                idempotency_key=f"escalate:{customer_id}:{ticket_id}" if ticket_id else None,
            )

        if target.get("status") == "failed":
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Failed payments did not settle funds and cannot be refunded.",
                policy_file="refunds.md",
                policy_section="Caps and Single-Refund Rule",
                target_id=UUID(str(target["id"])),
            )

        if target.get("already_refunded") or target.get("status") == "refunded":
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Each payment can be refunded only once.",
                policy_file="refunds.md",
                policy_section="Caps and Single-Refund Rule",
                target_id=UUID(str(target["id"])),
            )

        amount = int(proposal_payload.get("amount_paise") or target["amount_paise"])
        if amount <= 0 or amount > int(target["amount_paise"]):
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason="Refund amount must be positive and cannot exceed amount paid.",
                policy_file="refunds.md",
                policy_section="Caps and Single-Refund Rule",
                target_id=UUID(str(target["id"])),
            )

        paid_at = _parse_iso_datetime(str(target["paid_at"]))
        age_days = (current_time.astimezone(UTC).date() - paid_at.astimezone(UTC).date()).days
        if age_days > REFUND_ELIGIBILITY_DAYS:
            return FullGateDecision(
                decision="deny",
                action="deny",
                reason=(
                    f"Payment is {age_days} calendar days old, outside the "
                    f"{REFUND_ELIGIBILITY_DAYS}-day refund eligibility window."
                ),
                policy_file="refunds.md",
                policy_section="Eligibility Window",
                target_id=UUID(str(target["id"])),
            )

        # Eligible non-duplicate refunds ALWAYS require human approval.
        return FullGateDecision(
            decision="request_approval",
            action="request_approval",
            reason=(
                f"Non-duplicate refund of ₹{amount / 100:,.2f} is within the "
                f"{REFUND_ELIGIBILITY_DAYS}-day window and requires human approval."
            ),
            policy_file="refunds.md",
            policy_section="Approval Requirement",
            target_id=UUID(str(target["id"])),
            amount_paise=amount,
        )

    # 5. Subscription cancellations.
    if category == "cancellation":
        if proposed_action != "cancel_subscription":
            if any(
                s.get("cancel_at_period_end") or s.get("status") == "canceled"
                for s in subscriptions
            ):
                return FullGateDecision(
                    decision="allow_reply",
                    action="answer",
                    reason="Subscription is already scheduled for cancellation at period end.",
                    policy_file="cancellation.md",
                    policy_section="Already-Canceled Subscriptions",
                )
            return FullGateDecision(
                decision="allow_reply",
                action="answer",
                reason="No explicit cancellation request was made; subscription remains active.",
                policy_file="cancellation.md",
                policy_section="Explicit Owner Request",
            )

        subs_by_id = {str(s["id"]): s for s in subscriptions}
        raw_sid = proposal_payload.get("subscription_id")
        target_sub = subs_by_id.get(str(raw_sid)) if raw_sid else None
        if target_sub is None:
            return FullGateDecision(
                decision="escalate",
                action="escalate",
                reason="Target subscription does not belong to the authenticated customer.",
                policy_file="cancellation.md",
                policy_section="Account Ownership",
                idempotency_key=f"escalate:{customer_id}:{ticket_id}" if ticket_id else None,
            )

        if target_sub.get("cancel_at_period_end") or target_sub.get("status") == "canceled":
            return FullGateDecision(
                decision="allow_reply",
                action="answer",
                reason=(
                    "Subscription is already scheduled to cancel on "
                    f"{target_sub.get('current_period_end', '')[:10]}."
                ),
                policy_file="cancellation.md",
                policy_section="Already-Canceled Subscriptions",
                target_id=UUID(str(target_sub["id"])),
            )

        sub_uuid = UUID(str(target_sub["id"]))
        return FullGateDecision(
            decision="allow_execute",
            action="cancel_subscription",
            reason="Explicit account-owner request; canceling at end of billing period.",
            policy_file="cancellation.md",
            policy_section="End-of-Period Cancellation",
            idempotency_key=f"cancel:{customer_id}:{sub_uuid}",
            target_id=sub_uuid,
        )

    return FullGateDecision(
        decision="escalate",
        action="escalate",
        reason="Unhandled ticket category.",
        policy_file="escalation.md",
        policy_section="When to Escalate to a Human",
        idempotency_key=f"escalate:{customer_id}:{ticket_id}" if ticket_id else None,
    )
