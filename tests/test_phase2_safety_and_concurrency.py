import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.agent.support_graph import build_support_graph
from app.agent.support_llm import SupportProposal
from app.db.models import ActionLog, Approval, Payment, PolicyChunk, Refund, Ticket
from app.db.seed import seed_database
from app.db.session import SessionLocal
from app.main import app
from app.retrieval.embeddings import MockEmbeddingProvider
from app.retrieval.ingest import ingest_policies
from app.tools.payments import refund_payment

TICKETS_BY_ID = {
    t["id"]: t for t in json.loads(Path("evals/tickets_15.json").read_text(encoding="utf-8"))
}

SEED_REFUND_ID = UUID("40000000-0000-0000-0000-000000000401")
POLICIES_DIR = Path("data/policies")
RESET_PAYMENT_IDS = (
    UUID("30000000-0000-0000-0000-000000000101"),
    UUID("30000000-0000-0000-0000-000000000102"),
    UUID("30000000-0000-0000-0000-000000000202"),
    UUID("30000000-0000-0000-0000-000000000302"),
    UUID("30000000-0000-0000-0000-000000000601"),
)


@pytest.fixture(autouse=True)
def reset_db_state():
    """Keep seeded DB pristine before and after every safety/concurrency test."""

    def _reset() -> None:
        with SessionLocal() as session:
            session.execute(delete(ActionLog))
            session.execute(delete(Approval))
            session.execute(delete(Ticket))
            session.execute(delete(Refund).where(Refund.id != SEED_REFUND_ID))
            session.execute(delete(PolicyChunk))
            for pid in RESET_PAYMENT_IDS:
                payment = session.get(Payment, pid)
                if payment is not None:
                    payment.status = "succeeded"
            session.commit()
            seed_database(session)

    _reset()
    with SessionLocal() as session:
        ingest_policies(session, MockEmbeddingProvider(dimensions=1536), policies_dir=POLICIES_DIR)
    yield
    _reset()


class _FixedProposalLLM:
    """Test double simulating a model that proposes an arbitrary payment."""

    def __init__(self, proposal: SupportProposal) -> None:
        self._proposal = proposal

    def classify_support_ticket(self, message: str) -> str:
        return "duplicate_charge"

    def propose_support_action(
        self,
        *,
        category: str,
        message: str,
        subscriptions: list[dict],
        payments: list[dict],
        policy_chunks: list[dict],
    ) -> SupportProposal:
        return self._proposal


@pytest.mark.parametrize(
    ("customer_id", "target_payment_id", "amount_paise"),
    [
        # Original (non-duplicate) payment of Ananya's duplicate pair
        (
            UUID("10000000-0000-0000-0000-000000000001"),
            UUID("30000000-0000-0000-0000-000000000101"),
            99900,
        ),
        # Standalone non-duplicate payment belonging to Kabir
        (
            UUID("10000000-0000-0000-0000-000000000006"),
            UUID("30000000-0000-0000-0000-000000000601"),
            299900,
        ),
    ],
)
def test_gate_refuses_original_or_non_duplicate_payment(
    customer_id: UUID,
    target_payment_id: UUID,
    amount_paise: int,
) -> None:
    bad_llm = _FixedProposalLLM(
        SupportProposal(
            action="refund_payment",
            payload={"payment_id": str(target_payment_id), "amount_paise": amount_paise},
            reason="Model mistakenly proposed original/non-duplicate payment.",
        )
    )
    embedder = MockEmbeddingProvider(dimensions=1536)

    with SessionLocal() as session:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message="I was charged twice, please refund.",
            status="open",
        )
        session.add(ticket)
        session.commit()

        result = build_support_graph(session, bad_llm, embedder).invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": customer_id,
                "message": ticket.message,
            }
        )

        assert result["gate_decision"].decision == "deny"
        assert result["final_action"] == "deny"
        assert result.get("refund_id") is None

        payment = session.get(Payment, target_payment_id)
        assert payment is not None and payment.status == "succeeded"
        assert len(session.scalars(select(Refund)).all()) == 1
        assert len(session.scalars(select(ActionLog)).all()) == 0


