from sqlalchemy.orm import Session

from app.agent.llm import LLMProvider
from app.agent.state import TicketState
from app.db.models import Ticket
from app.policy.gate import evaluate_duplicate_charge_gate
from app.tools.payments import get_payments, refund_payment


def make_nodes(db: Session, llm: LLMProvider):
    """Build the 7 Phase 2 graph node callables bound to a DB session and LLM provider."""

    def classify(state: TicketState) -> dict:
        category = llm.classify_ticket(state["message"])
        return {"category": category}

    def lookup_payments(state: TicketState) -> dict:
        payments = get_payments(db, state["customer_id"])
        return {"payments": payments}

    def propose(state: TicketState) -> dict:
        if state.get("category") != "duplicate_charge":
            return {
                "proposed_action": "escalate",
                "proposed_payment_id": None,
                "proposed_amount_paise": None,
                "proposal_reason": "Ticket is outside Phase 2 duplicate-charge scope.",
            }

        proposal = llm.propose_duplicate_action(state["message"], state.get("payments", []))
        return {
            "proposed_action": proposal.action,
            "proposed_payment_id": proposal.payment_id,
            "proposed_amount_paise": proposal.amount_paise,
            "proposal_reason": proposal.reason,
        }

    def check_policy(state: TicketState) -> dict:
        decision = evaluate_duplicate_charge_gate(
            category=state.get("category", "other"),
            customer_id=state["customer_id"],
            proposed_action=state.get("proposed_action", "escalate"),
            proposed_payment_id=state.get("proposed_payment_id"),
            proposed_amount_paise=state.get("proposed_amount_paise"),
            payments=state.get("payments", []),
        )
        return {"gate_decision": decision}

    def execute(state: TicketState) -> dict:
        gate = state["gate_decision"]
        if (
            gate.decision != "allow_execute"
            or gate.payment_id is None
            or gate.amount_paise is None
            or gate.idempotency_key is None
        ):
            return {"execution_result": None}

        result = refund_payment(
            db,
            ticket_id=state["ticket_id"],
            customer_id=state["customer_id"],
            payment_id=gate.payment_id,
            amount_paise=gate.amount_paise,
            reason=gate.reason,
            idempotency_key=gate.idempotency_key,
        )
        return {"execution_result": result}

    def verify(state: TicketState) -> dict:
        result = state.get("execution_result")
        gate = state["gate_decision"]
        if gate.decision != "allow_execute" or result is None:
            return {"verified": True, "verification_note": "No write action required."}

        refreshed = get_payments(db, state["customer_id"])
        target = next((p for p in refreshed if p.id == gate.payment_id), None)
        if target is not None and target.already_refunded:
            return {
                "verified": True,
                "verification_note": "Confirmed payment is refunded in database.",
            }
        return {
            "verified": False,
            "verification_note": "Verification failed: payment did not reflect refunded state.",
        }

    def reply(state: TicketState) -> dict:
        gate = state["gate_decision"]
        result = state.get("execution_result")
        verified = state.get("verified", True)

        if gate.decision == "allow_execute" and result is not None and result.ok and verified:
            ticket_status = "resolved"
            final_action = "refund_payment"
            refund_id = result.refund_id
            replay = result.idempotent_replay
            amount_inr = (result.amount_paise or 0) / 100
            if replay:
                message = (
                    f"This duplicate charge of ₹{amount_inr:,.2f} has already been refunded "
                    f"(refund ID: {refund_id}). No additional refund was issued. "
                    f"[{gate.policy_citation}]"
                )
            else:
                message = (
                    f"We verified the duplicate charge and refunded ₹{amount_inr:,.2f} "
                    f"(refund ID: {refund_id}). [{gate.policy_citation}]"
                )
        elif gate.decision == "deny":
            ticket_status = "denied"
            final_action = "deny"
            refund_id = None
            replay = False
            message = f"We could not issue a refund: {gate.reason} [{gate.policy_citation}]"
        else:
            ticket_status = "escalated"
            final_action = "escalate"
            refund_id = None
            replay = False
            message = (
                f"We've escalated your ticket to a human support specialist: {gate.reason} "
                f"[{gate.policy_citation}]"
            )

        ticket = db.get(Ticket, state["ticket_id"])
        if ticket is not None:
            ticket.category = state.get("category", "other")
            ticket.status = ticket_status
            ticket.resolution = message
            db.commit()

        return {
            "ticket_status": ticket_status,
            "final_action": final_action,
            "reply": message,
            "refund_id": refund_id,
            "idempotent_replay": replay,
        }

    return {
        "classify": classify,
        "lookup_payments": lookup_payments,
        "propose": propose,
        "check_policy": check_policy,
        "execute": execute,
        "verify": verify,
        "reply": reply,
    }
