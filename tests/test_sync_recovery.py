from pathlib import Path
from unittest.mock import Mock

import pytest
from app.db.models import (
    Article,
    ArticleChunk,
    AssistantConfig,
    PendingMarkdownDelete,
    PendingMarkdownWrite,
    SyncRun,
    SyncRunItem,
)
from app.services.cleaner import clean
from app.services.gemini_store import Store
from app.services.sync_pipeline import apply_delta, prepare
from google.genai import types
from sqlalchemy.exc import OperationalError
from sqlmodel import Session, select


def guide(number, body="Help", title="Guide"):
    return clean(
        {
            "id": number,
            "title": title,
            "body": body,
            "html_url": f"https://optisigns.com/{number}",
        }
    )


def sync(engine, settings, docs, store, expected_errors=0):
    with Session(engine, expire_on_commit=False) as db:
        run = SyncRun(trigger_type="cli")
        db.add(run)
        db.commit()
        assert apply_delta(db, run, settings, docs, store) == expected_errors
        return run


@pytest.mark.parametrize(
    ("body", "expected", "interrupted"), [("Short", 1, 1), ("word " * 760, 3, 2)]
)
def test_confirm_timed_out_chunk_once_across_worker_restarts(
    settings, engine, body, expected, interrupted
):
    doc = guide(42, body)
    client = Mock()
    config = AssistantConfig(
        model_name="test", file_search_store_name="fileSearchStores/test"
    )
    store = Store(client, config)
    remote = []
    store.stores.documents.list.return_value = remote

    def upload(**kwargs):
        name = f"{store.name}/documents/{len(remote) + 1}"
        remote.append(
            types.Document(
                name=name,
                state="STATE_PENDING",
                custom_metadata=kwargs["config"]["custom_metadata"],
            )
        )
        if len(remote) == interrupted:
            raise TimeoutError()
        remote[-1].state = "STATE_ACTIVE"
        return types.UploadToFileSearchStoreOperation(
            done=True,
            response=types.UploadToFileSearchStoreResponse(document_name=name),
        )

    store.stores.upload_to_file_search_store.side_effect = upload
    store.stores.documents.get.side_effect = lambda name: next(
        d for d in remote if d.name == name
    )
    first = sync(engine, settings, [doc], store, 1)
    assert first.chunks_embedded == interrupted - 1
    waiting = sync(engine, settings, [doc], Store(client, config), 1)
    assert waiting.chunks_embedded == 0
    with Session(engine) as db:
        assert db.exec(select(ArticleChunk)).all() == []
    remote[-1].state = "STATE_ACTIVE"
    recovered = sync(engine, settings, [doc], Store(client, config))
    assert recovered.chunks_embedded == expected - first.chunks_embedded
    assert recovered.uploaded_count == int(expected > interrupted)
    assert "recovered 1" in recovered.log_output
    assert recovered.added_count == 1
    with Session(engine) as db:
        item = db.exec(
            select(SyncRunItem).where(SyncRunItem.sync_run_id == recovered.id)
        ).one()
        assert "recovered 1" in item.detail
        assert set(db.exec(select(ArticleChunk.name))) == {d.name for d in remote}
    skipped = sync(engine, settings, [doc], Store(client, config))
    assert skipped.skipped_count == 1
    assert skipped.chunks_embedded == skipped.uploaded_count == 0
    assert len(remote) == expected


