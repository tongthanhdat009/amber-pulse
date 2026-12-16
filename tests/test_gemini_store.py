from types import SimpleNamespace
from unittest.mock import Mock

from app.db.models import Article
from app.db.seed import config_row
from app.services.assistant import answer
from app.services.cleaner import clean
from app.services.gemini_store import Store, chunk_estimate
from google.genai import types
from sqlmodel import Session


def test_store_and_citations(engine, tmp_path):
    client = Mock()
    stores = client.file_search_stores
    stores.list.return_value = []
    stores.create.return_value.name = "fileSearchStores/kb"
    stores.upload_to_file_search_store.return_value = (
        types.UploadToFileSearchStoreOperation(
            done=True,
            response=types.UploadToFileSearchStoreResponse(document_name="sample"),
        )
    )
    doc = clean(
        {
            "id": 2,
            "html_url": "https://support.optisigns.com/help",
            "title": "Test",
            "body": "HTML",
        }
    )
    with Session(engine) as session:
        config = config_row(session)
        store = Store(client, config)
        name = store.upload(doc, doc.write(tmp_path))
        assert name == "fileSearchStores/kb/documents/sample"
        args = stores.upload_to_file_search_store.call_args.kwargs["config"]
        parsed = types.UploadToFileSearchStoreConfig(**args)
        assert parsed.chunking_config.white_space_config.max_overlap_tokens == 60
        assert len(parsed.custom_metadata) == 5
        store.delete(name)
        stores.documents.delete.assert_called_once_with(
            name=name, config={"force": True}
        )
        session.add(
            Article(**doc.model_dump(), sync_status="synced", remote_file_id=name)
        )
        config.file_search_store_name = store.name
        session.commit()
        ref = SimpleNamespace(
            type="file_citation", custom_metadata={}, file_name=doc.slug + ".md"
        )
        part = SimpleNamespace(
            type="text", text="Answer\nArticle URL: https://evil.com", annotations=[ref]
        )
        client.interactions.create.return_value.steps = [
            SimpleNamespace(type="model_output", content=[part])
        ]
        result = answer(client, session, config, "test", [])
        assert result["content_markdown"] == "Answer\n\nArticle URL: " + doc.source_url
        assert client.interactions.create.call_args.kwargs["store"] is False

        # Gemini may give only an inline Markdown link, without annotations.
        part.annotations = []
        part.text = (
            f"See [the guide]({doc.source_url}) or [this section]({doc.source_url}#steps). "
            "Ignore https://support.optisigns.com/not-indexed."
        )
        result = answer(client, session, config, "test", [])
        assert result["citations"] == [
            {"url": doc.source_url, "slug": doc.slug, "title": doc.title}
        ]
        assert result["content_markdown"].count("Article URL:") == 1

        part.text = f"Source: {doc.source_url}#steps."
        assert (
            answer(client, session, config, "test", [])["citations"]
            == result["citations"]
        )
        config.file_search_store_name = "fileSearchStores/other"
        assert answer(client, session, config, "test", [])["citations"] == []


def test_estimate():
    assert [chunk_estimate("w " * i) for i in (0, 1, 400, 401, 740, 741)] == [
        0,
        1,
        1,
        2,
        2,
        3,
    ]
