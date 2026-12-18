from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.api.routes import articles, chat, health, sync
from app.config import ROOT, Settings
from app.db.seed import initialize
from app.db.session import database
from app.services.chat_cache import ChatCache
from app.services.gemini_store import ChatQuota


def create_app(settings: Settings) -> FastAPI:
    @asynccontextmanager
    async def lifespan(api):
        engine = database(settings)
        try:
            initialize(engine, settings)
            api.state.settings = settings
            api.state.engine = engine
            api.state.limits = chat.Limits()
            api.state.chat_cache = ChatCache()
            api.state.chat_quota = ChatQuota()
            yield
        finally:
            engine.dispose()

    api = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    for group in (health, sync, articles, chat):
        api.include_router(group.router, prefix="/api")

    dist = ROOT / "frontend/dist"
    index = dist / "index.html"
    if index.is_file():

        async def ui_entrypoint() -> FileResponse:
            return FileResponse(index)

        for path in (
            "/chat",
            "/chat/{thread_id}",
            "/knowledge-base",
            "/knowledge-base/{slug}",
            "/sync-logs",
        ):
            api.add_api_route(
                path, ui_entrypoint, methods=["GET", "HEAD"], include_in_schema=False
            )

    if dist.is_dir():
        api.mount("/", StaticFiles(directory=dist, html=True))
    return api


app = create_app(Settings())
