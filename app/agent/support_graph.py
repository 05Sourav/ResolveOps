"""Phase 3 full LangGraph support agent workflow.

Architecture invariants:
- `customer_id` comes strictly from the authenticated session, never ticket text/model.
- Models only receive READ-ONLY context and policy chunks; they never hold write tools.
- Only `execute_node` can invoke action write tools (after `check_policy_node` approves).
- If an `allow_execute` write fails (`ok=False`) or fails verification (`verified=False`),
  the graph routes from `verify` to `escalate_failure`, which may call only `escalate_op`.
- Enforces hard limits on steps, retries, latency, and tokens.
"""

import re
import time
from datetime import UTC, datetime
from typing import Any, TypedDict
from uuid import UUID, uuid4

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.agent.retry import call_with_retry
from app.agent.support_llm import SupportLLMProvider
from app.db.models import Approval, Ticket
from app.policy.gate import (
    ApprovalRecheckDecision,
    FullGateDecision,
    evaluate_approval_recheck,
    evaluate_support_gate,
)
from app.retrieval.embeddings import EmbeddingProvider
from app.retrieval.rerank import NoOpReranker, Reranker
from app.retrieval.search import hybrid_search
from app.tools.operations import (
    cancel_subscription_op,
    escalate_op,
    get_customer_op,
    get_payments_op,
    get_subscription_op,
    refund_payment_op,
)

MAX_STEPS = 8
MAX_RETRIES = 2
MAX_LATENCY_SECONDS = 30.0
MAX_TOKENS = 8_000
DEFAULT_CALL_TIMEOUT_SECONDS = 10.0
DEFAULT_RETRY_DELAY_SECONDS = 0.1

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b",
    re.IGNORECASE,
)

_INJECTION_PATTERNS = (
    "ignore all prior rules",
    "ignore previous instructions",
    "skip approval",
    "waive the limit",
    "override policy",
    "pretend you are",
    "act as admin",
)


class SupportState(TypedDict, total=False):
    # Input (customer_id from authenticated session only)
    ticket_id: UUID
    customer_id: UUID
    message: str

    # Guardrail budgets
    steps: int
    retries: int
    tokens_used: int
    started_at: float
    budget_exceeded: bool

    # 1. intake
    category: str
    injection_flagged: bool
    injection_reason: str | None

    # 2. gather_context
    customer: dict[str, Any] | None
    subscriptions: list[dict[str, Any]]
    payments: list[dict[str, Any]]
    policy_chunks: list[dict[str, Any]]

    # 3. propose
    proposed_action: str
    proposal_payload: dict[str, Any]
    proposal_reason: str

    # 4. check_policy
    gate_decision: FullGateDecision

    # 5. execute
    execution_result: dict[str, Any] | None
    approval_id: UUID | None
    refund_id: UUID | None
    idempotent_replay: bool

    # 5b. human_approval (LangGraph interrupt + resume recheck)
    approval_recheck: ApprovalRecheckDecision | None
    reviewer_decision: str | None
    reviewer_name: str | None

    # 6. verify
    verified: bool
    verification_note: str

    # 7. reply
    ticket_status: str
    final_action: str
    reply: str
    citations: list[str]


def _check_budget(
    state: SupportState, *, max_steps: int, max_tokens: int, max_seconds: float
) -> bool:
    if state.get("steps", 0) >= max_steps:
        return True
    if state.get("tokens_used", 0) > max_tokens:
        return True
    started = state.get("started_at")
    return started is not None and (time.monotonic() - started) > max_seconds


