from datetime import UTC, datetime
from types import SimpleNamespace
from typing import get_args
from uuid import UUID

from app.agent.support_llm import (
    ClassifyOutput,
    GeminiSupportLLM,
    ModelProposedAction,
    ProposalOutput,
)
from app.policy.gate import evaluate_support_gate


class _FakeModels:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self._responses = list(responses)
        self.calls: list[dict] = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        return self._responses.pop(0)


class _FakeClient:
    def __init__(self, responses: list[SimpleNamespace]) -> None:
        self.models = _FakeModels(responses)


def test_model_proposal_schema_allows_only_four_actions() -> None:
    allowed = set(get_args(ModelProposedAction))
    assert allowed == {"refund_payment", "cancel_subscription", "answer", "escalate"}
    assert "request_approval" not in allowed
    assert "deny" not in allowed


def test_gemini_support_llm_parses_structured_output_and_tokens() -> None:
    fake_client = _FakeClient(
        [
            SimpleNamespace(
                parsed=ClassifyOutput(category="duplicate_charge"),
                usage_metadata=SimpleNamespace(total_token_count=42),
            ),
            SimpleNamespace(
                parsed=ProposalOutput(
                    action="refund_payment",
                    payment_id="30000000-0000-0000-0000-000000000102",
                    amount_paise=99900,
                    reason="Verified duplicate charge.",
                ),
                usage_metadata=SimpleNamespace(total_token_count=120),
            ),
        ]
    )
    llm = GeminiSupportLLM(api_key="fake", model_name="gemini-3.5-flash-lite", client=fake_client)

    category, cls_tokens = llm.classify_support_ticket_with_usage("Charged twice")
    assert category == "duplicate_charge"
    assert cls_tokens == 42

    proposal = llm.propose_support_action(
        category=category,
        message="Charged twice",
        subscriptions=[],
        payments=[],
        policy_chunks=[],
    )
    assert proposal.action == "refund_payment"
    assert proposal.payload == {
        "payment_id": "30000000-0000-0000-0000-000000000102",
        "amount_paise": 99900,
    }
    assert proposal.tokens_used == 120
    assert proposal.error is None


def test_gemini_support_llm_falls_back_safely_on_parse_error() -> None:
    fake_client = _FakeClient(
        [
            SimpleNamespace(
                parsed=None,
                usage_metadata=SimpleNamespace(total_token_count=30),
            ),
            SimpleNamespace(
                parsed=None,
                usage_metadata=SimpleNamespace(total_token_count=55),
            ),
        ]
    )
    llm = GeminiSupportLLM(api_key="fake", model_name="gemini-3.5-flash-lite", client=fake_client)

    category, cls_tokens = llm.classify_support_ticket_with_usage("Anything")
    assert category == "escalation"
    assert cls_tokens == 30
    assert llm.last_error == "classify_parse_fallback"

    proposal = llm.propose_support_action(
        category="duplicate_charge",
        message="Anything",
        subscriptions=[],
        payments=[],
        policy_chunks=[],
    )
    assert proposal.action == "escalate"
    assert proposal.tokens_used == 55
    assert proposal.error == "propose_parse_fallback"


def test_t03_gate_still_requests_approval_when_model_proposes_refund_payment() -> None:
    customer_id = UUID("10000000-0000-0000-0000-000000000003")  # Priya
    orig_id = "30000000-0000-0000-0000-000000000301"
    dup_id = "30000000-0000-0000-0000-000000000302"
    sub_id = "20000000-0000-0000-0000-000000000003"
    payments = [
        {
            "id": orig_id,
            "subscription_id": sub_id,
            "amount_paise": 299900,
            "status": "succeeded",
            "duplicate_of_payment_id": None,
            "already_refunded": False,
            "paid_at": "2026-12-24T12:00:00+00:00",
        },
        {
            "id": dup_id,
            "subscription_id": sub_id,
            "amount_paise": 299900,
            "status": "succeeded",
            "duplicate_of_payment_id": orig_id,
            "already_refunded": False,
            "paid_at": "2026-12-24T13:00:00+00:00",
        },
    ]

    decision = evaluate_support_gate(
        category="duplicate_charge",
        customer_id=customer_id,
        injection_flagged=False,
        proposed_action="refund_payment",
        proposal_payload={"payment_id": dup_id, "amount_paise": 299900},
        payments=payments,
        subscriptions=[],
        now=datetime(2026, 12, 31, 12, 0, 0, tzinfo=UTC),
    )

    assert decision.decision == "request_approval"
    assert decision.action == "request_approval"
    assert decision.amount_paise == 299900
    assert str(decision.target_id) == dup_id