@pytest.mark.parametrize("pending_on_change", [False, True])
def test_late_upload_counted_once_after_article_changes(
    engine, settings, pending_on_change
):
    first, revised = guide(42, "A"), guide(42, "B")
    store = Mock()
    store.name = "fileSearchStores/test"
    store.chunks.side_effect = lambda md: [md]
    remote = []
    store.inventory.side_effect = lambda known: {42: remote}

    def upload(doc, path):
        item = types.Document(
            name=f"{store.name}/documents/{len(remote)}",
            state="STATE_ACTIVE",
            custom_metadata=[{"key": "content_hash", "string_value": doc.content_hash}],
        )
        remote.append(item)
        if doc == first:
            item.state = "STATE_PENDING"
            raise TimeoutError()
        return item.name

    store.upload.side_effect = upload
    assert sync(engine, settings, [first], store, 1).chunks_embedded == 0
    old = remote[0]
    if not pending_on_change:
        old.state = "STATE_ACTIVE"
    changed = sync(engine, settings, [revised], store)
    assert changed.uploaded_count == 1
    assert changed.chunks_embedded == (1 if pending_on_change else 2)
    if pending_on_change:
        store.delete.assert_not_called()
        old.state = "STATE_ACTIVE"
        changed = sync(engine, settings, [revised], store)
        assert changed.chunks_embedded == 1
        assert changed.uploaded_count == 0
        assert changed.skipped_count == 1
    assert "recovered 1" in changed.log_output
    store.delete.assert_called_once_with(old.name)
    with Session(engine) as db:
        assert db.exec(select(ArticleChunk.name)).one() == remote[1].name
    remote.remove(old)
    again = sync(engine, settings, [revised], store)
    assert again.chunks_embedded == again.uploaded_count == 0
    assert again.skipped_count == 1
    assert store.upload.call_count == 2


def test_removed_article_reconciles_only_matching_active_parts(engine, settings):
    doc = guide(42)
    store = Mock()
    store.name = "fileSearchStores/test"
    store.window_id = "400:60"
    store.inventory.return_value = {}
    store.chunks.return_value = ["one", "two"]
    store.upload.side_effect = TimeoutError()
    assert sync(engine, settings, [doc], store, 1).chunks_embedded == 0

    def part(name, index="1", window="400:60"):
        return types.Document(
            name=f"{store.name}/documents/{name}",
            state="STATE_ACTIVE",
            custom_metadata=[
                {"key": "content_hash", "string_value": doc.content_hash},
                {"key": "window", "string_value": window},
                {"key": "part", "string_value": index},
            ],
        )

    late = part("late")
    late.state = "STATE_PENDING"
    remote = [late, part("other-part", "2"), part("other-window", window="300:30")]
    store.inventory.side_effect = lambda known: {42: remote}
    assert sync(engine, settings, [], store).chunks_embedded == 0
    settings.max_articles = 0
    store.chunks.side_effect = lambda md: [md]
    store.upload.side_effect = lambda doc, path: f"{store.name}/documents/{doc.slug}"
    remaining = [guide(i) for i in range(1, 31)]
    assert sync(engine, settings, remaining, store).chunks_embedded == 30
    assert {call.args[0] for call in store.delete.call_args_list} == {
        remote[1].name,
        remote[2].name,
    }
    late.state = "STATE_ACTIVE"
    remote[:] = [late, part("duplicate")]
    recovered = sync(engine, settings, [], store)
    assert recovered.chunks_embedded == 1
    assert recovered.uploaded_count == 0
    assert sync(engine, settings, [], store).chunks_embedded == 0


def test_unrelated_active_documents_are_not_counted_as_recoveries(engine, settings):
    doc = guide(42)
    store = Mock()
    store.name = "fileSearchStores/initial"
    store.inventory.return_value = {}
    store.chunks.side_effect = lambda md: [md]
    store.upload.side_effect = TimeoutError()
    sync(engine, settings, [doc], store, 1)
    store.name = "fileSearchStores/other"
    existing = types.Document(
        name=store.name + "/documents/existing",
        state="STATE_ACTIVE",
        custom_metadata=[{"key": "content_hash", "string_value": doc.content_hash}],
    )
    store.inventory.return_value = {42: [existing]}
    imported = sync(engine, settings, [doc], store)
    assert imported.added_count == 1
    assert imported.chunks_embedded == imported.uploaded_count == 0
    store.name = "fileSearchStores/initial"
    existing.name = store.name + "/documents/recovered"
    store.inventory.return_value = {42: [existing]}
    recovered = sync(engine, settings, [doc], store)
    assert recovered.updated_count == recovered.chunks_embedded == 1
    assert recovered.uploaded_count == 0
    assert store.upload.call_count == 1


