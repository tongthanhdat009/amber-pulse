"""Record interrupted Markdown replacements before publishing article state."""

import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pending_markdown_writes",
        sa.Column("slug", sa.String(), primary_key=True),
        sa.Column("content_hash", sa.String(64), nullable=False),
        if_not_exists=True,
    )


def downgrade() -> None:
    op.drop_table("pending_markdown_writes")
