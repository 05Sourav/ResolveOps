"""Add embedding_model column to policy_chunks to prevent mixing vector spaces.

Revision ID: 0002_policy_chunk_embedding_model
Revises: 0001_initial_schema
Create Date: 2027-01-01
"""

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

revision: str = "0002_chunk_embedding_model"
down_revision: str | None = "0001_initial_schema"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "policy_chunks",
        sa.Column("embedding_model", sa.String(length=128), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("policy_chunks", "embedding_model")