def test_full_scan_retries_markdown_cleanup_and_preserves_edits(
    engine, settings, monkeypatch
):
    docs = [guide(i) for i in range(1, 33)]
    store = Mock()
    store.name = "fileSearchStores/test"
    store.chunks.side_effect = lambda md: [md]
    store.inventory.side_effect = lambda known: {}
    store.upload.side_effect = lambda doc, path: (
        f"{store.name}/documents/{doc.external_id}"
    )
    sync(engine, settings, docs, store)
    stale = settings.articles / f"{docs[-1].slug}.md"
    edited = settings.articles / f"{docs[-2].slug}.md"
    edited.write_text("local edits")
    remaining = docs[:-2]
    sync(engine, settings, remaining, store)
    assert stale.exists()
    settings.max_articles = 0
    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", Mock(side_effect=PermissionError()))
        sync(engine, settings, remaining, store, 1)
    assert stale.exists()
    with Session(engine) as db:
        assert len(db.exec(select(Article)).all()) == 30
    sync(engine, settings, remaining, store)
    assert not stale.exists()
    assert edited.read_text() == "local edits"


@pytest.mark.parametrize(
    "published,edited", [(False, False), (True, False), (True, True)]
)
def test_prepare_recovers_renames_after_repeated_interruptions(
    engine, settings, monkeypatch, published, edited
):
    original = guide(1, title="Published")
    if published:
        original.write(settings.articles)
        with Session(engine) as db:
            db.add(
                Article(
                    **original.model_dump(),
                    remote_file_id="remote",
                    sync_status="synced",
                )
            )
            db.commit()

    blocked = settings.articles / "2-guide.md"
    blocked.mkdir(parents=True)
    renamed = guide(1, title="Renamed")
    first, revised = guide(1, "First"), guide(1, "Revised")
    batches = iter([[doc, guide(2)] for doc in (first, revised, renamed)])
    monkeypatch.setattr("app.services.sync_pipeline.discover", lambda *_: next(batches))
    stale = settings.articles / "1-guide.md"
    for doc in (first, revised):
        with pytest.raises(OSError):
            prepare(engine, settings)
        assert stale.read_bytes() == doc.markdown_content.encode()

    blocked.rmdir()
    if edited:
        stale.write_text("local edits")
    prepare(engine, settings)
    if edited:
        assert stale.read_text() == "local edits"
    else:
        assert not stale.exists()
    assert (
        settings.articles / "1-renamed.md"
    ).read_bytes() == renamed.markdown_content.encode()
    with Session(engine) as db:
        row = db.exec(select(Article).where(Article.external_id == 1)).one()
        if published:
            assert row.remote_file_id == "remote"
            assert row.content_hash == original.content_hash
        else:
            assert row.content_hash == renamed.content_hash


def test_prepare_failed_replace_preserves_previous_markdown(
    engine, settings, monkeypatch
):
    previous = guide(1)
    path = previous.write(settings.articles)
    monkeypatch.setattr(
        "app.services.sync_pipeline.discover", lambda *_: [guide(1, "New")]
    )
    monkeypatch.setattr(Path, "replace", Mock(side_effect=PermissionError()))
    with pytest.raises(PermissionError):
        prepare(engine, settings)
    assert path.read_bytes() == previous.markdown_content.encode()
    assert list(settings.articles.iterdir()) == [path]


def test_prepare_retires_completed_rename_even_if_next_write_fails(
    engine, settings, monkeypatch
):
    old = guide(1)
    renamed = guide(1, title="Renamed")
    batches = iter([[old], [renamed, guide(2)]])
    monkeypatch.setattr("app.services.sync_pipeline.discover", lambda *_: next(batches))
    prepare(engine, settings)
    (settings.articles / "2-guide.md").mkdir()
    with pytest.raises(OSError):
        prepare(engine, settings)
    assert not (settings.articles / "1-guide.md").exists()
    assert (settings.articles / "1-renamed.md").is_file()
    assert not list(settings.articles.glob("*.tmp"))


