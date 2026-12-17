from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock

import pytest
from app.db.models import (
    Article,
    ArticleChunk,
    AssistantConfig,
    PendingDocumentDelete,
    SyncRun,
    SyncRunItem,
)
from app.services.cleaner import clean
from app.services.gemini_store import Store
from app.services.scraper import FIRST, YOUTUBE_ID
from app.services.sync_pipeline import apply_delta, discover, prepare
from google.genai import errors, types
from sqlmodel import Session, select


def test_discovery_covers_start_second_of_last_successful_sync(
    engine, settings, respx_mock
):
    def article(key):
        return {
            "id": key,
            "title": f"Article {key}",
            "body": "Some text",
            "html_url": f"https://support.optisigns.com/hc/en-us/articles/{key}",
        }

    known = [article(YOUTUBE_ID), *(article(i) for i in range(1, 30))]
    same_second = dict(article(31), updated_at="2026-01-01T00:00:00Z")
    next_day = dict(article(32), created_at="2026-01-02T00:00:00Z")
    older = dict(article(33), updated_at="2025-12-31T23:59:59Z")
    respx_mock.get(FIRST).respond(
        json={"articles": [next_day, same_second, older, *known], "next_page": None}
    )
    with Session(engine) as session:
        session.add_all(Article(**clean(item).model_dump()) for item in known)
        for day, trigger, status in [
            (1, "cli", "success"),
            (3, "cron", "failed"),
            (4, "demo", "success"),
        ]:
            session.add(
                SyncRun(
                    trigger_type=trigger,
                    status=status,
                    started_at=datetime(2026, 1, day, microsecond=500000, tzinfo=UTC),
                )
            )
        session.commit()
        settings.max_articles = 30
        docs = discover(session, settings)
        assert {d.external_id for d in docs} == {YOUTUBE_ID, *range(1, 30), 31, 32}


def test_swap_adopt_retry_and_skip(settings, engine):
    original = clean(
        {
            "id": 1234567890098,
            "html_url": "https://optisigns.com/abc",
            "title": "Help",
            "body": "first",
        }
    )
    revised = clean(
        {
            "id": original.external_id,
            "html_url": original.source_url,
            "title": original.title,
            "body": "second",
        }
    )
    store = Mock()
    store.name = "fileSearchStores/test"
    old_name = store.name + "/documents/old"
    new_name = store.name + "/documents/new"
    store.chunks.side_effect = lambda md: [md]
    store.inventory.return_value = {}
    store.upload.return_value = old_name
    old = types.Document(
        name=old_name,
        state="STATE_ACTIVE",
        custom_metadata=[
            {"key": "content_hash", "string_value": original.content_hash}
        ],
    )

    with Session(engine, expire_on_commit=False) as session:

        def sync(doc, remote):
            run = SyncRun(trigger_type="cli")
            session.add(run)
            session.commit()
            store.inventory.return_value = {doc.external_id: remote}
            failed = apply_delta(session, run, settings, [doc], store)
            return run, failed

        run, _ = sync(original, [])
        assert run.added_count == run.uploaded_count == 1
        assert run.chunks_embedded == 1
        run, _ = sync(original, [old])
        assert run.skipped_count == 1 and store.upload.call_count == 1
        store.upload.side_effect = RuntimeError("key=topsecret")
        run, failed = sync(revised, [old])
        assert failed and not store.delete.called
        row = session.exec(select(Article)).one()
        assert row.content_hash == original.content_hash and row.sync_status == "synced"
        assert row.remote_file_id == old_name
        assert (
            settings.articles / f"{original.slug}.md"
        ).read_bytes() == original.markdown_content.encode()
        assert (
            "topsecret"
            not in session.exec(
                select(SyncRunItem).where(SyncRunItem.action == "failed")
            )
            .one()
            .detail
        )
        store.upload.side_effect = None
        store.upload.return_value = new_name

        def after_commit(name):
            with Session(engine) as other:
                assert other.exec(select(Article)).one().remote_file_id == new_name

        store.delete.side_effect = after_commit
        run, _ = sync(revised, [old])
        assert run.updated_count == 1
        store.delete.assert_called_once_with(old_name)
        run, _ = sync(original, [old])
        assert run.uploaded_count == 0 and row.remote_file_id == old_name


