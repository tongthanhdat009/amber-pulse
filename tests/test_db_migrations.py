import multiprocessing
from concurrent.futures import ProcessPoolExecutor
from shutil import copytree

import pytest
from alembic import command
from alembic.config import Config
from app.config import ROOT
from app.db.models import Article, ArticleChunk, AssistantConfig, SyncRun, SyncRunItem
from app.db.seed import initialize
from app.db.session import Busy, database, migrate
from app.services.sync_pipeline import publish_parts, reserve
from sqlalchemy import event, inspect, text
from sqlmodel import Session, select


def test_seed(engine, settings, tmp_path, monkeypatch):
    fixtures = copytree(ROOT / "backend/app/db/fixtures", tmp_path / "fixtures")
    (fixtures / "README.md").write_text("# Notes", encoding="utf-8")
    monkeypatch.setattr("app.db.seed.__file__", str(tmp_path / "seed.py"))
    with Session(engine) as session:
        config = session.exec(select(AssistantConfig)).one()
        assert (
            config.system_prompt
            == """You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply."""
        )
        config.file_search_store_name = "fileSearchStores/existing"
        session.commit()
    initialize(engine, settings, True)
    initialize(engine, settings, True)
    with Session(engine) as session:
        assert (
            session.exec(select(AssistantConfig)).one().file_search_store_name
            == "fileSearchStores/existing"
        )
        assert dict(session.exec(select(Article.external_id, Article.slug)).all()) == {
            -1: "demo-files",
            -2: "demo-formats",
            -3: "demo-youtube",
        }
        assert len(session.exec(select(SyncRun)).all()) == 2
        assert len(session.exec(select(SyncRunItem)).all()) == 6
    settings.app_env = "production"
    with pytest.raises(ValueError):
        initialize(engine, settings, True)


def test_reseed_repairs_demo_with_instructions(engine, settings):
    initialize(engine, settings, True)
    with Session(engine) as session:
        for article in session.exec(select(Article).order_by(Article.external_id)):
            article.external_id -= 2
            session.flush()
        for external_id, slug in [
            (-1, "AGENTS"),
            (-2, "README"),
            (-9, "notes"),
            (42, "guide"),
        ]:
            article = Article(
                external_id=external_id,
                slug=slug,
                section_name="Demo",
                title="Fixtures",
                source_url="Seed demo content",
                content_hash="a" * 64,
                markdown_content="# Fixtures\n\nSeed demo content",
            )
            session.add(article)
            if slug in ("AGENTS", "README"):
                session.flush()
                for run in session.exec(select(SyncRun)):
                    session.add(
                        SyncRunItem(
                            sync_run_id=run.id,
                            article_id=article.id,
                            action="added" if run.added_count else "skipped",
                            content_hash=article.content_hash,
                            detail=slug,
                        )
                    )
        session.commit()

    initialize(engine, settings, True)
    initialize(engine, settings, True)
    with Session(engine) as session:
        assert dict(session.exec(select(Article.external_id, Article.slug)).all()) == {
            -1: "demo-files",
            -2: "demo-formats",
            -3: "demo-youtube",
            -9: "notes",
            42: "guide",
        }
        assert len(session.exec(select(SyncRun)).all()) == 2
        assert len(session.exec(select(SyncRunItem)).all()) == 6


def _reserve_from_worker(settings):
    engine = database(settings)
    try:
        run_id, lease = reserve(engine, settings, "cron")
        lease.close()
        return run_id
    finally:
        engine.dispose()


def test_sqlite_sync_lock_across_processes(engine, settings, monkeypatch):
    monkeypatch.chdir(settings.data_dir)
    worker_settings = settings.model_copy(
        update={
            "data_dir": settings.data_dir / "worker",
            "database_url": "sqlite:///state.db",
        }
    )
    with ProcessPoolExecutor(
        max_workers=1, mp_context=multiprocessing.get_context("spawn")
    ) as worker:
        first_id, lease = reserve(engine, settings, "manual")
        with lease:
            with pytest.raises(Busy):
                worker.submit(_reserve_from_worker, worker_settings).result(timeout=30)
            with Session(engine) as session:
                assert session.exec(select(SyncRun)).one().status == "running"
        next_id = worker.submit(_reserve_from_worker, worker_settings).result(
            timeout=30
        )
        assert next_id != first_id


@pytest.mark.parametrize("url", ["sqlite:///:memory:", "sqlite://"])
def test_in_memory(settings, url):
    settings.database_url = url
    engine = database(settings)
    initialize(engine, settings)
    with Session(engine) as session:
        assert session.exec(select(AssistantConfig)).one().max_overlap_tokens == 60
    _, lease = reserve(engine, settings, "manual")
    with lease, pytest.raises(Busy):
        reserve(engine, settings, "cron")
    engine.dispose()


@pytest.mark.parametrize("interrupt", [False, True])
def test_upgrade_only_numbers_documents_in_confirmed_order(settings, interrupt):
    engine = database(settings)
    cfg = Config(str(ROOT / "backend/alembic.ini"))
    with engine.begin() as connection:
        cfg.attributes["connection"] = connection
        command.upgrade(cfg, "0004")
    with Session(engine) as db:
        article = Article(
            external_id=42,
            slug="42-guide",
            title="Guide",
            source_url="https://support.optisigns.com/guide",
            content_hash="a" * 64,
            markdown_content="Guide",
            sync_status="synced",
            remote_file_id="z",
            chunk_count=3,
        )
        db.add(article)
        db.flush()
        db.execute(
            text("INSERT INTO article_chunks (article_id, name) VALUES (:id, :name)"),
            [{"id": article.id, "name": name} for name in ("a", "z", "b")],
        )
        db.commit()
    if interrupt:

        def stop_before_index(conn, cursor, statement, parameters, context, many):
            if "CREATE UNIQUE INDEX uq_article_chunk_part" in statement:
                raise RuntimeError("interrupted migration")

        event.listen(engine, "before_cursor_execute", stop_before_index)
        try:
            with pytest.raises(RuntimeError, match="interrupted migration"):
                migrate(engine)
        finally:
            event.remove(engine, "before_cursor_execute", stop_before_index)
        with engine.connect() as connection:
            assert (
                connection.scalar(text("SELECT version_num FROM alembic_version"))
                == "0004"
            )
    migrate(engine)
    indexes = inspect(engine).get_indexes("article_chunks")
    assert any(
        idx["name"] == "uq_article_chunk_part" and idx["unique"] for idx in indexes
    )
    with Session(engine) as db:
        article = db.exec(select(Article)).one()

        def parts():
            return {chunk.name: chunk.part for chunk in db.exec(select(ArticleChunk))}

        assert parts() == {"z": 1, "a": None, "b": None}
        publish_parts(db, article, ["z", "b", "a"], [])
        db.commit()
        assert parts() == {"z": 1, "b": 2, "a": 3}
        publish_parts(db, article, ["z", "a", "c"], [])
        db.commit()
        assert parts() == {"z": 1, "a": 2, "c": 3}