@pytest.mark.parametrize("edited", [False, True])
def test_sync_after_interrupted_restoration(engine, settings, monkeypatch, edited):
    original = guide(1, "Published")
    renamed = guide(1, title="Renamed")
    original_path = original.write(settings.articles)
    with Session(engine) as db:
        db.add(
            Article(
                **original.model_dump(), remote_file_id="remote", sync_status="synced"
            )
        )
        db.commit()
    batches = iter([[guide(1, "Draft")], [renamed]])
    monkeypatch.setattr("app.services.sync_pipeline.discover", lambda *_: next(batches))
    prepare(engine, settings)
    replace = Path.replace

    def interrupt(path, target):
        replace(path, target)
        if target == original_path:
            raise RuntimeError("restoration interrupted")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        with pytest.raises(RuntimeError, match="restoration interrupted"):
            prepare(engine, settings)
    assert original_path.read_bytes() == original.markdown_content.encode()
    if edited:
        original_path.write_text("local edit")
    store = Mock()
    store.name = "fileSearchStores/test"
    store.chunks.side_effect = lambda md: [md]
    store.inventory.return_value = {}
    store.upload.return_value = f"{store.name}/documents/renamed"
    sync(engine, settings, [renamed], store)
    assert (settings.articles / "1-renamed.md").is_file()
    if edited:
        assert original_path.read_text() == "local edit"
    else:
        assert not original_path.exists()
    with Session(engine) as db:
        assert not db.exec(select(PendingMarkdownWrite)).all()
        assert not db.exec(select(PendingMarkdownDelete)).all()
    assert not list(settings.articles.glob("*.tmp"))


def test_prepare_locked_database_never_writes_untracked_file(
    engine, settings, monkeypatch
):
    batches = iter([[guide(1)], [guide(1, title="Renamed")]])
    monkeypatch.setattr("app.services.sync_pipeline.discover", lambda *_: next(batches))
    with engine.connect() as blocker:
        blocker.exec_driver_sql("BEGIN IMMEDIATE")
        with engine.connect() as worker:
            worker.exec_driver_sql("PRAGMA busy_timeout=50")
        with pytest.raises(OperationalError, match="database is locked"):
            prepare(engine, settings)
    assert not (settings.articles / "1-guide.md").exists()
    prepare(engine, settings)
    assert [p.name for p in settings.articles.glob("*.md")] == ["1-renamed.md"]


@pytest.mark.parametrize("edited", [False, True])
@pytest.mark.parametrize("resume", ["prepare", "sync"])
@pytest.mark.parametrize("published", [False, True])
def test_prepare_tracks_replace_before_db_commit(
    engine, settings, monkeypatch, edited, resume, published
):
    original = guide(1, "Published version")
    if published:
        original.write(settings.articles)
        with Session(engine) as db:
            db.add(
                Article(
                    **original.model_dump(),
                    remote_file_id="remote",
                    sync_status="synced",
                )
            )
            db.commit()
    batches = iter([[guide(1)], [guide(1, title="Renamed")]])
    monkeypatch.setattr("app.services.sync_pipeline.discover", lambda *_: next(batches))
    replace = Path.replace

    def interrupt(path, target):
        replace(path, target)
        raise RuntimeError("interrupted after replace")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "replace", interrupt)
        with pytest.raises(RuntimeError, match="interrupted after replace"):
            prepare(engine, settings)
    old = settings.articles / "1-guide.md"
    assert old.read_bytes() == guide(1).markdown_content.encode()
    if edited:
        old.write_text("local edit")
    if resume == "prepare":
        prepare(engine, settings)
    else:
        store = Mock()
        store.name = "fileSearchStores/test"
        store.chunks.side_effect = lambda md: [md]
        store.inventory.return_value = {}
        store.upload.return_value = f"{store.name}/documents/renamed"
        sync(engine, settings, next(batches), store)
    with Session(engine) as db:
        assert not db.exec(select(PendingMarkdownWrite)).all()
        staged = db.exec(select(PendingMarkdownDelete.slug)).all()
        assert staged == (["1-renamed"] if published and resume == "prepare" else [])
    if edited:
        assert old.read_text() == "local edit"
    elif published and resume == "prepare":
        assert old.read_bytes() == original.markdown_content.encode()
    else:
        assert not old.exists()
    assert (settings.articles / "1-renamed.md").is_file()
