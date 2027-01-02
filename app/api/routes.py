from uuid import UUID, uuid4

from fastapi import APIRouter, Depends, Header, HTTPException
from sqlalchemy.orm import Session

from app.agent.support_graph import build_support_graph
from app.agent.support_llm import get_support_llm_provider
from app.api.schemas import CreateTicketRequest, CreateTicketResponse
from app.config import Settings, get_settings
from app.db.models import Customer, Ticket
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


@router.post("/tickets", response_model=CreateTicketResponse, tags=["tickets"])
def create_ticket(
    body: CreateTicketRequest,
    customer_id: UUID = Depends(_authenticated_customer_id),  # noqa: B008
    db: Session = Depends(get_db),  # noqa: B008
    settings: Settings = Depends(get_settings),  # noqa: B008
) -> CreateTicketResponse:
    """Persist a support ticket and run the full Phase 3 support agent graph."""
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
    graph = build_support_graph(db, llm, embedder)
    result = graph.invoke(
        {
            "ticket_id": ticket.id,
            "customer_id": customer_id,
            "message": body.message,
        }
    )

    return CreateTicketResponse(
        ticket_id=ticket.id,
        customer_id=customer_id,
        category=result["category"],
        status=result["ticket_status"],
        action=result["final_action"],
        reply=result["reply"],
        refund_id=result.get("refund_id"),
        idempotent_replay=bool(result.get("idempotent_replay", False)),
    )
