from fastapi import APIRouter, Request
from sqlmodel import Session, func, select

from app.db.models import Article
from app.db.seed import chat_ready, config_row

router = APIRouter()


@router.get("/health")
def health(request: Request):
    with Session(request.app.state.engine) as session:
        config = config_row(session)
        return {
            "database": "ok",
            "store_configured": bool(config and config.file_search_store_name),
            "chat_ready": chat_ready(session, request.app.state.settings, config),
        }


@router.get("/config/assistant")
def configuration(request: Request):
    with Session(request.app.state.engine) as session:
        config = config_row(session)
        count = session.scalar(select(func.count()).select_from(Article))
        return {
            **config.model_dump(
                include={
                    "system_prompt",
                    "model_name",
                    "max_tokens_per_chunk",
                    "max_overlap_tokens",
                    "starter_prompts",
                }
            ),
            "article_count": count,
            "chat_ready": chat_ready(session, request.app.state.settings, config),
        }
