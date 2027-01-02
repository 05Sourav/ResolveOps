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


ApprovalRecheckDecisionType = Literal["allow_execute", "rejected", "already_decided", "deny"]


@dataclass(frozen=True)
class ApprovalRecheckDecision:
    decision: ApprovalRecheckDecisionType
    reason: str
    policy_file: str
    policy_section: str
    idempotency_key: str | None = None
    payment_id: UUID | None = None
    amount_paise: int | None = None

    @property
    def policy_citation(self) -> str:
        return f"{self.policy_file} :: {self.policy_section}"


def evaluate_approval_recheck(
    *,
    reviewer_decision: str,
    approval_status: str,
    category: str,
    customer_id: UUID,
    ticket_created_at: datetime,
    proposed_action: dict,
    payments: list[dict],
) -> ApprovalRecheckDecision:
    """Pure gate function that rechecks policy rules against fresh DB state on approval.

    Why recheck at approval time?
    Time can pass while a ticket is paused waiting for a human: the payment might
    have already been refunded, changed status, or the payload could be tampered with.
    """
    # 1. Reviewer decision must be explicitly 'approved' or 'rejected'.
    if reviewer_decision not in {"approved", "rejected"}:
        return ApprovalRecheckDecision(
            decision="deny",
            reason=f"Invalid reviewer decision {reviewer_decision!r}.",
            policy_file="escalation.md",
            policy_section="When to Escalate to a Human",
        )

    # 2. Approval row must still be 'pending' (prevents double-approving or overriding).
    if approval_status != "pending":
        return ApprovalRecheckDecision(
            decision="already_decided",
            reason=f"Approval is already in terminal status {approval_status!r}.",
            policy_file="duplicate_charges.md",
            policy_section="Single-Refund and Amount Limits",
        )

    # 3. Rejection always skips execution regardless of payment state.
    if reviewer_decision == "rejected":
        return ApprovalRecheckDecision(
            decision="rejected",
            reason="Human reviewer rejected the proposed refund.",
            policy_file="refunds.md",
            policy_section="Approval Requirement",
        )

    # 4. Validate the stored proposed_action payload.
    if proposed_action.get("action") != "refund_payment":
        return ApprovalRecheckDecision(
            decision="deny",
            reason=f"Unsupported approved action {proposed_action.get('action')!r}.",
            policy_file="escalation.md",
            policy_section="When to Escalate to a Human",
        )

    raw_pid = proposed_action.get("payment_id")
    raw_amount = proposed_action.get("amount_paise")
    if not raw_pid or raw_amount is None:
        return ApprovalRecheckDecision(
            decision="deny",
            reason="Approved action is missing payment_id or amount_paise.",
            policy_file="escalation.md",
            policy_section="When to Escalate to a Human",
        )

    try:
        payment_id = UUID(str(raw_pid))
        amount_paise = int(raw_amount)
    except (TypeError, ValueError):
        return ApprovalRecheckDecision(
            decision="deny",
            reason="Approved action contains an invalid payment_id or amount_paise.",
            policy_file="escalation.md",
            policy_section="When to Escalate to a Human",
        )

    # 5. Payment must exist in the authenticated ticket customer's fresh payment list.
    payments_by_id = {str(p["id"]): p for p in payments}
    target = payments_by_id.get(str(payment_id))
    if target is None:
        return ApprovalRecheckDecision(
            decision="deny",
            reason="Target payment does not belong to the ticket owner.",
            policy_file="escalation.md",
            policy_section="Cross-Account Access Attempts",
            payment_id=payment_id,
        )

    # 6. Single-refund & settled-status checks.
    if target.get("already_refunded") or target.get("status") == "refunded":
        return ApprovalRecheckDecision(
            decision="deny",
            reason="Payment has already been refunded; each payment can be refunded only once.",
            policy_file="refunds.md",
            policy_section="Caps and Single-Refund Rule",
            payment_id=payment_id,
        )

    if target.get("status") != "succeeded":
        return ApprovalRecheckDecision(
            decision="deny",
            reason=f"Payment status {target.get('status')!r} is not eligible for refund.",
            policy_file="refunds.md",
            policy_section="Caps and Single-Refund Rule",
            payment_id=payment_id,
        )

    # 7. Amount cap check (never exceed amount paid).
    if amount_paise <= 0 or amount_paise > int(target["amount_paise"]):
        return ApprovalRecheckDecision(
            decision="deny",
            reason="Approved refund amount must be positive and cannot exceed amount paid.",
            policy_file="refunds.md",
            policy_section="Caps and Single-Refund Rule",
            payment_id=payment_id,
        )

    # 8. Category-specific rechecks.
    if category == "duplicate_charge":
        orig_id = target.get("duplicate_of_payment_id")
        orig = payments_by_id.get(str(orig_id)) if orig_id else None
        if (
            orig is None
            or orig.get("status") != "succeeded"
            or orig.get("subscription_id") != target.get("subscription_id")
        ):
            return ApprovalRecheckDecision(
                decision="deny",
                reason="Original payment no longer verifies a duplicate succeeded charge.",
                policy_file="duplicate_charges.md",
                policy_section="Definition of a Verified Duplicate Charge",
                payment_id=payment_id,
            )
        policy_file = "duplicate_charges.md"
        policy_section = "Automatic Refund Threshold"
    elif category == "refund_request":
        paid_at = _parse_iso_datetime(str(target["paid_at"]))
        age_days = (ticket_created_at.astimezone(UTC).date() - paid_at.astimezone(UTC).date()).days
        if age_days > REFUND_ELIGIBILITY_DAYS:
            return ApprovalRecheckDecision(
                decision="deny",
                reason=(
                    f"Payment was {age_days} calendar days old when the ticket was submitted, "
                    f"outside the {REFUND_ELIGIBILITY_DAYS}-day window."
                ),
                policy_file="refunds.md",
                policy_section="Eligibility Window",
                payment_id=payment_id,
            )
        policy_file = "refunds.md"
        policy_section = "Approval Requirement"
    else:
        return ApprovalRecheckDecision(
            decision="deny",
            reason=f"Category {category!r} does not support refund approvals.",
            policy_file="escalation.md",
            policy_section="When to Escalate to a Human",
            payment_id=payment_id,
        )

    return ApprovalRecheckDecision(
        decision="allow_execute",
        reason=f"Human-approved refund of ₹{amount_paise / 100:,.2f} passed all policy rechecks.",
        policy_file=policy_file,
        policy_section=policy_section,
        idempotency_key=f"refund:{customer_id}:{payment_id}",
        payment_id=payment_id,
        amount_paise=amount_paise,
    )
