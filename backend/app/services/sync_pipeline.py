import re
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
from google.genai.errors import APIError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, func, select

from app.config import Settings
from app.db.models import (
    Article,
    PendingDocumentDelete,
    PendingMarkdownDelete,
    SyncRun,
    SyncRunItem,
    Trigger,
    in_store,
    now,
)
from app.db.seed import config_row
from app.db.session import SYNC_LOCK_ID, lock
from app.services.cleaner import Document
from app.services.gemini_store import Store, get_client, metadata
from app.services.scraper import scrape

SYNC_ERRORS = (
    OSError,
    httpx.HTTPError,
    APIError,
    SQLAlchemyError,
    RuntimeError,
    ValueError,
    KeyError,
)


def redact(text: str | None) -> str:
    return re.sub(
        r"(?i)AQ\.[\w-]+|AIza[\w-]+|(?:api[_-]?)?key\s*=\s*\S+|"
        r"postgres(?:ql)?(?:\+psycopg)?://\S+|bearer\s+\S+|fileSearchStores/[\w/-]+",
        "[redacted]",
        text or "",
    )


def summary(run: SyncRun):
    return (
        f"Articles fetched: {run.articles_fetched} | Added: {run.added_count} | Updated: {run.updated_count}"
        f" | Skipped: {run.skipped_count} | Uploaded: {run.uploaded_count}"
        f" | Estimated chunks embedded: {run.chunks_embedded}"
    )


def reserve(
    engine: Engine, settings: Settings, trigger: Trigger
) -> tuple[int, ExitStack]:
    with ExitStack() as stack:
        stack.enter_context(lock(engine, settings, SYNC_LOCK_ID))
        with Session(engine, expire_on_commit=False) as session:
            for stale in session.exec(
                select(SyncRun).where(SyncRun.status == "running")
            ):
                stale.status = "failed"
                stale.finished_at = now()
                stale.error_message = "Previous worker interrupted"
                stale.log_output = summary(stale)
            run = SyncRun(trigger_type=trigger)
            session.add(run)
            session.commit()
            return run.id, stack.pop_all()


def update_article(session: Session, row: Article, doc: Document):
    if row.slug != doc.slug and re.fullmatch(
        rf"{doc.external_id}-[a-z0-9-]+", row.slug
    ):
        session.merge(
            PendingMarkdownDelete(slug=row.slug, content_hash=row.content_hash)
        )
    row.sqlmodel_update(doc.model_dump())


def cleanup_markdown(session: Session, directory: Path) -> int:
    failures = 0
    for item in session.exec(select(PendingMarkdownDelete)).all():
        path = directory / f"{item.slug}.md"
        if path.parent != directory or session.scalar(
            select(Article.id).where(Article.slug == item.slug)
        ):
            session.delete(item)
            continue
        try:
            if (
                not path.is_symlink()
                and sha256(path.read_bytes()).hexdigest() == item.content_hash
            ):
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            failures += 1
            continue
        session.delete(item)
    session.commit()
    return failures


def sync_article(
    session: Session,
    run: SyncRun,
    doc: Document,
    directory: Path,
    store: Store,
    remote: list,
) -> int:
    row = session.exec(
        select(Article).where(Article.external_id == doc.external_id)
    ).one_or_none()
    versions = {
        item.name: metadata(item).get("content_hash")
        for item in remote
        if item.state == "STATE_ACTIVE"
    }
    active = [name for name, digest in versions.items() if digest == doc.content_hash]
    current = (
        row
        and row.remote_file_id in active
        and row.sync_status == "synced"
        and row.content_hash == doc.content_hash
    )
    uploaded = False
    chunks = store.chunk_estimate(doc.markdown_content)
    try:
        if current:
            name = row.remote_file_id
            action = "skipped"
        else:
            if active:
                name = active[0]
            elif any(
                item.state == "STATE_PENDING"
                and metadata(item).get("content_hash") == doc.content_hash
                for item in remote
            ):
                raise RuntimeError("Matching upload is still indexing")
            else:
                with TemporaryDirectory() as staging:
                    name = store.upload(doc, doc.write(Path(staging)))
                    uploaded = True
            action = "updated" if row and row.remote_file_id else "added"
        doc.write(directory)
        if row is None:
            row = Article(**doc.model_dump())
            session.add(row)
        elif not current:
            update_article(session, row, doc)
        row.zendesk_updated_at = doc.zendesk_updated_at
        row.section_name = doc.section_name
        row.chunk_count = chunks
        row.sync_status = "synced"
        row.remote_file_id = name
        if not current:
            row.updated_at = now()
        session.flush()
        for item in remote:
            if item.name != name and item.state != "STATE_PENDING":
                session.merge(PendingDocumentDelete(name=item.name))
        if uploaded:
            run.uploaded_count += 1
            run.chunks_embedded += row.chunk_count
        if action == "skipped":
            run.skipped_count += 1
        elif action == "added":
            run.added_count += 1
        else:
            run.updated_count += 1
        session.add(
            SyncRunItem(
                sync_run_id=run.id,
                article_id=row.id,
                action=action,
                content_hash=doc.content_hash,
                chunks_count=row.chunk_count,
                detail=doc.slug,
            )
        )
        session.commit()
    except SYNC_ERRORS as exc:
        session.rollback()
        if uploaded:
            run.uploaded_count += 1
            run.chunks_embedded += chunks
        existing = session.exec(
            select(Article).where(Article.external_id == doc.external_id)
        ).one_or_none()
        if not existing:
            existing = Article(
                **doc.model_dump(exclude={"content_hash"}), content_hash=""
            )
            session.add(existing)
        previous_active = (
            existing.remote_file_id
            and versions.get(existing.remote_file_id) == existing.content_hash
        )
        existing.sync_status = "synced" if previous_active else "failed"
        session.flush()
        session.add(
            SyncRunItem(
                sync_run_id=run.id,
                article_id=existing.id,
                action="failed",
                content_hash=doc.content_hash,
                chunks_count=chunks if uploaded else 0,
                detail=redact(f"{doc.slug} ({type(exc).__name__})"),
            )
        )
        session.commit()
        return 1
    return 0


