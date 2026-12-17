import re
from contextlib import ExitStack
from hashlib import sha256
from pathlib import Path
from stat import S_ISREG
from tempfile import TemporaryDirectory

import httpx
from google.genai.errors import APIError
from sqlalchemy import Engine
from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, func, select

from app.config import Settings
from app.db.models import (
    Article,
    ArticleChunk,
    PendingChunkUpload,
    PendingDocumentDelete,
    PendingMarkdownDelete,
    PendingMarkdownWrite,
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
    label = "Chunks embedded"
    if "Estimated chunks embedded:" in (run.log_output or ""):
        label = "Estimated chunks embedded"
    return (
        f"Articles fetched: {run.articles_fetched} | Added: {run.added_count} | Updated: {run.updated_count}"
        f" | Skipped: {run.skipped_count} | Uploaded: {run.uploaded_count}"
        f" | {label}: {run.chunks_embedded}"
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
                stale.log_output = (stale.log_output or "") + summary(stale)
            run = SyncRun(trigger_type=trigger)
            session.add(run)
            session.commit()
            return run.id, stack.pop_all()


def queue_markdown_delete(session: Session, row: Article):
    if not re.fullmatch(rf"{row.external_id}-[a-z0-9-]+", row.slug):
        return
    if not session.get(PendingMarkdownDelete, row.slug):
        session.add(PendingMarkdownDelete(slug=row.slug, content_hash=row.content_hash))


def update_article(session: Session, row: Article, doc: Document):
    if row.slug != doc.slug:
        queue_markdown_delete(session, row)
    row.sqlmodel_update(doc.model_dump())


def publish_markdown(session: Session, doc: Document, directory: Path):
    doc.write(directory)
    staged = session.get(PendingMarkdownDelete, doc.slug)
    if staged:
        session.delete(staged)


def matches_markdown(
    directory: Path, item: PendingMarkdownWrite | PendingMarkdownDelete
):
    path = directory / f"{item.slug}.md"
    try:
        return (
            path.parent == directory
            and S_ISREG(path.lstat().st_mode)
            and sha256(path.read_bytes()).hexdigest() == item.content_hash
        )
    except FileNotFoundError:
        return False


def recover_markdown_writes(session: Session, directory: Path):
    # A process can exit between the atomic replace and the article commit.
    writes = session.exec(select(PendingMarkdownWrite)).all()
    for item in writes:
        if matches_markdown(directory, item):
            session.merge(
                PendingMarkdownDelete(slug=item.slug, content_hash=item.content_hash)
            )
        session.delete(item)
    if writes:
        session.commit()


def cleanup_markdown(
    session: Session, directory: Path, prepared: set[str] | None = None
) -> int:
    failures = 0
    for item in session.exec(select(PendingMarkdownDelete)).all():
        if prepared and item.slug in prepared:
            continue
        path = directory / f"{item.slug}.md"
        published_hash = session.scalar(
            select(Article.content_hash).where(Article.slug == item.slug)
        )
        if published_hash is not None and published_hash != item.content_hash:
            continue
        if published_hash is not None:
            session.delete(item)
            continue
        try:
            if matches_markdown(directory, item):
                path.unlink()
        except FileNotFoundError:
            pass
        except OSError:
            failures += 1
            continue
        session.delete(item)
    session.commit()
    return failures


def matching_parts(doc: Document, remote: list, window: str | None):
    active = {}
    pending = set()
    for item in remote:
        fields = metadata(item)
        if (
            fields.get("content_hash") != doc.content_hash
            or fields.get("window") != window
        ):
            continue
        part = fields.get("part") if window else "1"
        if item.state == "STATE_ACTIVE":
            active.setdefault(part, item.name)
        elif item.state == "STATE_PENDING":
            pending.add(part)
    return active, pending


def publish_parts(session: Session, row: Article, names: list[str], remote: list):
    previous = session.exec(
        select(ArticleChunk).where(ArticleChunk.article_id == row.id)
    ).all()
    current = {name: index for index, name in enumerate(names, 1)}
    if len(current) != len(names):
        raise ValueError("Duplicate document ID in article")
    retained = set()
    for chunk in previous:
        if chunk.part is not None and current.get(chunk.name) == chunk.part:
            retained.add(chunk.name)
        else:
            session.delete(chunk)
    session.flush()
    for name, index in current.items():
        if name not in retained:
            session.add(ArticleChunk(name=name, article_id=row.id, part=index))
    for item in remote:
        if item.name not in current and item.state != "STATE_PENDING":
            session.merge(PendingDocumentDelete(name=item.name))


def confirm_uploads(
    session: Session,
    run: SyncRun,
    confirmed: list[PendingChunkUpload],
    uploaded: int,
    detail: str,
) -> str:
    for receipt in confirmed:
        session.delete(receipt)
    if uploaded:
        run.uploaded_count += 1
    run.chunks_embedded += len(confirmed)
    recovered = len(confirmed) - uploaded
    if recovered:
        unit = "chunk" if recovered == 1 else "chunks"
        detail += f" (recovered {recovered} indexed {unit})"
        run.log_output = (run.log_output or "") + detail + "\n"
    return detail


def sync_article(
    session: Session,
    run: SyncRun,
    doc: Document,
    directory: Path,
    store: Store,
    remote: list,
    confirmed: list[PendingChunkUpload],
) -> int:
    row = session.exec(
        select(Article).where(Article.external_id == doc.external_id)
    ).one_or_none()
    chunks = store.chunks(doc.markdown_content)
    window = store.window_id if len(chunks) > 1 else None
    active, pending = matching_parts(doc, remote, window)
    recovered_current = any(
        receipt.content_hash == doc.content_hash and receipt.window == (window or "")
        for receipt in confirmed
    )
    uploaded = 0
    names = []
    try:
        if not chunks:
            raise ValueError("Empty Markdown article")
        with TemporaryDirectory() as staging:
            for index, chunk in enumerate(chunks, 1):
                key = str(index)
                if key in active:
                    names.append(active[key])
                    continue
                if key in pending:
                    raise RuntimeError("Matching upload is still indexing")
                suffix = f".part-{index:04d}" if window else ""
                path = Path(staging) / f"{doc.slug}{suffix}.md"
                path.write_bytes(chunk.encode())
                receipt = session.merge(
                    PendingChunkUpload(
                        store_name=store.name,
                        external_id=doc.external_id,
                        content_hash=doc.content_hash,
                        window=window or "",
                        part=index,
                    )
                )
                session.commit()
                names.append(store.upload(doc, path))
                confirmed.append(receipt)
                uploaded += 1
        name = names[0]
        if not row or not row.remote_file_id:
            action = "added"
        elif (
            uploaded
            or recovered_current
            or row.remote_file_id != name
            or row.content_hash != doc.content_hash
            or row.sync_status != "synced"
        ):
            action = "updated"
        else:
            action = "skipped"
        if row is None:
            row = Article(**doc.model_dump())
            session.add(row)
        elif action != "skipped":
            update_article(session, row, doc)
        row.zendesk_updated_at = doc.zendesk_updated_at
        row.section_name = doc.section_name
        row.chunk_count = len(chunks)
        row.sync_status = "synced"
        row.remote_file_id = name
        if action != "skipped":
            row.updated_at = now()
        session.flush()
        publish_parts(session, row, names, remote)
        detail = confirm_uploads(session, run, confirmed, uploaded, doc.slug)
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
                detail=detail,
            )
        )
        session.flush()
        publish_markdown(session, doc, directory)
        session.commit()
    except SYNC_ERRORS as exc:
        session.rollback()
        detail = confirm_uploads(
            session,
            run,
            confirmed,
            uploaded,
            redact(f"{doc.slug} ({type(exc).__name__})"),
        )
        existing = session.exec(
            select(Article).where(Article.external_id == doc.external_id)
        ).one_or_none()
        if not existing:
            existing = Article(
                **doc.model_dump(exclude={"content_hash"}), content_hash=""
            )
            session.add(existing)
        previous = set(
            session.exec(
                select(ArticleChunk.name).where(ArticleChunk.article_id == existing.id)
            )
        )
        available = {
            item.name
            for item in remote
            if item.state == "STATE_ACTIVE"
            and metadata(item).get("content_hash") == existing.content_hash
        }
        previous_active = existing.remote_file_id in available and previous <= available
        existing.sync_status = "synced" if previous_active else "failed"
        session.flush()
        session.add(
            SyncRunItem(
                sync_run_id=run.id,
                article_id=existing.id,
                action="failed",
                content_hash=doc.content_hash,
                chunks_count=len(confirmed),
                detail=detail,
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
    active.update(session.exec(select(ArticleChunk.name)))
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
    recover_markdown_writes(session, settings.articles)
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
    parts = session.exec(select(ArticleChunk.name))
    inventory = store.inventory(set(known_names).union(queued, parts))
    errors = 0
    deferred = set()
    # Gemini may finish a previous revision even after Zendesk changes or removes it.
    outstanding = {
        (r.external_id, r.content_hash, r.window or None, str(r.part)): r
        for r in session.exec(
            select(PendingChunkUpload).where(
                PendingChunkUpload.store_name == store.name
            )
        )
    }
    recovered: dict[int, list[PendingChunkUpload]] = {}
    for external_id, remote in inventory.items():
        for item in remote:
            if item.state == "STATE_PENDING":
                deferred.add(item.name)
            if item.state != "STATE_ACTIVE" or not outstanding:
                continue
            fields = metadata(item)
            window = fields.get("window")
            part = fields.get("part", "1" if window is None else None)
            key = (external_id, fields.get("content_hash"), window, part)
            receipt = outstanding.pop(key, None)
            if receipt:
                recovered.setdefault(external_id, []).append(receipt)
    for doc in docs:
        remote = inventory.pop(doc.external_id, [])
        confirmed = recovered.pop(doc.external_id, [])
        failed = sync_article(
            session, run, doc, settings.articles, store, remote, confirmed
        )
        errors += failed
        if failed:
            deferred.update(item.name for item in remote)
    for external_id, confirmed in recovered.items():
        confirm_uploads(session, run, confirmed, 0, f"Article {external_id}")
    if recovered:
        session.commit()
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
                queue_markdown_delete(session, outdated)
                session.delete(outdated)
        session.commit()
        failures, _ = cleanup_documents(session, store, deferred)
        errors += failures
        errors += cleanup_markdown(session, settings.articles)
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
        if run.log_output:
            details.append(run.log_output.rstrip())
        details.extend([summary(run), f"Files embedded: {run.uploaded_count}"])
        if run.error_message:
            details.append(run.error_message)
        run.log_output = redact("\n".join(details))
        session.commit()
        print(run.log_output, flush=True)
        return run.status == "success"


def record_markdown_write(session: Session, doc: Document) -> PendingMarkdownWrite:
    intent = PendingMarkdownWrite(slug=doc.slug, content_hash=doc.content_hash)
    session.add(intent)
    session.commit()
    return intent


def prepare_article(session: Session, directory: Path, doc: Document, started_at):
    row = session.exec(
        select(Article).where(Article.external_id == doc.external_id)
    ).one_or_none()
    if row and row.remote_file_id and row.content_hash != doc.content_hash:
        doc.write(directory)
        session.merge(
            PendingMarkdownDelete(slug=doc.slug, content_hash=doc.content_hash)
        )
        if row.slug != doc.slug:
            # A prior draft may have overwritten the still-published filename.
            draft = session.get(PendingMarkdownDelete, row.slug)
            if draft:
                if matches_markdown(directory, draft):
                    original = Document.model_validate(row, from_attributes=True)
                    restoration = record_markdown_write(session, original)
                    original.write(directory)
                    session.delete(restoration)
                session.delete(draft)
        return
    publish_markdown(session, doc, directory)
    if not row:
        session.add(Article(**doc.model_dump(), created_at=started_at))
    elif not row.remote_file_id:
        update_article(session, row, doc)


def prepare(engine: Engine, settings: Settings):
    with lock(engine, settings, SYNC_LOCK_ID), Session(engine) as session:
        recover_markdown_writes(session, settings.articles)
        started_at = now()
        docs = discover(session, settings)
        try:
            for doc in docs:
                intent = record_markdown_write(session, doc)
                prepare_article(session, settings.articles, doc, started_at)
                session.delete(intent)
                session.commit()
        finally:
            session.rollback()
            failures = cleanup_markdown(
                session, settings.articles, {doc.slug for doc in docs}
            )
        if failures:
            raise OSError("Could not remove superseded Markdown files")
        print(f"Prepared {len(docs)} Markdown articles")
