import argparse
from hashlib import sha256
from pathlib import Path

from sqlalchemy import Engine
from sqlmodel import Session, select

from app.config import Settings
from app.db.models import Article, AssistantConfig, SyncRun, SyncRunItem, in_store, now
from app.db.session import MIGRATION_LOCK_ID, database, lock, migrate


def config_row(session: Session) -> AssistantConfig | None:
    return session.exec(
        select(AssistantConfig).where(AssistantConfig.name == "optibot-default")
    ).one_or_none()


def chat_ready(
    session: Session, settings: Settings, config: AssistantConfig | None
) -> bool:
    if not settings.api_key or not config or not config.file_search_store_name:
        return False
    article = session.exec(
        select(Article.id)
        .where(
            Article.sync_status == "synced",
            in_store(Article.remote_file_id, config.file_search_store_name),
        )
        .limit(1)
    ).first()
    return article is not None


def seed_base(session: Session, settings: Settings):
    existing = config_row(session)
    config = AssistantConfig(model_name=settings.gemini_model)
    if existing:
        config.id = existing.id
        config.file_search_store_name = existing.file_search_store_name
        config.max_tokens_per_chunk = existing.max_tokens_per_chunk
        config.max_overlap_tokens = existing.max_overlap_tokens
    if settings.gemini_store_name:
        config.file_search_store_name = settings.gemini_store_name
    session.merge(config)


def seed_demo(session: Session):
    files = sorted(Path(__file__).with_name("fixtures").glob("demo-*.md"))
    if not files:
        raise FileNotFoundError("Demo fixtures are missing")
    obsolete_demo_items = session.exec(
        select(Article, SyncRunItem)
        .join(SyncRunItem, SyncRunItem.article_id == Article.id)
        .join(SyncRun, SyncRun.id == SyncRunItem.sync_run_id)
        .where(
            Article.external_id < 0,
            Article.section_name == "Demo",
            Article.slug.not_in([file.stem for file in files]),
            SyncRun.trigger_type == "demo",
            SyncRunItem.detail == Article.slug,
        )
    )
    for article, item in obsolete_demo_items:
        session.delete(item)
        session.delete(article)

    samples = []
    for num, file in enumerate(files, 1):
        md = file.read_text(encoding="utf-8")
        row = session.exec(
            select(Article).where(
                Article.slug == file.stem,
                Article.external_id < 0,
                Article.section_name == "Demo",
            )
        ).one_or_none()
        if not row:
            row = Article(slug=file.stem)
        row.external_id = -num
        row.title = md.splitlines()[0][2:]
        row.source_url = md.splitlines()[2].removeprefix("Article URL: ")
        row.markdown_content = md
        row.content_hash = sha256(md.encode()).hexdigest()
        row.chunk_count = 1
        row.section_name = "Demo"
        session.add(row)
        samples.append(row)
    session.flush()
    count = len(samples)
    for action in ("added", "skipped"):
        marker = f"Offline demo: {count} articles {action}"
        if session.exec(
            select(SyncRun).where(
                SyncRun.trigger_type == "demo", SyncRun.log_output == marker
            )
        ).first():
            continue
        run = SyncRun(
            trigger_type="demo",
            status="success",
            articles_fetched=count,
            log_output=marker,
            finished_at=now(),
        )
        if action == "added":
            run.added_count = count
        else:
            run.skipped_count = count
        session.add(run)
        session.flush()
        for article in samples:
            session.add(
                SyncRunItem(
                    sync_run_id=run.id,
                    article_id=article.id,
                    action=action,
                    content_hash=article.content_hash,
                    detail=article.slug,
                )
            )


def initialize(engine: Engine, settings: Settings, demo: bool = False):
    if demo and (settings.app_env != "development" or engine.dialect.name != "sqlite"):
        raise ValueError("Demo fixtures require a development SQLite database.")
    with lock(engine, settings, MIGRATION_LOCK_ID):
        if settings.run_migrations:
            migrate(engine)
        with Session(engine) as session:
            seed_base(session, settings)
            if demo:
                seed_demo(session)
            session.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["base", "demo"], required=True)
    args = parser.parse_args()
    settings = Settings()
    initialize(database(settings), settings, demo=args.mode == "demo")
