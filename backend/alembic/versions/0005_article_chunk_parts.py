"""Map published document IDs to their one-based position in the article."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # SQLite can persist ADD COLUMN even if the subsequent backfill rolls back.
    bind = op.get_bind()
    if bind.dialect.name != "sqlite" or not any(
        column["name"] == "part"
        for column in sa.inspect(bind).get_columns("article_chunks")
    ):
        op.add_column("article_chunks", sa.Column("part", sa.Integer(), nullable=True))
    # Only the first document is identifiable without Gemini's inventory.
    op.execute(
        """
        UPDATE article_chunks SET part = 1
        WHERE EXISTS (
            SELECT 1 FROM articles
            WHERE articles.id = article_chunks.article_id
              AND articles.remote_file_id = article_chunks.name
        )
        """
    )
    op.create_index(
        "uq_article_chunk_part", "article_chunks", ["article_id", "part"], unique=True
    )


def downgrade() -> None:
    op.drop_index("uq_article_chunk_part", table_name="article_chunks")
    op.drop_column("article_chunks", "part")
