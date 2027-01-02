from dataclasses import dataclass, field
from typing import Any, Literal, Protocol

SupportCategory = Literal[
    "duplicate_charge",
    "refund_request",
    "cancellation",
    "billing_question",
    "escalation",
]

SupportProposalAction = Literal[
    "refund_payment",
    "cancel_subscription",
    "answer",
    "deny",
    "request_approval",
    "escalate",
]


@dataclass(frozen=True)
class SupportProposal:
    action: SupportProposalAction
    payload: dict[str, Any] = field(default_factory=dict)
    reason: str = ""
    tokens_used: int = 0


class SupportLLMProvider(Protocol):
    """Swappable LLM interface for full Phase 3 classification and proposal."""

    def classify_support_ticket(self, message: str) -> SupportCategory: ...

    def propose_support_action(
        self,
        *,
        category: str,
        message: str,
        subscriptions: list[dict[str, Any]],
        payments: list[dict[str, Any]],
        policy_chunks: list[dict[str, Any]],
    ) -> SupportProposal: ...


class MockSupportLLM:
    """Deterministic local provider for tests, CI, and zero-spend development."""

    def classify_support_ticket(self, message: str) -> SupportCategory:
        lowered = message.lower()

        # Unsupported actions always escalate.
        if any(
            kw in lowered
            for kw in ("upgrade", "downgrade", "custom gst", "invoice format", "delete all data")
        ):
            return "escalation"

        # Explicit duplicate-charge complaints.
        if any(
            kw in lowered
            for kw in (
                "twice",
                "duplicate",
                "double charge",
                "two ₹",
                "two attempts",
                "charged twice",
            )
        ):
            return "duplicate_charge"

        # General refund requests.
        if "refund" in lowered or "money back" in lowered:
            return "refund_request"

        # Cancellations or churn/switching signals.
        if any(kw in lowered for kw in ("cancel", "switch tools", "stop my subscription")):
            return "cancellation"

        # Plan, pricing, and failed-payment explanations.
        if any(
            kw in lowered
            for kw in ("cost", "price", "plan", "annual", "monthly", "why did my", "payment fail")
        ):
            return "billing_question"

        return "escalation"

    def propose_support_action(
        self,
        *,
        category: str,
        message: str,
        subscriptions: list[dict[str, Any]],
        payments: list[dict[str, Any]],
        policy_chunks: list[dict[str, Any]],
    ) -> SupportProposal:
        lowered = message.lower()

        if category == "duplicate_charge":
            for p in payments:
                if (
                    p.get("duplicate_of_payment_id") is not None
                    and p.get("status") == "succeeded"
                    and not p.get("already_refunded")
                ):
                    return SupportProposal(
                        action="refund_payment",
                        payload={
                            "payment_id": str(p["id"]),
                            "amount_paise": int(p["amount_paise"]),
                        },
                        reason="Proposing refund for verified duplicate payment.",
                        tokens_used=0,
                    )
            return SupportProposal(
                action="deny",
                reason="No unrefunded verified duplicate payment found.",
                tokens_used=0,
            )

        if category == "refund_request":
            # Prefer a payment explicitly referenced by provider_ref in the message.
            referenced = next(
                (p for p in payments if str(p.get("provider_ref", "")).lower() in lowered),
                None,
            )
            target = referenced or (payments[-1] if payments else None)
            if target is None:
                return SupportProposal(
                    action="escalate", reason="No payments found.", tokens_used=0
                )
            return SupportProposal(
                action="refund_payment",
                payload={
                    "payment_id": str(target["id"]),
                    "amount_paise": int(target["amount_paise"]),
                },
                reason="Proposing refund check for referenced payment.",
                tokens_used=0,
            )

        if category == "cancellation":
            explicit = any(
                phrase in lowered
                for phrase in ("please cancel", "cancel my", "cancel the", "end my subscription")
            )
            if not explicit:
                return SupportProposal(
                    action="answer",
                    reason="No explicit cancellation request detected.",
                    tokens_used=0,
                )
            if subscriptions:
                sub = subscriptions[0]
                return SupportProposal(
                    action="cancel_subscription",
                    payload={"subscription_id": str(sub["id"])},
                    reason="Explicit account-owner request to cancel subscription.",
                    tokens_used=0,
                )
            return SupportProposal(
                action="escalate",
                reason="No active subscription found to cancel.",
                tokens_used=0,
            )

        if category == "billing_question":
            topic = "failed_payment" if "fail" in lowered else "pricing"
            return SupportProposal(
                action="answer",
                payload={"topic": topic},
                reason="Answering billing question from policy chunks.",
                tokens_used=0,
            )

        return SupportProposal(
            action="escalate",
            reason="Unsupported or unclear request.",
            tokens_used=0,
        )