def cleanup_documents(
    session: Session, store: Store, deferred: set[str]
) -> tuple[int, set[str]]:
    pending = session.exec(
        select(PendingDocumentDelete).where(
            in_store(PendingDocumentDelete.name, store.name)
        )
    ).all()
    deleted = set()
    if not pending:
        return 0, deleted
    active = set(session.exec(select(Article.remote_file_id)))
    failures = 0
    for item in pending:
        if item.name in deferred:
            continue
        if item.name not in active:
            try:
                store.delete(item.name)
                deleted.add(item.name)
            except SYNC_ERRORS:
                failures += 1
                continue
        session.delete(item)
    session.commit()
    return failures, deleted


def apply_delta(
    session: Session,
    run: SyncRun,
    settings: Settings,
    docs: list[Document],
    store: Store,
):
    known_names = session.exec(
        select(Article.remote_file_id).where(
            Article.external_id > 0, Article.remote_file_id.is_not(None)
        )
    )
    queued = session.exec(
        select(PendingDocumentDelete.name).where(
            in_store(PendingDocumentDelete.name, store.name)
        )
    )
    inventory = store.inventory(set(known_names).union(queued))
    errors = 0
    deferred = set()
    for doc in docs:
        remote = inventory.pop(doc.external_id, [])
        failed = sync_article(session, run, doc, settings.articles, store, remote)
        errors += failed
        deferred.update(
            item.name for item in remote if failed or item.state == "STATE_PENDING"
        )
    failures, deleted = cleanup_documents(session, store, deferred)
    errors += failures
    errors += cleanup_markdown(session, settings.articles)
    if settings.max_articles == 0 and not errors and len(docs) >= 30:
        live = {doc.external_id for doc in docs}
        for remote in inventory.values():
            for item in remote:
                if item.name not in deleted:
                    session.merge(PendingDocumentDelete(name=item.name))
        for outdated in session.exec(select(Article).where(Article.external_id > 0)):
            if outdated.external_id not in live:
                session.delete(outdated)
        session.commit()
        failures, _ = cleanup_documents(session, store, deferred)
        errors += failures
    return errors


def discover(session: Session, settings: Settings) -> list[Document]:
    known_ids = set(
        session.exec(select(Article.external_id).where(Article.external_id > 0))
    )
    if not known_ids:
        return scrape(settings.max_articles)
    since = session.scalar(
        select(func.max(SyncRun.started_at)).where(
            SyncRun.status == "success", SyncRun.trigger_type != "demo"
        )
    )
    if since is None:
        first_run = session.scalar(
            select(func.min(SyncRun.started_at)).where(SyncRun.trigger_type != "demo")
        )
        first_article = session.scalar(
            select(func.min(Article.created_at)).where(Article.external_id > 0)
        )
        since = min(first_run, first_article) if first_run else first_article
    return scrape(settings.max_articles, since=since, known_ids=known_ids)


def execute(engine: Engine, settings: Settings, run_id: int, lease: ExitStack) -> bool:
    with lease, Session(engine, expire_on_commit=False) as session:
        run = session.get(SyncRun, run_id)
        details = []
        stage = "Configuration"
        try:
            config = config_row(session)
            with get_client(settings) as client:
                stage = "Zendesk fetch"
                docs = discover(session, settings)
                run.articles_fetched = len(docs)
                session.commit()
                stage = "File Search store"
                store = Store(client, config)
                config.file_search_store_name = store.name
                session.commit()
                details.append(
                    f"Chunking: {config.max_tokens_per_chunk} words, "
                    f"{config.max_overlap_tokens} overlap"
                )
                stage = "Delta sync"
                failures = apply_delta(session, run, settings, docs, store)
                if failures:
                    run.error_message = f"{failures} upload or cleanup failures"
                stage = "Store metrics"
                details.append(store.stats())
        except SYNC_ERRORS as exc:
            session.rollback()
            run.error_message = redact(f"{stage} failed ({type(exc).__name__})")
        run.status = "failed" if run.error_message else "success"
        run.finished_at = now()
        details.extend([summary(run), f"Files embedded: {run.uploaded_count}"])
        if run.error_message:
            details.append(run.error_message)
        run.log_output = redact("\n".join(details))
        session.commit()
        print(run.log_output, flush=True)
        return run.status == "success"


def prepare(engine: Engine, settings: Settings):
    with lock(engine, settings, SYNC_LOCK_ID), Session(engine) as session:
        started_at = now()
        docs = discover(session, settings)
        for doc in docs:
            doc.write(settings.articles)
            row = session.exec(
                select(Article).where(Article.external_id == doc.external_id)
            ).one_or_none()
            if not row:
                session.add(Article(**doc.model_dump(), created_at=started_at))
            elif not row.remote_file_id:
                update_article(session, row, doc)
        session.commit()
        if cleanup_markdown(session, settings.articles):
            raise OSError("Could not remove superseded Markdown files")
        print(f"Prepared {len(docs)} Markdown articles")
