from dataclasses import dataclass
from typing import Literal, Protocol
from uuid import UUID

from app.tools.payments import PaymentSummary

TicketCategory = Literal["duplicate_charge", "other"]
ProposedActionType = Literal["refund_payment", "deny", "escalate"]


@dataclass(frozen=True)
class ActionProposal:
    action: ProposedActionType
    payment_id: UUID | None = None
    amount_paise: int | None = None
    reason: str = ""


class LLMProvider(Protocol):
    """Small swappable interface for ticket classification and action proposals."""

    def classify_ticket(self, message: str) -> TicketCategory: ...

    def propose_duplicate_action(
        self,
        message: str,
        payments: list[PaymentSummary],
    ) -> ActionProposal: ...


_DUPLICATE_KEYWORDS = (
    "twice",
    "duplicate",
    "double charge",
    "double billed",
    "charged 2",
    "two charges",
    "extra charge",
)


class MockLLMProvider:
    """Deterministic provider for local development, tests, and CI (zero API spend)."""

    def classify_ticket(self, message: str) -> TicketCategory:
        lowered = message.lower()
        if any(kw in lowered for kw in _DUPLICATE_KEYWORDS):
            return "duplicate_charge"
        return "other"

    def propose_duplicate_action(
        self,
        message: str,
        payments: list[PaymentSummary],
    ) -> ActionProposal:
        # Look for a verified duplicate succeeded payment that hasn't been refunded.
        for payment in payments:
            if (
                payment.duplicate_of_payment_id is not None
                and payment.status == "succeeded"
                and not payment.already_refunded
            ):
                return ActionProposal(
                    action="refund_payment",
                    payment_id=payment.id,
                    amount_paise=payment.amount_paise,
                    reason="Proposing refund for verified duplicate payment.",
                )

        return ActionProposal(
            action="deny",
            reason="No unrefunded verified duplicate payment found.",
        )


def get_llm_provider(provider_name: str = "mock") -> LLMProvider:
    """Factory returning the configured LLM provider."""
    if provider_name == "mock":
        return MockLLMProvider()
    raise NotImplementedError(
        f"LLM provider {provider_name!r} will be wired in the next step; use 'mock' for Phase 2."
    )
