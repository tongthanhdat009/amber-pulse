from unittest.mock import Mock

import pytest
from app.api.routes.chat import Limits
from app.db.models import Article, PendingDocumentDelete, SyncRun, SyncRunItem
from app.services.cleaner import clean
from app.services.sync_pipeline import apply_delta, reserve
from fastapi import HTTPException
from google.genai import types
from sqlmodel import Session, select


def test_orphans_removed_only_on_full_scan(engine, settings):
    docs = [
        clean(
            {
                "id": n,
                "title": f"Guide {n}",
                "html_url": f"https://optisigns.com/{n}",
                "body": "body",
            }
        )
        for n in range(1, 31)
    ]
    store = Mock()
    store.name = "fileSearchStores/test"
    prefix = store.name + "/documents/"
    store.chunks.side_effect = lambda md: [md]
    store.upload.side_effect = lambda doc, path: prefix + str(doc.external_id)
    orphan = types.Document(name=prefix + "obsolete", state="STATE_ACTIVE")
    with Session(engine, expire_on_commit=False) as session:
        run = SyncRun(trigger_type="manual")
        session.add(run)
        session.commit()
        store.inventory.return_value = {70: [orphan]}
        assert apply_delta(session, run, settings, docs, store) == 0
        assert run.uploaded_count == 30
        store.delete.assert_not_called()
        store.inventory.return_value = {
            doc.external_id: [
                types.Document(
                    name=prefix + str(doc.external_id),
                    state="STATE_ACTIVE",
                    custom_metadata=[
                        {"key": "content_hash", "string_value": doc.content_hash}
                    ],
                )
            ]
            for doc in docs
        }
        previous = types.Document(name=prefix + "previous", state="STATE_ACTIVE")
        store.inventory.return_value[70] = [orphan, previous]
        settings.max_articles = 0
        obsolete = Article(
            **docs[0].model_dump(exclude={"external_id", "slug"}),
            external_id=70,
            slug="70-obsolete",
            remote_file_id=orphan.name,
            sync_status="synced",
        )
        session.add(obsolete)
        session.add(PendingDocumentDelete(name=previous.name))
        session.commit()
        inventory = store.inventory.return_value.copy()
        store.delete.side_effect = TimeoutError()
        assert apply_delta(session, run, settings, docs, store) == 1
        assert session.exec(select(Article).where(Article.external_id == 70)).one()
        store.delete.assert_called_once_with(prefix + "previous")

        store.inventory.return_value = inventory
        store.delete.side_effect = None
        assert apply_delta(session, run, settings, docs, store) == 0
        assert (
            session.exec(select(Article).where(Article.external_id == 70)).first()
            is None
        )
        assert [c.args[0] for c in store.delete.call_args_list] == [
            prefix + "previous",
            prefix + "previous",
            orphan.name,
        ]
        assert store.upload.call_count == 30 and run.skipped_count == 60
        assert session.exec(select(PendingDocumentDelete)).all() == []


def test_failed_first_upload_and_interrupted_run(settings, engine):
    doc = clean(
        {
            "id": 10,
            "title": "First",
            "body": "text",
            "html_url": "https://optisigns.com/10",
        }
    )
    store = Mock()
    store.name = "fileSearchStores/test"
    store.chunks.side_effect = lambda md: [md]
    store.inventory.return_value = {}
    store.upload.side_effect = TimeoutError()
    run_id, lease = reserve(engine, settings, "cli")
    with lease, Session(engine) as session:
        assert (
            apply_delta(session, session.get(SyncRun, run_id), settings, [doc], store)
            == 1
        )
        row = session.exec(select(Article)).one()
        assert (
            row.sync_status == "failed"
            and not row.remote_file_id
            and not row.content_hash
        )
        assert session.exec(select(SyncRunItem)).one().action == "failed"
    _, lease = reserve(engine, settings, "cron")
    with lease, Session(engine) as session:
        assert session.get(SyncRun, run_id).status == "failed"


def test_global_limit():
    limits = Limits()
    for i in range(200):
        limits.check(str(i))
    with pytest.raises(HTTPException) as result:
        limits.check("another")
    assert result.value.status_code == 429
