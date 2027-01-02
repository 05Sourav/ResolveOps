import hmac
from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from langgraph.types import Command
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.checkpointer import postgres_checkpointer
from app.agent.support_graph import build_support_graph
from app.agent.support_llm import get_support_llm_provider
from app.api.schemas import (
    ApprovalDecisionRequest,
    ApprovalDecisionResponse,
    CreateTicketRequest,
    CreateTicketResponse,
)
from app.config import Settings, get_settings
from app.db.models import Approval, Customer, Refund, Ticket
from app.db.session import get_db
from app.retrieval.embeddings import get_embedding_provider

router = APIRouter()


@router.get("/health", tags=["system"])
def health(settings: Settings = Depends(get_settings)) -> dict[str, str]:  # noqa: B008
    """Lightweight liveness check."""
    return {
        "status": "ok",
        "service": settings.app_name,
        "env": settings.app_env,
    }


def _authenticated_customer_id(
    x_customer_id: UUID = Header(..., alias="X-Customer-Id"),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
) -> UUID:
    """Resolve customer ID strictly from the session header (never ticket text/model)."""
    customer = db.get(Customer, x_customer_id)
    if customer is None:
        raise HTTPException(status_code=401, detail="Unknown authenticated customer.")
    return customer.id


def _require_reviewer_token(
    x_reviewer_token: str | None = Header(default=None, alias="X-Reviewer-Token"),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> None:
    """Authenticate human approval reviewers via X-Reviewer-Token."""
    expected = settings.reviewer_api_token
    if not expected or not x_reviewer_token or not hmac.compare_digest(x_reviewer_token, expected):
        raise HTTPException(status_code=401, detail="Invalid or missing reviewer token.")


def _active_checkpoint_db_url(db: Session, settings: Settings) -> str:
    bind = db.get_bind()
    if bind is not None and hasattr(bind, "url"):
        return bind.url.render_as_string(hide_password=False)
    return settings.database_url


@router.post("/tickets", response_model=CreateTicketResponse, tags=["tickets"])
def create_ticket(
    body: CreateTicketRequest,
    customer_id: UUID = Depends(_authenticated_customer_id),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> CreateTicketResponse:
    """Persist a support ticket and run the full support agent graph (checkpointed)."""
    ticket = Ticket(
        id=uuid4(),
        customer_id=customer_id,
        message=body.message,
        status="open",
    )
    db.add(ticket)
    db.commit()

    llm = get_support_llm_provider(settings)
    embedder = get_embedding_provider(settings)
    db_url = _active_checkpoint_db_url(db, settings)
    config = {"configurable": {"thread_id": str(ticket.id)}}

    with postgres_checkpointer(db_url) as checkpointer:
        graph = build_support_graph(db, llm, embedder, checkpointer=checkpointer)
        result = graph.invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": customer_id,
                "message": body.message,
            },
            config=config,
        )

    if "__interrupt__" in result:
        ticket_row = db.get(Ticket, ticket.id)
        approval_id = result.get("approval_id")
        return CreateTicketResponse(
            ticket_id=ticket.id,
            customer_id=customer_id,
            category=result.get("category", "escalation"),
            status=ticket_row.status if ticket_row is not None else "pending_approval",
            action="request_approval",
            reply=(
                ticket_row.resolution
                if ticket_row is not None and ticket_row.resolution
                else "Waiting for human approval."
            ),
            refund_id=None,
            approval_id=approval_id,
            idempotent_replay=bool(result.get("idempotent_replay", False)),
        )

    return CreateTicketResponse(
        ticket_id=ticket.id,
        customer_id=customer_id,
        category=result["category"],
        status=result["ticket_status"],
        action=result["final_action"],
        reply=result["reply"],
        refund_id=result.get("refund_id"),
        approval_id=result.get("approval_id"),
        idempotent_replay=bool(result.get("idempotent_replay", False)),
    )


@router.post(
    "/approvals/{approval_id}/decide",
    response_model=ApprovalDecisionResponse,
    tags=["approvals"],
    dependencies=[Depends(_require_reviewer_token)],
)
def decide_approval(
    approval_id: UUID,
    body: ApprovalDecisionRequest,
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> ApprovalDecisionResponse:
    """Resume a paused approval ticket after authenticating the reviewer and rechecking rules."""
    approval = db.get(Approval, approval_id)
    if approval is None:
        raise HTTPException(status_code=404, detail="Approval not found.")

    ticket = db.get(Ticket, approval.ticket_id)
    if ticket is None:
        raise HTTPException(status_code=404, detail="Ticket not found.")

    # Already decided: return idempotent replay without resuming or moving money again.
    if approval.status != "pending":
        existing_refund_id = None
        raw_pid = approval.proposed_action.get("payment_id")
        if raw_pid:
            refund_row = db.scalar(select(Refund).where(Refund.payment_id == UUID(str(raw_pid))))
            if refund_row is not None:
                existing_refund_id = refund_row.id
        return ApprovalDecisionResponse(
            approval_id=approval.id,
            ticket_id=ticket.id,
            decision=body.decision,
            approval_status=approval.status,
            ticket_status=ticket.status,
            action="already_decided",
            reply=ticket.resolution or "",
            refund_id=existing_refund_id,
            idempotent_replay=True,
        )

    llm = get_support_llm_provider(settings)
    embedder = get_embedding_provider(settings)
    db_url = _active_checkpoint_db_url(db, settings)
    config = {"configurable": {"thread_id": str(ticket.id)}}

    with postgres_checkpointer(db_url) as checkpointer:
        graph = build_support_graph(db, llm, embedder, checkpointer=checkpointer)
        result = graph.invoke(
            Command(resume={"decision": body.decision, "reviewer": body.reviewer}),
            config=config,
        )

    db.refresh(approval)
    db.refresh(ticket)
    return ApprovalDecisionResponse(
        approval_id=approval.id,
        ticket_id=ticket.id,
        decision=body.decision,
        approval_status=approval.status,
        ticket_status=ticket.status,
        action=result.get("final_action", "already_decided"),
        reply=result.get("reply", ticket.resolution or ""),
        refund_id=result.get("refund_id"),
        idempotent_replay=bool(result.get("idempotent_replay", False)),
    )
