"""ResolveOps MCP server exposing 6 typed support tools.

Security invariant:
- Models may ONLY be given READ_TOOL_NAMES (`get_customer`, `get_subscription`, `get_payments`).
- WRITE_TOOL_NAMES (`refund_payment`, `cancel_subscription`, `escalate`) may ONLY be called
  by the deterministic `execute` node after the policy gate approves them.
"""

from uuid import UUID

from mcp.server import MCPServer

from app.db.session import SessionLocal
from app.tools.operations import (
    cancel_subscription_op,
    escalate_op,
    get_customer_op,
    get_payments_op,
    get_subscription_op,
    refund_payment_op,
)
from app.tools.schemas import (
    CancelActionOut,
    CustomerOut,
    EscalateActionOut,
    PaymentOut,
    RefundActionOut,
    SubscriptionOut,
)

READ_TOOL_NAMES: frozenset[str] = frozenset({"get_customer", "get_subscription", "get_payments"})
WRITE_TOOL_NAMES: frozenset[str] = frozenset({"refund_payment", "cancel_subscription", "escalate"})
ALL_TOOL_NAMES: frozenset[str] = READ_TOOL_NAMES | WRITE_TOOL_NAMES

mcp = MCPServer("resolveops-tools")


@mcp.tool()
def get_customer(customer_id: str) -> CustomerOut | None:
    """Read-only: return the authenticated customer's profile."""
    with SessionLocal() as db:
        return get_customer_op(db, UUID(customer_id))


@mcp.tool()
def get_subscription(customer_id: str) -> list[SubscriptionOut]:
    """Read-only: list subscriptions for the authenticated customer."""
    with SessionLocal() as db:
        return get_subscription_op(db, UUID(customer_id))


@mcp.tool()
def get_payments(customer_id: str) -> list[PaymentOut]:
    """Read-only: list payments for the authenticated customer."""
    with SessionLocal() as db:
        return get_payments_op(db, UUID(customer_id))


@mcp.tool()
def refund_payment(
    ticket_id: str,
    customer_id: str,
    payment_id: str,
    amount_paise: int,
    reason: str,
    idempotency_key: str,
) -> RefundActionOut:
    """Write tool (execute node only): execute a single idempotent refund."""
    with SessionLocal() as db:
        return refund_payment_op(
            db,
            ticket_id=UUID(ticket_id),
            customer_id=UUID(customer_id),
            payment_id=UUID(payment_id),
            amount_paise=amount_paise,
            reason=reason,
            idempotency_key=idempotency_key,
        )


@mcp.tool()
def cancel_subscription(
    ticket_id: str,
    customer_id: str,
    subscription_id: str,
    reason: str,
    idempotency_key: str,
) -> CancelActionOut:
    """Write tool (execute node only): schedule end-of-period cancellation."""
    with SessionLocal() as db:
        return cancel_subscription_op(
            db,
            ticket_id=UUID(ticket_id),
            customer_id=UUID(customer_id),
            subscription_id=UUID(subscription_id),
            reason=reason,
            idempotency_key=idempotency_key,
        )


@mcp.tool()
def escalate(
    ticket_id: str,
    customer_id: str,
    reason: str,
    idempotency_key: str,
) -> EscalateActionOut:
    """Write tool (execute node only): escalate a ticket to a human."""
    with SessionLocal() as db:
        return escalate_op(
            db,
            ticket_id=UUID(ticket_id),
            customer_id=UUID(customer_id),
            reason=reason,
            idempotency_key=idempotency_key,
        )


if __name__ == "__main__":
    mcp.run()
