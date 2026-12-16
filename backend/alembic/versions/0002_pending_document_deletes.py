"""Track superseded Gemini documents and renamed Markdown files."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_document_deletes",
        sa.Column("name", sa.String(), primary_key=True),
    )
    op.create_table(
        "pending_markdown_deletes",
        sa.Column("slug", sa.String(), primary_key=True),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("pending_markdown_deletes")
    op.drop_table("pending_document_deletes")
