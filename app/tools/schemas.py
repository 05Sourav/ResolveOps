from uuid import UUID

from pydantic import BaseModel, Field


class CustomerOut(BaseModel):
    id: UUID
    email: str
    name: str
    created_at: str


class SubscriptionOut(BaseModel):
    id: UUID
    customer_id: UUID
    plan: str
    billing_cycle: str
    amount_paise: int
    status: str
    current_period_start: str
    current_period_end: str
    cancel_at_period_end: bool


class PaymentOut(BaseModel):
    id: UUID
    subscription_id: UUID
    amount_paise: int
    currency: str
    status: str
    provider_ref: str
    duplicate_of_payment_id: UUID | None = None
    paid_at: str
    already_refunded: bool
    existing_refund_id: UUID | None = None


class RefundActionOut(BaseModel):
    ok: bool
    status: str
    refund_id: UUID | None = None
    amount_paise: int | None = None
    idempotent_replay: bool = False
    error: str | None = None


class CancelActionOut(BaseModel):
    ok: bool
    status: str
    subscription_id: UUID | None = None
    cancel_at_period_end: bool | None = None
    current_period_end: str | None = None
    idempotent_replay: bool = False
    error: str | None = None


class EscalateActionOut(BaseModel):
    ok: bool
    status: str
    ticket_id: UUID | None = None
    reason: str = Field(default="")
    idempotent_replay: bool = False
    error: str | None = None
