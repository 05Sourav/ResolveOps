from typing import TypedDict
from uuid import UUID

from app.policy.gate import GateDecision
from app.tools.payments import PaymentSummary, RefundResult


class TicketState(TypedDict, total=False):
    ticket_id: UUID
    customer_id: UUID
    message: str

    # classify
    category: str

    # lookup_payments
    payments: list[PaymentSummary]

    # propose
    proposed_action: str
    proposed_payment_id: UUID | None
    proposed_amount_paise: int | None
    proposal_reason: str

    # check_policy
    gate_decision: GateDecision

    # execute
    execution_result: RefundResult | None

    # verify
    verified: bool
    verification_note: str

    # reply
    ticket_status: str
    final_action: str
    reply: str
    refund_id: UUID | None
    idempotent_replay: bool
