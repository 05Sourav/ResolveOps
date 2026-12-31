import json
from pathlib import Path

from app.db.seed import CUSTOMERS

POLICIES_DIR = Path("data/policies")
TICKETS_FILE = Path("evals/tickets_15.json")
REQUIRED_KEYS = {
    "id",
    "customer_id",
    "message",
    "ticket_type",
    "expected_action",
    "expected_db_change",
    "expected_policy_file",
    "expected_policy_section",
    "rationale",
}


def _policy_headings(path: Path) -> set[str]:
    headings: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            headings.add(line.removeprefix("## ").strip())
    return headings


def test_five_policy_files_exist() -> None:
    expected = {
        "refunds.md",
        "duplicate_charges.md",
        "cancellation.md",
        "plans_and_billing.md",
        "escalation.md",
    }
    actual = {p.name for p in POLICIES_DIR.glob("*.md")}
    assert actual == expected


def test_fifteen_tickets_valid_and_reference_real_policies() -> None:
    tickets = json.loads(TICKETS_FILE.read_text(encoding="utf-8"))
    assert len(tickets) == 15

    seeded_customer_ids = {str(c["id"]) for c in CUSTOMERS}
    seen_ids: set[str] = set()

    for ticket in tickets:
        assert REQUIRED_KEYS.issubset(ticket.keys())
        assert ticket["id"] not in seen_ids
        seen_ids.add(ticket["id"])
        assert ticket["customer_id"] in seeded_customer_ids

        policy_path = POLICIES_DIR / ticket["expected_policy_file"]
        assert policy_path.is_file(), f"Missing policy file: {policy_path}"
        headings = _policy_headings(policy_path)
        assert ticket["expected_policy_section"] in headings, (
            f"Ticket {ticket['id']} references unknown section "
            f"{ticket['expected_policy_section']!r} in {policy_path.name}"
        )
