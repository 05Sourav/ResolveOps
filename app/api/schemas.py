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
    approval_id: UUID | None = None
    idempotent_replay: bool = False


class ApprovalDecisionRequest(BaseModel):
    decision: str = Field(..., pattern="^(approved|rejected)$")
    reviewer: str = Field(default="reviewer", min_length=1, max_length=255)


class ApprovalDecisionResponse(BaseModel):
    approval_id: UUID
    ticket_id: UUID
    decision: str
    approval_status: str
    ticket_status: str
    action: str
    reply: str
    refund_id: UUID | None = None
    idempotent_replay: bool = False