@pytest.mark.parametrize("first_attempt", ["prepare", "failed"])
def test_changes_before_first_success_are_discovered(
    settings, engine, respx_mock, monkeypatch, first_attempt
):
    settings.max_articles = 30
    initial = [
        {
            "id": key,
            "title": f"Guide {key}",
            "body": "Steps",
            "html_url": f"https://support.optisigns.com/hc/en-us/articles/{key}",
        }
        for key in [YOUTUBE_ID, *range(1, 30)]
    ]
    listing = respx_mock.get(FIRST)
    listing.respond(json={"articles": initial, "next_page": None})
    start = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr("app.services.sync_pipeline.now", lambda: start)
    if first_attempt == "prepare":
        prepare(engine, settings)
    with Session(engine) as session:
        if first_attempt == "failed":
            session.add_all(Article(**clean(item).model_dump()) for item in initial)
            session.add(SyncRun(trigger_type="cron", status="failed", started_at=start))
        session.add(
            SyncRun(trigger_type="cli", started_at=datetime(2026, 1, 4, tzinfo=UTC))
        )
        session.commit()
        new = dict(initial[0], id=40, created_at="2026-01-03T00:00:00Z")
        listing.respond(json={"articles": [new, *initial], "next_page": None})
        docs = discover(session, settings)
        assert {doc.external_id for doc in docs} == {YOUTUBE_ID, *range(1, 30), 40}


@pytest.mark.parametrize("retry_result", [None, errors.ClientError(404, {})])
def test_retry_deletion_of_legacy_document_after_restart(
    settings, engine, retry_result
):
    parent = "fileSearchStores/kb_a"
    old_name = parent + "/documents/old"
    new_name = parent + "/documents/new"
    article = {
        "id": 101,
        "title": "Guide",
        "html_url": "https://optisigns.com/help",
        "body": "Old",
    }
    old = clean(article)
    new = clean(dict(article, title="Renamed guide", body="New"))
    old_path = old.write(settings.articles)
    client = Mock()
    documents = client.file_search_stores.documents
    documents.list.return_value = [
        types.Document(
            name=old_name,
            state="STATE_ACTIVE",
            custom_metadata=[
                {"key": "external_id", "string_value": "101"},
                {"key": "content_hash", "string_value": old.content_hash},
            ],
        )
    ]
    if retry_result is None:
        documents.get.return_value = documents.list.return_value.pop()
    documents.delete.side_effect = [TimeoutError(), retry_result]
    foreign = "fileSearchStores/kb_A/documents/foreign"
    config = AssistantConfig(model_name="test", file_search_store_name=parent)
    store = Store(client, config)
    store.upload = Mock(return_value=new_name)
    with Session(engine) as session:
        session.add(PendingDocumentDelete(name=foreign))
        session.add(
            Article(**old.model_dump(), sync_status="synced", remote_file_id=old_name)
        )
        run = SyncRun(trigger_type="cron")
        session.add(run)
        session.commit()
        assert apply_delta(session, run, settings, [new], store) == 1
        assert session.exec(select(Article)).one().remote_file_id == new_name
        assert session.get(PendingDocumentDelete, old_name)
        assert not old_path.exists()
        assert (settings.articles / f"{new.slug}.md").exists()
        session.add(PendingDocumentDelete(name=new_name))
        session.commit()

    documents.list.return_value.append(
        types.Document(
            name=new_name,
            state="STATE_ACTIVE",
            custom_metadata=[
                {"key": "external_id", "string_value": "101"},
                {"key": "content_hash", "string_value": new.content_hash},
                {"key": "source_url", "string_value": new.source_url},
                {"key": "optibot_store", "string_value": parent},
            ],
        )
    )
    for _ in range(2):
        with Session(engine) as session:
            run = SyncRun(trigger_type="cron")
            session.add(run)
            session.commit()
            assert (
                apply_delta(session, run, settings, [new], Store(client, config)) == 0
            )
            assert run.skipped_count == 1
            assert documents.delete.call_count == 2
            assert session.exec(select(PendingDocumentDelete.name)).all() == [foreign]
    assert all(
        call.kwargs["name"] == old_name for call in documents.delete.call_args_list
    )


def test_upload_is_counted_when_markdown_publish_fails(settings, engine):
    doc = clean(
        {
            "id": 55,
            "title": "Guide",
            "html_url": "https://optisigns.com/55",
            "body": "Text",
        }
    )
    settings.articles.write_text("file blocking the articles directory")
    store = Mock()
    store.name = "fileSearchStores/test"
    store.inventory.return_value = {}
    store.upload.return_value = "fileSearchStores/test/documents/new"
    store.chunks.return_value = ["one", "two", "three"]
    store.window_id = "400:60"
    with Session(engine) as session:
        run = SyncRun(trigger_type="cli")
        session.add(run)
        session.commit()
        assert apply_delta(session, run, settings, [doc], store) == 1
        assert run.uploaded_count == 1 and run.chunks_embedded == 3
        assert run.added_count == 0
        assert session.exec(select(SyncRunItem)).one().chunks_count == 3


