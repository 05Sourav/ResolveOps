"""Allow only one approval row per ticket.

Revision ID: 0003_unique_approval_ticket
Revises: 0002_chunk_embedding_model
Create Date: 2027-01-02
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003_unique_approval_ticket"
down_revision: str | None = "0002_chunk_embedding_model"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_unique_constraint("uq_approvals_ticket_id", "approvals", ["ticket_id"])


def downgrade() -> None:
    op.drop_constraint("uq_approvals_ticket_id", "approvals", type_="unique")
