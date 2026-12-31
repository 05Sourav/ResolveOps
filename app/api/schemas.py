from uuid import UUID

from pydantic import BaseModel, Field


class CreateTicketRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=4000)


class CreateTicketResponse(BaseModel):
    ticket_id: UUID
    customer_id: UUID
    category: str
    status: str
    action: str
    reply: str
    refund_id: UUID | None = None
    idempotent_replay: bool = False