def test_reverted_article_reuses_queued_legacy_version(settings, engine):
    parent = "fileSearchStores/test"
    source = {
        "id": 20,
        "title": "Guide",
        "html_url": "https://optisigns.com/20",
        "body": "A",
    }
    first = clean(source)
    second = clean(dict(source, body="B"))
    client = Mock()
    store = Store(
        client, AssistantConfig(model_name="test", file_search_store_name=parent)
    )
    documents = client.file_search_stores.documents

    def remote(doc, suffix, state):
        return types.Document(
            name=parent + "/documents/" + suffix,
            state=state,
            custom_metadata=[
                {"key": "external_id", "string_value": "20"},
                {"key": "content_hash", "string_value": doc.content_hash},
                {"key": "optibot_store", "string_value": parent},
                {"key": "source_url", "string_value": doc.source_url},
            ],
        )

    old = remote(first, "first", "STATE_ACTIVE")
    old.custom_metadata = old.custom_metadata[:2]
    newer = remote(second, "second", "STATE_PENDING")
    documents.list.return_value = [old, newer]
    store.upload = Mock(side_effect=RuntimeError("duplicate upload"))
    with Session(engine) as session:
        session.add(
            Article(**first.model_dump(), remote_file_id=old.name, sync_status="synced")
        )

        def sync(doc):
            run = SyncRun(trigger_type="cli")
            session.add(run)
            session.commit()
            return apply_delta(session, run, settings, [doc], store)

        assert sync(second) == 1
        documents.delete.assert_not_called()
        store.upload.assert_not_called()
        newer.state = "STATE_ACTIVE"
        documents.delete.side_effect = [TimeoutError(), None]
        assert sync(second) == 1
        assert session.exec(select(Article)).one().remote_file_id == newer.name
        assert sync(first) == 0
        assert session.exec(select(Article)).one().remote_file_id == old.name
        assert [call.kwargs["name"] for call in documents.delete.call_args_list] == [
            old.name,
            newer.name,
        ]
        store.upload.assert_not_called()


def test_prepare_retries_cleanup_after_rename(settings, engine, monkeypatch):
    source = {
        "id": 20,
        "title": "Guide",
        "html_url": "https://optisigns.com/20",
        "body": "A",
    }
    old = clean(source)
    renamed = clean(dict(source, title="New title"))
    batches = iter([[old], [renamed], [renamed]])
    monkeypatch.setattr(
        "app.services.sync_pipeline.discover", lambda *args: next(batches)
    )
    prepare(engine, settings)
    path = settings.articles / f"{old.slug}.md"
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", Mock(side_effect=PermissionError()))
        with pytest.raises(OSError):
            prepare(engine, settings)
    assert path.exists()
    prepare(engine, settings)
    assert not path.exists()
    assert (settings.articles / f"{renamed.slug}.md").exists()


@pytest.mark.parametrize(
    "title,republish",
    [("Original", False), ("Intermediate", False), ("Original", True)],
)
@pytest.mark.parametrize("remove", [False, True])
def test_prepare_tracks_staged_markdown_over_published_article(
    settings, engine, monkeypatch, title, republish, remove
):
    def article(n, heading, body):
        return clean(
            {
                "id": n,
                "title": heading,
                "html_url": f"https://optisigns.com/{n}",
                "body": body,
            }
        )

    old = article(31, "Original", "Published")
    staged = article(31, title, "Prepared")
    final = article(31, "Last", "Final")
    store = Mock(name="store")
    store.name = "fileSearchStores/test"
    store.chunks.side_effect = lambda md: [md]
    store.upload.side_effect = lambda doc, path: f"{store.name}/documents/{doc.slug}"
    store.inventory.return_value = {}

    def sync(docs):
        with Session(engine) as session:
            run = SyncRun(trigger_type="cli")
            session.add(run)
            session.commit()
            assert apply_delta(session, run, settings, docs, store) == 0

    sync([old])
    monkeypatch.setattr("app.services.sync_pipeline.discover", lambda *_: [staged])
    prepare(engine, settings)
    path = settings.articles / f"{staged.slug}.md"
    assert path.read_bytes() == staged.markdown_content.encode()
    with Session(engine) as session:
        assert session.exec(select(Article)).one().content_hash == old.content_hash
    if republish:
        current = article(31, "Original", "Republished")
        sync([current])
        assert path.read_bytes() == current.markdown_content.encode()
    settings.max_articles = 0
    live = [article(i, "Guide", "Help") for i in range(1, 31)] if remove else [final]
    sync(live)
    assert {p.stem for p in settings.articles.glob("*.md")} == {d.slug for d in live}


