"""Reconcile chunk uploads whose indexing result was not received."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_chunk_uploads",
        sa.Column("store_name", sa.String(), primary_key=True),
        sa.Column("external_id", sa.BigInteger(), primary_key=True),
        sa.Column("content_hash", sa.String(64), primary_key=True),
        sa.Column("window", sa.String(), primary_key=True),
        sa.Column("part", sa.Integer(), primary_key=True),
    )


def downgrade() -> None:
    op.drop_table("pending_chunk_uploads")
