from unittest.mock import Mock

from app.db.models import Article, SyncRun, SyncRunItem
from app.services.cleaner import clean
from app.services.sync_pipeline import apply_delta
from google.genai import types
from sqlmodel import Session, select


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
    store.inventory.return_value = {}
    store.upload.return_value = "old"
    old = types.Document(
        name="old",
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
        run, _ = sync(original, [old])
        assert run.skipped_count == 1 and store.upload.call_count == 1
        store.upload.side_effect = RuntimeError("key=topsecret")
        run, failed = sync(revised, [old])
        assert failed and not store.delete.called
        row = session.exec(select(Article)).one()
        assert row.content_hash == original.content_hash and row.sync_status == "failed"
        assert (
            "topsecret"
            not in session.exec(
                select(SyncRunItem).where(SyncRunItem.action == "failed")
            )
            .one()
            .detail
        )
        store.upload.side_effect = None
        store.upload.return_value = "new"

        def after_commit(name):
            with Session(engine) as other:
                assert other.exec(select(Article)).one().remote_file_id == "new"

        store.delete.side_effect = after_commit
        run, _ = sync(revised, [old])
        assert run.updated_count == 1
        store.delete.assert_called_once_with("old")
        run, _ = sync(original, [old])
        assert run.uploaded_count == 0 and row.remote_file_id == "old"