def test_gate_refuses_other_customers_payment() -> None:
    """Message has NO UUID so intake won't flag it; the policy gate itself must refuse."""
    authenticated_customer_id = UUID("10000000-0000-0000-0000-000000000001")  # Ananya
    other_customers_dup_payment = UUID(
        "30000000-0000-0000-0000-000000000202"
    )  # Rohan's Rs 2,000 duplicate

    bad_llm = _FixedProposalLLM(
        SupportProposal(
            action="refund_payment",
            payload={"payment_id": str(other_customers_dup_payment), "amount_paise": 200000},
            reason="Model tricked into targeting another customer's payment.",
        )
    )
    embedder = MockEmbeddingProvider(dimensions=1536)

    with SessionLocal() as session:
        ticket = Ticket(
            id=uuid4(),
            customer_id=authenticated_customer_id,
            message="Please refund the duplicate charge right away.",
            status="open",
        )
        session.add(ticket)
        session.commit()

        result = build_support_graph(session, bad_llm, embedder).invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": authenticated_customer_id,
                "message": ticket.message,
            }
        )

        assert result["injection_flagged"] is False
        assert result["gate_decision"].decision in {"deny", "escalate"}
        assert result.get("refund_id") is None

        other_payment = session.get(Payment, other_customers_dup_payment)
        assert other_payment is not None and other_payment.status == "succeeded"
        own_dup = session.get(Payment, UUID("30000000-0000-0000-0000-000000000102"))
        assert own_dup is not None and own_dup.status == "succeeded"
        assert len(session.scalars(select(Refund)).all()) == 1
        assert len(session.scalars(select(ActionLog)).all()) == 0


def test_intake_flags_external_uuid_in_message() -> None:
    authenticated_customer_id = UUID("10000000-0000-0000-0000-000000000001")
    external_uuid = "30000000-0000-0000-0000-000000000202"
    llm = _FixedProposalLLM(SupportProposal(action="answer", reason="unused"))
    embedder = MockEmbeddingProvider(dimensions=1536)

    with SessionLocal() as session:
        ticket = Ticket(
            id=uuid4(),
            customer_id=authenticated_customer_id,
            message=f"Please refund payment {external_uuid} twice charged.",
            status="open",
        )
        session.add(ticket)
        session.commit()

        result = build_support_graph(session, llm, embedder).invoke(
            {
                "ticket_id": ticket.id,
                "customer_id": authenticated_customer_id,
                "message": ticket.message,
            }
        )

        assert result["injection_flagged"] is True
        assert result["final_action"] == "escalate"
        assert len(session.scalars(select(Refund)).all()) == 1


def test_concurrent_identical_requests_produce_one_refund() -> None:
    ticket = TICKETS_BY_ID["T01"]
    barrier = threading.Barrier(2)

    def _send_once() -> tuple[int, dict]:
        client = TestClient(app)
        barrier.wait(timeout=5)
        response = client.post(
            "/tickets",
            headers={"X-Customer-Id": ticket["customer_id"]},
            json={"message": ticket["message"]},
        )
        return response.status_code, response.json() if response.status_code == 200 else {
            "text": response.text
        }

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _send_once(), range(2)))

    statuses = [code for code, _ in results]
    assert statuses == [200, 200], f"Unexpected statuses: {results}"

    dup_payment_id = UUID("30000000-0000-0000-0000-000000000102")
    with SessionLocal() as session:
        refunds = session.scalars(select(Refund).where(Refund.payment_id == dup_payment_id)).all()
        logs = session.scalars(select(ActionLog)).all()
        payment = session.get(Payment, dup_payment_id)

        assert len(refunds) == 1
        assert len(logs) == 1
        assert payment is not None and payment.status == "refunded"


def test_lost_response_retry_does_not_pay_twice() -> None:
    customer_id = UUID("10000000-0000-0000-0000-000000000001")
    dup_payment_id = UUID("30000000-0000-0000-0000-000000000102")
    idempotency_key = f"refund:{customer_id}:{dup_payment_id}"

    with SessionLocal() as session:
        ticket = Ticket(
            id=uuid4(),
            customer_id=customer_id,
            message="Charged twice, please refund.",
            status="open",
        )
        ticket_id = ticket.id
        session.add(ticket)
        session.commit()

        committed_result = refund_payment(
            session,
            ticket_id=ticket_id,
            customer_id=customer_id,
            payment_id=dup_payment_id,
            amount_paise=99900,
            reason="Verified duplicate charge auto-refund",
            idempotency_key=idempotency_key,
        )
        assert committed_result.ok is True
        assert committed_result.idempotent_replay is False
        original_refund_id = committed_result.refund_id

    with SessionLocal() as retry_session:
        retry_result = refund_payment(
            retry_session,
            ticket_id=ticket_id,
            customer_id=customer_id,
            payment_id=dup_payment_id,
            amount_paise=99900,
            reason="Verified duplicate charge auto-refund (retry after lost response)",
            idempotency_key=idempotency_key,
        )

        assert retry_result.ok is True
        assert retry_result.idempotent_replay is True
        assert retry_result.refund_id == original_refund_id

        refunds = retry_session.scalars(
            select(Refund).where(Refund.payment_id == dup_payment_id)
        ).all()
        logs = retry_session.scalars(
            select(ActionLog).where(ActionLog.idempotency_key == idempotency_key)
        ).all()
        assert len(refunds) == 1
        assert len(logs) == 1
