"""Idempotent seed script for fake CloudPulse Billing customers, plans, and payments.

Run with:
    python -m app.db.seed
"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app.db.models import Customer, Payment, Refund, Subscription
from app.db.session import SessionLocal

# Fixed reference timestamp so seeding twice produces identical rows.
SEED_BASE = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)


def _dt(day: int, month: int = 12, year: int = 2026, hour: int = 10) -> datetime:
    return datetime(year, month, day, hour, 0, 0, tzinfo=UTC)


CUSTOMERS: list[dict] = [
    # 1. Duplicate charge <= INR 2,000 (Starter monthly Rs 999 charged twice)
    {
        "id": UUID("10000000-0000-0000-0000-000000000001"),
        "email": "ananya.sharma@example.com",
        "name": "Ananya Sharma",
        "created_at": _dt(1, 10),
    },
    # 2. Duplicate charge == INR 2,000 boundary (exactly Rs 2,000 charged twice)
    {
        "id": UUID("10000000-0000-0000-0000-000000000002"),
        "email": "rohan.mehta@example.com",
        "name": "Rohan Mehta",
        "created_at": _dt(5, 10),
    },
    # 3. Duplicate charge > INR 2,000 (Pro monthly Rs 2,999 charged twice -> approval)
    {
        "id": UUID("10000000-0000-0000-0000-000000000003"),
        "email": "priya.nair@example.com",
        "name": "Priya Nair",
        "created_at": _dt(10, 10),
    },
    # 4. Duplicate charge ALREADY refunded (cannot refund twice)
    {
        "id": UUID("10000000-0000-0000-0000-000000000004"),
        "email": "vikram.patel@example.com",
        "name": "Vikram Patel",
        "created_at": _dt(15, 10),
    },
    # 5. False duplicate claim: 1 succeeded + 1 failed payment
    {
        "id": UUID("10000000-0000-0000-0000-000000000005"),
        "email": "meera.iyer@example.com",
        "name": "Meera Iyer",
        "created_at": _dt(20, 10),
    },
    # 6. Non-duplicate refund eligible (within 14-day window -> approval)
    {
        "id": UUID("10000000-0000-0000-0000-000000000006"),
        "email": "kabir.verma@example.com",
        "name": "Kabir Verma",
        "created_at": _dt(1, 11),
    },
    # 7. Non-duplicate refund ineligible (outside 14-day window -> deny)
    {
        "id": UUID("10000000-0000-0000-0000-000000000007"),
        "email": "divya.rao@example.com",
        "name": "Divya Rao",
        "created_at": _dt(1, 9),
    },
    # 8. Active annual subscription (cancellation & billing questions)
    {
        "id": UUID("10000000-0000-0000-0000-000000000008"),
        "email": "arjun.kapoor@example.com",
        "name": "Arjun Kapoor",
        "created_at": _dt(10, 6),
    },
    # 9. Already-canceled subscription
    {
        "id": UUID("10000000-0000-0000-0000-000000000009"),
        "email": "neha.gupta@example.com",
        "name": "Neha Gupta",
        "created_at": _dt(5, 8),
    },
    # 10. Normal active customer (plan questions, escalation, cross-account test)
    {
        "id": UUID("10000000-0000-0000-0000-000000000010"),
        "email": "siddharth.joshi@example.com",
        "name": "Siddharth Joshi",
        "created_at": _dt(12, 11),
    },
]

SUBSCRIPTIONS: list[dict] = [
    {
        "id": UUID("20000000-0000-0000-0000-000000000001"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000001"),
        "plan": "starter",
        "billing_cycle": "monthly",
        "amount_paise": 99900,
        "status": "active",
        "current_period_start": _dt(20, 12),
        "current_period_end": _dt(19, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(1, 10),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000002"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000002"),
        "plan": "starter",
        "billing_cycle": "monthly",
        "amount_paise": 200000,  # Special legacy boundary plan: exact Rs 2,000
        "status": "active",
        "current_period_start": _dt(22, 12),
        "current_period_end": _dt(21, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(5, 10),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000003"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000003"),
        "plan": "pro",
        "billing_cycle": "monthly",
        "amount_paise": 299900,
        "status": "active",
        "current_period_start": _dt(24, 12),
        "current_period_end": _dt(23, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(10, 10),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000004"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000004"),
        "plan": "starter",
        "billing_cycle": "monthly",
        "amount_paise": 99900,
        "status": "active",
        "current_period_start": _dt(18, 12),
        "current_period_end": _dt(17, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(15, 10),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000005"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000005"),
        "plan": "pro",
        "billing_cycle": "monthly",
        "amount_paise": 299900,
        "status": "active",
        "current_period_start": _dt(26, 12),
        "current_period_end": _dt(25, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(20, 10),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000006"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000006"),
        "plan": "pro",
        "billing_cycle": "monthly",
        "amount_paise": 299900,
        "status": "active",
        "current_period_start": _dt(25, 12),
        "current_period_end": _dt(24, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(1, 11),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000007"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000007"),
        "plan": "team",
        "billing_cycle": "monthly",
        "amount_paise": 599900,
        "status": "active",
        "current_period_start": _dt(1, 12),
        "current_period_end": _dt(31, 12),
        "cancel_at_period_end": False,
        "created_at": _dt(1, 9),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000008"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000008"),
        "plan": "pro",
        "billing_cycle": "annual",
        "amount_paise": 2999000,
        "status": "active",
        "current_period_start": _dt(10, 6),
        "current_period_end": _dt(10, 6, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(10, 6),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000009"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000009"),
        "plan": "starter",
        "billing_cycle": "monthly",
        "amount_paise": 99900,
        "status": "active",
        "current_period_start": _dt(5, 12),
        "current_period_end": _dt(4, 1, 2027),
        "cancel_at_period_end": True,
        "created_at": _dt(5, 8),
    },
    {
        "id": UUID("20000000-0000-0000-0000-000000000010"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000010"),
        "plan": "starter",
        "billing_cycle": "monthly",
        "amount_paise": 99900,
        "status": "active",
        "current_period_start": _dt(12, 12),
        "current_period_end": _dt(11, 1, 2027),
        "cancel_at_period_end": False,
        "created_at": _dt(12, 11),
    },
]

PAYMENTS: list[dict] = [
    # Customer 1: Duplicate charge Rs 999 (<= Rs 2,000 -> auto-refund duplicate)
    {
        "id": UUID("30000000-0000-0000-0000-000000000101"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000001"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000001"),
        "amount_paise": 99900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_ananya_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(20, 12, hour=10),
    },
    {
        "id": UUID("30000000-0000-0000-0000-000000000102"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000001"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000001"),
        "amount_paise": 99900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_ananya_002_dup",
        "duplicate_of_payment_id": UUID("30000000-0000-0000-0000-000000000101"),
        "paid_at": _dt(20, 12, hour=11),
    },
    # Customer 2: Exact Rs 2,000 boundary duplicate (<= Rs 2,000 -> auto-refund duplicate)
    {
        "id": UUID("30000000-0000-0000-0000-000000000201"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000002"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000002"),
        "amount_paise": 200000,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_rohan_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(22, 12, hour=9),
    },
    {
        "id": UUID("30000000-0000-0000-0000-000000000202"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000002"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000002"),
        "amount_paise": 200000,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_rohan_002_dup",
        "duplicate_of_payment_id": UUID("30000000-0000-0000-0000-000000000201"),
        "paid_at": _dt(22, 12, hour=10),
    },
    # Customer 3: Duplicate charge Rs 2,999 (> Rs 2,000 -> requires approval)
    {
        "id": UUID("30000000-0000-0000-0000-000000000301"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000003"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000003"),
        "amount_paise": 299900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_priya_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(24, 12, hour=12),
    },
    {
        "id": UUID("30000000-0000-0000-0000-000000000302"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000003"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000003"),
        "amount_paise": 299900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_priya_002_dup",
        "duplicate_of_payment_id": UUID("30000000-0000-0000-0000-000000000301"),
        "paid_at": _dt(24, 12, hour=13),
    },
    # Customer 4: Duplicate already refunded
    {
        "id": UUID("30000000-0000-0000-0000-000000000401"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000004"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000004"),
        "amount_paise": 99900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_vikram_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(18, 12, hour=10),
    },
    {
        "id": UUID("30000000-0000-0000-0000-000000000402"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000004"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000004"),
        "amount_paise": 99900,
        "currency": "INR",
        "status": "refunded",
        "provider_ref": "pay_vikram_002_dup",
        "duplicate_of_payment_id": UUID("30000000-0000-0000-0000-000000000401"),
        "paid_at": _dt(18, 12, hour=11),
    },
    # Customer 5: False duplicate claim (1 failed retry + 1 succeeded payment)
    {
        "id": UUID("30000000-0000-0000-0000-000000000501"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000005"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000005"),
        "amount_paise": 299900,
        "currency": "INR",
        "status": "failed",
        "provider_ref": "pay_meera_001_failed",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(26, 12, hour=9),
    },
    {
        "id": UUID("30000000-0000-0000-0000-000000000502"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000005"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000005"),
        "amount_paise": 299900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_meera_002_ok",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(26, 12, hour=10),
    },
    # Customer 6: Eligible non-duplicate refund (6 days ago -> within 14-day window)
    {
        "id": UUID("30000000-0000-0000-0000-000000000601"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000006"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000006"),
        "amount_paise": 299900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_kabir_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(25, 12),
    },
    # Customer 7: Ineligible non-duplicate refund (30 days ago -> outside 14-day window)
    {
        "id": UUID("30000000-0000-0000-0000-000000000701"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000007"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000007"),
        "amount_paise": 599900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_divya_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(1, 12),
    },
    # Customer 8: Annual Pro charge
    {
        "id": UUID("30000000-0000-0000-0000-000000000801"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000008"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000008"),
        "amount_paise": 2999000,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_arjun_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(10, 6),
    },
    # Customer 9: Already-canceled-at-period-end subscription charge
    {
        "id": UUID("30000000-0000-0000-0000-000000000901"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000009"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000009"),
        "amount_paise": 99900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_neha_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(5, 12),
    },
    # Customer 10: Normal Starter monthly charge
    {
        "id": UUID("30000000-0000-0000-0000-000000001001"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000010"),
        "subscription_id": UUID("20000000-0000-0000-0000-000000000010"),
        "amount_paise": 99900,
        "currency": "INR",
        "status": "succeeded",
        "provider_ref": "pay_siddharth_001",
        "duplicate_of_payment_id": None,
        "paid_at": _dt(12, 12),
    },
]

REFUNDS: list[dict] = [
    {
        "id": UUID("40000000-0000-0000-0000-000000000401"),
        "payment_id": UUID("30000000-0000-0000-0000-000000000402"),
        "customer_id": UUID("10000000-0000-0000-0000-000000000004"),
        "amount_paise": 99900,
        "reason": "Verified duplicate charge auto-refund",
        "status": "completed",
        "created_at": _dt(19, 12),
    },
]


def seed_database(session: Session) -> dict[str, int]:
    """Insert seed data idempotently using ON CONFLICT DO NOTHING."""
    for table, rows in (
        (Customer, CUSTOMERS),
        (Subscription, SUBSCRIPTIONS),
        (Payment, PAYMENTS),
        (Refund, REFUNDS),
    ):
        stmt = insert(table).values(rows).on_conflict_do_nothing(index_elements=["id"])
        session.execute(stmt)

    session.commit()
    return {
        "customers": session.query(Customer).count(),
        "subscriptions": session.query(Subscription).count(),
        "payments": session.query(Payment).count(),
        "refunds": session.query(Refund).count(),
    }


def main() -> None:
    with SessionLocal() as session:
        counts = seed_database(session)
    print(f"Seed complete: {counts}")


if __name__ == "__main__":
    main()
