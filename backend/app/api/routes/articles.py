from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from sqlmodel import Session, func, select

from app.db.models import Article, ArticleChunk

router = APIRouter()


@router.get("/articles")
def articles(
    request: Request,
    q: str = Query("", max_length=180),
    status: Literal["pending", "synced", "failed"] | None = None,
):
    published = (
        select(func.count(ArticleChunk.name))
        .where(
            ArticleChunk.article_id == Article.id,
            ArticleChunk.part.between(1, Article.chunk_count),
        )
        .scalar_subquery()
    )
    query = select(
        Article.id,
        Article.slug,
        Article.title,
        Article.section_name,
        Article.chunk_count,
        (
            (Article.sync_status == "synced")
            & (Article.chunk_count > 0)
            & (published == Article.chunk_count)
        ).label("chunks_verified"),
        Article.sync_status,
        Article.updated_at,
    ).order_by(Article.title)
    if q:
        query = query.where(
            Article.title.icontains(q, autoescape=True)
            | Article.section_name.icontains(q, autoescape=True)
        )
    if status:
        query = query.where(Article.sync_status == status)
    with Session(request.app.state.engine) as session:
        return session.execute(query).mappings().all()


@router.get("/articles/{slug}")
def detail(slug: str, request: Request):
    with Session(request.app.state.engine) as session:
        row = session.exec(select(Article).where(Article.slug == slug)).one_or_none()
        if not row:
            raise HTTPException(404, "Article not found")
        return row.model_dump(exclude={"remote_file_id"})
