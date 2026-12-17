from datetime import UTC, datetime
from typing import Literal

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB
from sqlmodel import Field, SQLModel

from app.config import PROMPT, STARTERS


def now() -> datetime:
    return datetime.now(UTC)


def in_store(column, store_name: str):
    prefix = store_name + "/documents/"
    return sa.func.substr(column, 1, len(prefix)) == prefix


Trigger = Literal["cron", "manual", "cli", "demo"]


class Article(SQLModel, table=True):
    __tablename__ = "articles"
    id: int | None = Field(default=None, primary_key=True)
    external_id: int = Field(
        sa_column=sa.Column(sa.BigInteger, unique=True, nullable=False, index=True)
    )
    slug: str = Field(unique=True, index=True)
    title: str
    section_name: str | None = None
    source_url: str
    content_hash: str = Field(max_length=64, index=True)
    markdown_content: str = Field(sa_type=sa.Text)
    remote_file_id: str | None = None
    chunk_count: int = 0
    zendesk_updated_at: datetime | None = None
    sync_status: str = "pending"
    created_at: datetime = Field(default_factory=now)
    updated_at: datetime = Field(default_factory=now)


class ArticleChunk(SQLModel, table=True):
    __tablename__ = "article_chunks"
    __table_args__ = (
        sa.Index("uq_article_chunk_part", "article_id", "part", unique=True),
    )
    name: str = Field(primary_key=True)
    article_id: int = Field(foreign_key="articles.id", ondelete="CASCADE", index=True)
    part: int | None = Field(default=None, ge=1)


class PendingChunkUpload(SQLModel, table=True):
    __tablename__ = "pending_chunk_uploads"
    store_name: str = Field(primary_key=True)
    external_id: int = Field(sa_column=sa.Column(sa.BigInteger, primary_key=True))
    content_hash: str = Field(max_length=64, primary_key=True)
    window: str = Field(primary_key=True)
    part: int = Field(primary_key=True)


class PendingDocumentDelete(SQLModel, table=True):
    __tablename__ = "pending_document_deletes"
    name: str = Field(primary_key=True)


class PendingMarkdownDelete(SQLModel, table=True):
    __tablename__ = "pending_markdown_deletes"
    slug: str = Field(primary_key=True)
    content_hash: str = Field(max_length=64)


class PendingMarkdownWrite(SQLModel, table=True):
    __tablename__ = "pending_markdown_writes"
    slug: str = Field(primary_key=True)
    content_hash: str = Field(max_length=64)


class SyncRun(SQLModel, table=True):
    __tablename__ = "sync_runs"
    id: int | None = Field(default=None, primary_key=True)
    trigger_type: str
    status: str = "running"
    articles_fetched: int = 0
    added_count: int = 0
    updated_count: int = 0
    skipped_count: int = 0
    uploaded_count: int = 0
    chunks_embedded: int = 0
    log_output: str | None = Field(default=None, sa_type=sa.Text)
    error_message: str | None = None
    started_at: datetime = Field(default_factory=now, index=True)
    finished_at: datetime | None = None


class SyncRunItem(SQLModel, table=True):
    __tablename__ = "sync_run_items"
    id: int | None = Field(default=None, primary_key=True)
    sync_run_id: int = Field(foreign_key="sync_runs.id", ondelete="CASCADE", index=True)
    article_id: int | None = Field(
        default=None, foreign_key="articles.id", ondelete="SET NULL"
    )
    action: str
    content_hash: str = Field(max_length=64)
    chunks_count: int = 0
    detail: str | None = None
    created_at: datetime = Field(default_factory=now)


class AssistantConfig(SQLModel, table=True):
    __tablename__ = "assistant_configs"
    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(default="optibot-default", unique=True)
    model_name: str
    file_search_store_name: str | None = None
    embedding_model: str = "models/gemini-embedding-001"
    system_prompt: str = Field(default=PROMPT, sa_type=sa.Text)
    max_tokens_per_chunk: int = 400
    max_overlap_tokens: int = 60
    starter_prompts: list[str] = Field(
        default_factory=STARTERS.copy,
        sa_column=sa.Column(
            sa.JSON().with_variant(JSONB(), "postgresql"), nullable=False
        ),
    )
    is_active: bool = True
    updated_at: datetime = Field(default_factory=now)