def test_cleanup_is_independent_for_successful_and_pending_articles(settings, engine):
    store = Mock()
    store.name = "fileSearchStores/kb"
    store.chunks.side_effect = lambda md: [md]
    prefix = store.name + "/documents/"
    source = {
        "id": 20,
        "title": "Guide",
        "html_url": "https://optisigns.com/20",
        "body": "New",
    }
    first = clean(source)
    second = clean(dict(source, id=21, html_url="https://optisigns.com/21"))

    def version(name, digest, state="STATE_ACTIVE"):
        return types.Document(
            name=prefix + name,
            state=state,
            custom_metadata=[{"key": "content_hash", "string_value": digest}],
        )

    store.inventory.return_value = {
        20: [version("previous", "a" * 64), version("current", first.content_hash)],
        21: [
            version("hold", "b" * 64),
            version("pending", second.content_hash, "STATE_PENDING"),
        ],
    }
    with Session(engine) as session:
        session.add(PendingDocumentDelete(name=prefix + "hold"))
        run = SyncRun(trigger_type="cli")
        session.add(run)
        session.commit()
        assert apply_delta(session, run, settings, [first, second], store) == 1
        store.delete.assert_called_once_with(prefix + "previous")
        assert session.exec(select(PendingDocumentDelete.name)).all() == [
            prefix + "hold"
        ]
        store.upload.assert_not_called()


def test_resume_split_migration_and_reuse_active_parts(settings, engine):
    doc = clean(
        {
            "id": 42,
            "title": "Guide",
            "body": "word " * 760,
            "html_url": "https://optisigns.com/42",
        }
    )
    parent = "fileSearchStores/test"
    store = Store(
        Mock(), AssistantConfig(model_name="test", file_search_store_name=parent)
    )
    prefix = parent + "/documents/"
    legacy = prefix + "old"
    remote = []

    def version(name, **extra):
        fields = {
            "content_hash": doc.content_hash,
            "external_id": "42",
            "optibot_store": parent,
            "source_url": doc.source_url,
            **extra,
        }
        return types.Document(
            name=name,
            state="STATE_ACTIVE",
            custom_metadata=[{"key": k, "string_value": v} for k, v in fields.items()],
        )

    remote.append(version(legacy))
    store.stores.documents.list.return_value = remote
    attempts = []

    def upload(article, path):
        part = str(int(path.stem.split(".part-")[1]))
        attempts.append(part)
        if len(attempts) == 2:
            raise TimeoutError()
        name = prefix + part
        remote.append(version(name, part=part, window=store.window_id))
        return name

    store.upload = upload
    with Session(engine) as db:
        db.add(Article(**doc.model_dump(), sync_status="synced", remote_file_id=legacy))
        db.commit()

    def sync(failures, uploaded):
        with Session(engine) as db:
            run = SyncRun(trigger_type="cli")
            db.add(run)
            db.commit()
            assert apply_delta(db, run, settings, [doc], store) == failures
            assert run.chunks_embedded == uploaded
            assert run.uploaded_count == int(uploaded > 0)
            return db.exec(select(Article)).one(), set(
                db.exec(select(ArticleChunk.name))
            )

    row, names = sync(1, 1)
    assert row.remote_file_id == legacy and row.sync_status == "synced" and not names
    store.stores.documents.delete.assert_not_called()
    row, names = sync(0, 2)
    assert row.chunk_count == 3 and names == {prefix + str(i) for i in range(1, 4)}
    store.stores.documents.delete.assert_called_once_with(
        name=legacy, config={"force": True}
    )
    remote.pop(0)
    with Session(engine) as db:
        for chunk in db.exec(select(ArticleChunk)):
            chunk.part = None
        db.commit()
    assert sync(0, 0)[1] == names
    with Session(engine) as db:
        assert {c.part: c.name for c in db.exec(select(ArticleChunk))} == {
            i: prefix + str(i) for i in range(1, 4)
        }
    assert attempts == ["1", "2", "2", "3"]
