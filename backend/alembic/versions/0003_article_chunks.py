"""Track each active File Search document for an article."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "article_chunks",
        sa.Column("name", sa.String(), primary_key=True),
        sa.Column(
            "article_id",
            sa.Integer(),
            sa.ForeignKey("articles.id", ondelete="CASCADE"),
            nullable=False,
        ),
    )
    op.create_index("ix_article_chunks_article_id", "article_chunks", ["article_id"])


def downgrade() -> None:
    op.drop_table("article_chunks")