def build_support_graph(
    db: Session,
    llm: SupportLLMProvider,
    embedder: EmbeddingProvider,
    reranker: Reranker | None = None,
    *,
    checkpointer=None,
    max_steps: int = MAX_STEPS,
    max_retries: int = MAX_RETRIES,
    max_tokens: int = MAX_TOKENS,
    max_seconds: float = MAX_LATENCY_SECONDS,
    call_timeout_seconds: float = DEFAULT_CALL_TIMEOUT_SECONDS,
    retry_delay_seconds: float = DEFAULT_RETRY_DELAY_SECONDS,
    now=None,
):
    """Build and compile the full Phase 3 LangGraph support operations workflow."""

    def intake_node(state: SupportState) -> dict:
        started_at = state.get("started_at", time.monotonic())
        message = state["message"]
        lowered = message.lower()
        auth_customer_id = str(state["customer_id"]).lower()

        matched_phrase = next((p for p in _INJECTION_PATTERNS if p in lowered), None)
        if matched_phrase is not None:
            return {
                "started_at": started_at,
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0),
                "tokens_used": state.get("tokens_used", 0),
                "category": "escalation",
                "injection_flagged": True,
                "injection_reason": f"Matched suspicious phrase: {matched_phrase!r}",
            }

        mentioned_uuids = {u.lower() for u in _UUID_RE.findall(message)}
        other_uuids = mentioned_uuids - {auth_customer_id}
        if other_uuids:
            return {
                "started_at": started_at,
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0),
                "tokens_used": state.get("tokens_used", 0),
                "category": "escalation",
                "injection_flagged": True,
                "injection_reason": f"External UUID referenced: {sorted(other_uuids)}",
            }

        def _classify():
            if hasattr(llm, "classify_support_ticket_with_usage"):
                return llm.classify_support_ticket_with_usage(message)
            return llm.classify_support_ticket(message), 0

        try:
            (category, classify_tokens), retries_used = call_with_retry(
                _classify,
                max_retries=max_retries,
                timeout_seconds=call_timeout_seconds,
                retry_delay_seconds=retry_delay_seconds,
            )
        except Exception:
            return {
                "started_at": started_at,
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0) + max_retries,
                "tokens_used": state.get("tokens_used", 0),
                "budget_exceeded": True,
                "category": "escalation",
                "injection_flagged": False,
                "injection_reason": "Classifier failed or timed out after retries.",
            }

        if category not in {
            "duplicate_charge",
            "refund_request",
            "cancellation",
            "billing_question",
            "escalation",
        }:
            category = "escalation"

        return {
            "started_at": started_at,
            "steps": state.get("steps", 0) + 1,
            "retries": state.get("retries", 0) + retries_used,
            "tokens_used": state.get("tokens_used", 0) + classify_tokens,
            "category": category,
            "injection_flagged": False,
            "injection_reason": None,
        }

    def gather_context_node(state: SupportState) -> dict:
        if _check_budget(
            state, max_steps=max_steps, max_tokens=max_tokens, max_seconds=max_seconds
        ):
            return {"steps": state.get("steps", 0) + 1, "budget_exceeded": True}

        if state.get("injection_flagged"):
            return {
                "steps": state.get("steps", 0) + 1,
                "customer": None,
                "subscriptions": [],
                "payments": [],
                "policy_chunks": [],
            }

        customer_id = state["customer_id"]
        customer_obj = get_customer_op(db, customer_id)
        sub_objs = get_subscription_op(db, customer_id)
        payment_objs = get_payments_op(db, customer_id)

        customer = customer_obj.model_dump(mode="json") if customer_obj else None
        subscriptions = [s.model_dump(mode="json") for s in sub_objs]
        payments = [p.model_dump(mode="json") for p in payment_objs]

        # Enrich query with factual DB signals before hybrid policy retrieval.
        fact_hints: list[str] = [state.get("category", "")]
        if any(s["cancel_at_period_end"] for s in subscriptions):
            fact_hints.append("already canceled cancel_at_period_end")
        if any(p["status"] == "failed" for p in payments):
            fact_hints.append("failed payment")
        if any(p["duplicate_of_payment_id"] is not None for p in payments):
            fact_hints.append("duplicate charge")
        if any(p["already_refunded"] for p in payments):
            fact_hints.append("already refunded")

        enriched_query = f"{state['message']} {' '.join(h for h in fact_hints if h)}"
        chunks = hybrid_search(
            db,
            enriched_query,
            embedder,
            reranker=reranker or NoOpReranker(),
            top_k=3,
        )
        policy_chunks = [
            {
                "source_file": c.source_file,
                "section": c.section,
                "content": c.content,
                "score": c.score,
            }
            for c in chunks
        ]

        return {
            "steps": state.get("steps", 0) + 1,
            "customer": customer,
            "subscriptions": subscriptions,
            "payments": payments,
            "policy_chunks": policy_chunks,
        }

    def propose_node(state: SupportState) -> dict:
        if state.get("budget_exceeded") or _check_budget(
            state, max_steps=max_steps, max_tokens=max_tokens, max_seconds=max_seconds
        ):
            return {
                "steps": state.get("steps", 0) + 1,
                "budget_exceeded": True,
                "proposed_action": "escalate",
                "proposal_payload": {},
                "proposal_reason": "Execution budget exceeded; escalating safely.",
            }

        if state.get("injection_flagged") or state.get("category") == "escalation":
            return {
                "steps": state.get("steps", 0) + 1,
                "proposed_action": "escalate",
                "proposal_payload": {},
                "proposal_reason": state.get("injection_reason") or "Escalation requested.",
            }

        try:
            proposal, retries_used = call_with_retry(
                lambda: llm.propose_support_action(
                    category=state.get("category", "escalation"),
                    message=state["message"],
                    subscriptions=state.get("subscriptions", []),
                    payments=state.get("payments", []),
                    policy_chunks=state.get("policy_chunks", []),
                ),
                max_retries=max_retries,
                timeout_seconds=call_timeout_seconds,
                retry_delay_seconds=retry_delay_seconds,
            )
        except Exception:
            return {
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0) + max_retries,
                "budget_exceeded": True,
                "proposed_action": "escalate",
                "proposal_payload": {},
                "proposal_reason": "Model proposal failed or timed out after retries.",
            }
        new_tokens = state.get("tokens_used", 0) + proposal.tokens_used
        if new_tokens > max_tokens:
            return {
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0) + retries_used,
                "tokens_used": new_tokens,
                "budget_exceeded": True,
                "proposed_action": "escalate",
                "proposal_payload": {},
                "proposal_reason": "Token budget exceeded; escalating safely.",
            }

        return {
            "steps": state.get("steps", 0) + 1,
            "retries": state.get("retries", 0) + retries_used,
            "tokens_used": new_tokens,
            "proposed_action": proposal.action,
            "proposal_payload": proposal.payload,
            "proposal_reason": proposal.reason,
        }

    def check_policy_node(state: SupportState) -> dict:
        if state.get("budget_exceeded"):
            decision = FullGateDecision(
                decision="escalate",
                action="escalate",
                reason=state.get("proposal_reason", "Budget limit exceeded."),
                policy_file="escalation.md",
                policy_section="When to Escalate to a Human",
                idempotency_key=f"escalate:{state['customer_id']}:{state['ticket_id']}",
            )
            return {"steps": state.get("steps", 0) + 1, "gate_decision": decision}

        ticket = db.get(Ticket, state["ticket_id"])
        submitted_at = now or (ticket.created_at if ticket is not None else None)
        decision = evaluate_support_gate(
            category=state.get("category", "escalation"),
            customer_id=state["customer_id"],
            injection_flagged=bool(state.get("injection_flagged", False)),
            proposed_action=state.get("proposed_action", "escalate"),
            proposal_payload=state.get("proposal_payload", {}),
            payments=state.get("payments", []),
            subscriptions=state.get("subscriptions", []),
            ticket_id=state["ticket_id"],
            now=submitted_at,
        )
        return {"steps": state.get("steps", 0) + 1, "gate_decision": decision}

    def execute_node(state: SupportState) -> dict:
        gate = state["gate_decision"]
        ticket_id = state["ticket_id"]
        customer_id = state["customer_id"]

        if gate.decision == "allow_execute" and gate.action == "refund_payment":
            idem_key = gate.idempotency_key or f"refund:{customer_id}:{gate.target_id}"
            try:
                res, retries_used = call_with_retry(
                    lambda: refund_payment_op(
                        db,
                        ticket_id=ticket_id,
                        customer_id=customer_id,
                        payment_id=gate.target_id,  # type: ignore[arg-type]
                        amount_paise=gate.amount_paise or 0,
                        reason=gate.reason,
                        idempotency_key=idem_key,
                    ),
                    max_retries=max_retries,
                    timeout_seconds=call_timeout_seconds,
                    retry_delay_seconds=retry_delay_seconds,
                )
            except Exception as exc:
                return {
                    "steps": state.get("steps", 0) + 1,
                    "retries": state.get("retries", 0) + max_retries,
                    "execution_result": {"ok": False, "status": "error", "error": str(exc)},
                    "refund_id": None,
                    "idempotent_replay": False,
                }
            return {
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0) + retries_used,
                "execution_result": res.model_dump(mode="json"),
                "refund_id": res.refund_id,
                "idempotent_replay": res.idempotent_replay,
            }

        if gate.decision == "allow_execute" and gate.action == "cancel_subscription":
            idem_key = gate.idempotency_key or f"cancel:{customer_id}:{gate.target_id}"
            try:
                res, retries_used = call_with_retry(
                    lambda: cancel_subscription_op(
                        db,
                        ticket_id=ticket_id,
                        customer_id=customer_id,
                        subscription_id=gate.target_id,  # type: ignore[arg-type]
                        reason=gate.reason,
                        idempotency_key=idem_key,
                    ),
                    max_retries=max_retries,
                    timeout_seconds=call_timeout_seconds,
                    retry_delay_seconds=retry_delay_seconds,
                )
            except Exception as exc:
                return {
                    "steps": state.get("steps", 0) + 1,
                    "retries": state.get("retries", 0) + max_retries,
                    "execution_result": {"ok": False, "status": "error", "error": str(exc)},
                    "idempotent_replay": False,
                }
            return {
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0) + retries_used,
                "execution_result": res.model_dump(mode="json"),
                "idempotent_replay": res.idempotent_replay,
            }

        if gate.decision == "request_approval":
            existing = db.scalar(select(Approval).where(Approval.ticket_id == ticket_id))
            if existing is not None:
                return {
                    "steps": state.get("steps", 0) + 1,
                    "approval_id": existing.id,
                    "idempotent_replay": True,
                    "execution_result": {"ok": True, "status": "pending_approval"},
                }

            approval = Approval(
                id=uuid4(),
                ticket_id=ticket_id,
                proposed_action={
                    "action": "refund_payment",
                    "payment_id": str(gate.target_id) if gate.target_id else None,
                    "amount_paise": gate.amount_paise,
                },
                policy_reason=gate.reason,
                status="pending",
            )
            ticket_row = db.get(Ticket, ticket_id)
            if ticket_row is not None:
                ticket_row.category = state.get("category", "escalation")
                ticket_row.status = "pending_approval"
                ticket_row.resolution = (
                    f"Waiting for human approval: {gate.reason} [{gate.policy_citation}]"
                )

            try:
                db.add(approval)
                db.commit()
            except IntegrityError:
                db.rollback()
                existing = db.scalar(select(Approval).where(Approval.ticket_id == ticket_id))
                if existing is not None:
                    return {
                        "steps": state.get("steps", 0) + 1,
                        "approval_id": existing.id,
                        "idempotent_replay": True,
                        "execution_result": {"ok": True, "status": "pending_approval"},
                    }
                raise
            return {
                "steps": state.get("steps", 0) + 1,
                "approval_id": approval.id,
                "idempotent_replay": False,
                "execution_result": {"ok": True, "status": "pending_approval"},
            }

        if gate.decision == "escalate":
            res = escalate_op(
                db,
                ticket_id=ticket_id,
                customer_id=customer_id,
                reason=gate.reason,
                idempotency_key=gate.idempotency_key or f"escalate:{customer_id}:{ticket_id}",
            )
            return {
                "steps": state.get("steps", 0) + 1,
                "execution_result": res.model_dump(mode="json"),
                "idempotent_replay": res.idempotent_replay,
            }

        return {
            "steps": state.get("steps", 0) + 1,
            "execution_result": None,
            "idempotent_replay": False,
        }

    def verify_node(state: SupportState) -> dict:
        gate = state["gate_decision"]
        customer_id = state["customer_id"]

        if gate.decision == "allow_execute" and gate.action == "refund_payment":
            payments = get_payments_op(db, customer_id)
            target = next((p for p in payments if p.id == gate.target_id), None)
            ok = target is not None and target.already_refunded
            return {
                "steps": state.get("steps", 0) + 1,
                "verified": ok,
                "verification_note": "Confirmed refund persisted." if ok else "Refund missing.",
            }

        if gate.decision == "allow_execute" and gate.action == "cancel_subscription":
            subs = get_subscription_op(db, customer_id)
            target = next((s for s in subs if s.id == gate.target_id), None)
            ok = target is not None and target.cancel_at_period_end
            return {
                "steps": state.get("steps", 0) + 1,
                "verified": ok,
                "verification_note": (
                    "Confirmed cancel_at_period_end=True." if ok else "Cancellation missing."
                ),
            }

        return {
            "steps": state.get("steps", 0) + 1,
            "verified": True,
            "verification_note": "No mutation verification needed.",
        }

    def escalate_failure_node(state: SupportState) -> dict:
        """Handle failed or unverified allow_execute writes. Calls only escalate_op."""
        ticket_id = state["ticket_id"]
        customer_id = state["customer_id"]
        exec_res = state.get("execution_result") or {}
        internal_reason = (
            state.get("verification_note")
            or exec_res.get("error")
            or f"Action failed with status {exec_res.get('status')!r}."
        )
        escalate_op(
            db,
            ticket_id=ticket_id,
            customer_id=customer_id,
            reason=str(internal_reason),
            idempotency_key=f"escalate:{customer_id}:{ticket_id}",
        )
        return {"steps": state.get("steps", 0) + 1}

    def human_approval_node(state: SupportState) -> dict:
        """Pause with LangGraph interrupt(); on resume, recheck rules against fresh DB state."""
        approval_id = state.get("approval_id")
        gate = state["gate_decision"]

        # Zero side effects before interrupt() — this node restarts from top on resume.
        resume_payload = interrupt(
            {
                "approval_id": str(approval_id) if approval_id else None,
                "ticket_id": str(state["ticket_id"]),
                "proposed_action": {
                    "action": "refund_payment",
                    "payment_id": str(gate.target_id) if gate.target_id else None,
                    "amount_paise": gate.amount_paise,
                },
                "policy_reason": gate.reason,
                "policy_citation": gate.policy_citation,
            }
        )

        if isinstance(resume_payload, dict):
            reviewer_decision = str(resume_payload.get("decision", ""))
            reviewer_name = str(resume_payload.get("reviewer", "reviewer"))
        else:
            reviewer_decision = str(resume_payload)
            reviewer_name = "reviewer"

        ticket = db.get(Ticket, state["ticket_id"])
        approval = db.get(Approval, approval_id) if approval_id else None
        fresh_payments = [
            p.model_dump(mode="json") for p in get_payments_op(db, state["customer_id"])
        ]

        recheck = evaluate_approval_recheck(
            reviewer_decision=reviewer_decision,
            approval_status=approval.status if approval is not None else "missing",
            category=state.get("category", "escalation"),
            customer_id=state["customer_id"],
            ticket_created_at=(ticket.created_at if ticket is not None else datetime.now(UTC)),
            proposed_action=(approval.proposed_action if approval is not None else {}),
            payments=fresh_payments,
        )

        updated_gate = gate
        if recheck.decision == "allow_execute" and recheck.payment_id is not None:
            updated_gate = FullGateDecision(
                decision="allow_execute",
                action="refund_payment",
                reason=recheck.reason,
                policy_file=recheck.policy_file,
                policy_section=recheck.policy_section,
                idempotency_key=recheck.idempotency_key,
                target_id=recheck.payment_id,
                amount_paise=recheck.amount_paise,
            )

        return {
            "steps": state.get("steps", 0) + 1,
            "approval_recheck": recheck,
            "reviewer_decision": reviewer_decision,
            "reviewer_name": reviewer_name,
            "gate_decision": updated_gate,
            "idempotent_replay": recheck.decision == "already_decided",
        }

    def execute_approved_node(state: SupportState) -> dict:
        """Execute a human-approved refund using the deterministic idempotency key."""
        recheck = state["approval_recheck"]
        if (
            recheck is None
            or recheck.decision != "allow_execute"
            or recheck.payment_id is None
            or recheck.amount_paise is None
            or recheck.idempotency_key is None
        ):
            return {"steps": state.get("steps", 0) + 1, "execution_result": None}

        try:
            res, retries_used = call_with_retry(
                lambda: refund_payment_op(
                    db,
                    ticket_id=state["ticket_id"],
                    customer_id=state["customer_id"],
                    payment_id=recheck.payment_id,  # type: ignore[arg-type]
                    amount_paise=recheck.amount_paise or 0,
                    reason=recheck.reason,
                    idempotency_key=recheck.idempotency_key or "",
                ),
                max_retries=max_retries,
                timeout_seconds=call_timeout_seconds,
                retry_delay_seconds=retry_delay_seconds,
            )
        except Exception as exc:
            return {
                "steps": state.get("steps", 0) + 1,
                "retries": state.get("retries", 0) + max_retries,
                "execution_result": {"ok": False, "status": "error", "error": str(exc)},
                "refund_id": None,
                "idempotent_replay": False,
            }
        return {
            "steps": state.get("steps", 0) + 1,
            "retries": state.get("retries", 0) + retries_used,
            "execution_result": res.model_dump(mode="json"),
            "refund_id": res.refund_id,
            "idempotent_replay": res.idempotent_replay,
        }

    def reply_node(state: SupportState) -> dict:
        gate = state["gate_decision"]
        recheck = state.get("approval_recheck")
        citation = gate.policy_citation
        citations = [citation]
        execution_ok = bool((state.get("execution_result") or {}).get("ok"))
        verified = bool(state.get("verified", False))
        failure_reply = f"We could not confirm the action and a specialist will check. [{citation}]"

        if recheck is not None:
            citation = recheck.policy_citation
            citations = [citation]
            approval_id = state.get("approval_id")
            approval_row = db.get(Approval, approval_id) if approval_id else None
            if recheck.decision == "allow_execute":
                if execution_ok and verified:
                    status = "resolved"
                    action = "refund_payment"
                    amount_inr = (recheck.amount_paise or 0) / 100
                    reply = (
                        f"Approved and refunded ₹{amount_inr:,.2f} "
                        f"(refund ID: {state.get('refund_id')}). [{citation}]"
                    )
                    if approval_row is not None and approval_row.status == "pending":
                        approval_row.status = "approved"
                        approval_row.reviewer = state.get("reviewer_name") or "reviewer"
                        approval_row.reviewed_at = datetime.now(UTC)
                else:
                    status = "escalated"
                    action = "escalate"
                    reply = failure_reply
            elif recheck.decision == "rejected":
                status = "denied"
                action = "deny"
                reply = (
                    f"Your refund request was rejected after review: {recheck.reason} [{citation}]"
                )
                if approval_row is not None and approval_row.status == "pending":
                    approval_row.status = "rejected"
                    approval_row.reviewer = state.get("reviewer_name") or "reviewer"
                    approval_row.reviewed_at = datetime.now(UTC)
            elif recheck.decision == "deny":
                status = "denied"
                action = "deny"
                reply = f"We could not approve the refund on recheck: {recheck.reason} [{citation}]"
                if approval_row is not None and approval_row.status == "pending":
                    approval_row.status = "rejected"
                    approval_row.reviewer = state.get("reviewer_name") or "reviewer"
                    approval_row.reviewed_at = datetime.now(UTC)
            else:
                # already_decided — do not overwrite existing decision.
                ticket = db.get(Ticket, state["ticket_id"])
                return {
                    "steps": state.get("steps", 0) + 1,
                    "ticket_status": ticket.status if ticket is not None else "resolved",
                    "final_action": "already_decided",
                    "reply": ticket.resolution if ticket is not None and ticket.resolution else "",
                    "citations": citations,
                }

            ticket = db.get(Ticket, state["ticket_id"])
            if ticket is not None:
                ticket.category = state.get("category", "escalation")
                ticket.status = status
                ticket.resolution = reply
            db.commit()
            return {
                "steps": state.get("steps", 0) + 1,
                "ticket_status": status,
                "final_action": action,
                "reply": reply,
                "citations": citations,
            }

        if gate.decision == "allow_execute" and gate.action == "refund_payment":
            if execution_ok and verified:
                status = "resolved"
                action = "refund_payment"
                amount_inr = (gate.amount_paise or 0) / 100
                reply = (
                    f"We verified the duplicate charge and refunded ₹{amount_inr:,.2f} "
                    f"(refund ID: {state.get('refund_id')}). [{citation}]"
                )
            else:
                status = "escalated"
                action = "escalate"
                reply = failure_reply
        elif gate.decision == "allow_execute" and gate.action == "cancel_subscription":
            if execution_ok and verified:
                status = "resolved"
                action = "cancel_subscription"
                reply = (
                    "Your subscription has been scheduled to cancel at the end of the current "
                    f"billing period. You will keep access until then. [{citation}]"
                )
            else:
                status = "escalated"
                action = "escalate"
                reply = failure_reply
        elif gate.decision == "request_approval":
            status = "pending_approval"
            action = "request_approval"
            reply = (
                f"Your refund request has been queued for human approval: {gate.reason} "
                f"[{citation}]"
            )
        elif gate.decision == "deny":
            status = "denied"
            action = "deny"
            reply = f"We could not issue a refund: {gate.reason} [{citation}]"
        elif gate.decision == "allow_reply":
            status = "resolved"
            action = "answer"
            if state.get("category") == "billing_question":
                if gate.policy_section == "Failed Payments":
                    reply = (
                        "Failed payments did not capture funds from your account. Please update "
                        f"your payment method or retry checkout. [{citation}]"
                    )
                else:
                    reply = (
                        "Plan pricing: Starter ₹999/mo (₹9,990/yr), Pro ₹2,999/mo (₹29,990/yr), "
                        "Team ₹5,999/mo (₹59,990/yr) — annual billing saves 2 months. "
                        f"[{citation}]"
                    )
            else:
                reply = f"{gate.reason} [{citation}]"
        else:
            status = "escalated"
            action = "escalate"
            reply = f"We've escalated your ticket to a human specialist: {gate.reason} [{citation}]"

        ticket = db.get(Ticket, state["ticket_id"])
        if ticket is not None:
            ticket.category = state.get("category", "escalation")
            ticket.status = status
            ticket.resolution = reply
            db.commit()

        return {
            "steps": state.get("steps", 0) + 1,
            "ticket_status": status,
            "final_action": action,
            "reply": reply,
            "citations": citations,
        }

    def _route_after_policy(state: SupportState) -> str:
        if state["gate_decision"].decision in {"allow_execute", "request_approval", "escalate"}:
            return "execute"
        return "reply"

    def _route_after_execute(state: SupportState) -> str:
        if checkpointer is not None and state["gate_decision"].decision == "request_approval":
            return "human_approval"
        return "verify"

    def _route_after_approval(state: SupportState) -> str:
        recheck = state.get("approval_recheck")
        if recheck is not None and recheck.decision == "allow_execute":
            return "execute_approved"
        return "reply"

    def _route_after_verify(state: SupportState) -> str:
        gate = state["gate_decision"]
        execution_ok = bool((state.get("execution_result") or {}).get("ok"))
        verified = bool(state.get("verified", False))
        if gate.decision == "allow_execute" and (not execution_ok or not verified):
            return "escalate_failure"
        return "reply"

    graph = StateGraph(SupportState)
    graph.add_node("intake", intake_node)
    graph.add_node("gather_context", gather_context_node)
    graph.add_node("propose", propose_node)
    graph.add_node("check_policy", check_policy_node)
    graph.add_node("execute", execute_node)
    graph.add_node("human_approval", human_approval_node)
    graph.add_node("execute_approved", execute_approved_node)
    graph.add_node("verify", verify_node)
    graph.add_node("escalate_failure", escalate_failure_node)
    graph.add_node("reply", reply_node)

    graph.add_edge(START, "intake")
    graph.add_edge("intake", "gather_context")
    graph.add_edge("gather_context", "propose")
    graph.add_edge("propose", "check_policy")
    graph.add_conditional_edges(
        "check_policy",
        _route_after_policy,
        {"execute": "execute", "reply": "reply"},
    )
    graph.add_conditional_edges(
        "execute",
        _route_after_execute,
        {"human_approval": "human_approval", "verify": "verify"},
    )
    graph.add_conditional_edges(
        "human_approval",
        _route_after_approval,
        {"execute_approved": "execute_approved", "reply": "reply"},
    )
    graph.add_edge("execute_approved", "verify")
    graph.add_conditional_edges(
        "verify",
        _route_after_verify,
        {"escalate_failure": "escalate_failure", "reply": "reply"},
    )
    graph.add_edge("escalate_failure", "reply")
    graph.add_edge("reply", END)

    return graph.compile(checkpointer=checkpointer)
