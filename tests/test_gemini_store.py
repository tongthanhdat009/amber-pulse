from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from app.db.models import Article, AssistantConfig
from app.db.seed import chat_ready, config_row, initialize
from app.services.assistant import Source, Sources, answer, finalize_answer
from app.services.cleaner import clean
from app.services.gemini_store import Store, split_markdown
from google.genai import types
from pydantic import SecretStr
from sqlmodel import Session


def test_fresh_database_creates_its_own_store(engine):
    client = Mock()
    stores = client.file_search_stores
    stores.list.return_value = [
        SimpleNamespace(display_name="optibot-kb-store", name="fileSearchStores/other")
    ]
    stores.create.return_value.name = "fileSearchStores/new"
    with Session(engine) as session:
        assert Store(client, config_row(session)).name == "fileSearchStores/new"


def test_inventory_only_returns_owned_articles():
    name = "fileSearchStores/kb"
    client = Mock()
    config = AssistantConfig(model_name="test", file_search_store_name=name)
    store = Store(client, config)

    def document(suffix, **extra):
        fields = {
            "external_id": "42",
            "content_hash": "a" * 64,
            "source_url": "https://optisigns.com/help",
            **extra,
        }
        return types.Document(
            name=f"{name}/documents/{suffix}",
            custom_metadata=[
                {"key": key, "string_value": value} for key, value in fields.items()
            ],
        )

    legacy = document("legacy")
    owned = document("managed", optibot_store=name)
    other = document("other", optibot_store="fileSearchStores/other")
    wrong_parent = document("wrong", optibot_store=name)
    wrong_parent.name = "fileSearchStores/other/documents/wrong"
    client.file_search_stores.documents.list.return_value = [
        legacy,
        owned,
        other,
        wrong_parent,
        document("legacy-copy"),
        document("bad-id", optibot_store=name, external_id="0"),
        document("bad-hash", optibot_store=name, content_hash="bad"),
        document("bad-source", optibot_store=name, source_url="https://example.com"),
    ]
    assert store.inventory({legacy.name, other.name, wrong_parent.name}) == {
        42: [legacy, owned]
    }
    assert store.inventory(set()) == {42: [owned]}


@pytest.mark.parametrize("other_store", ["kb-a", "kb_A"])
def test_store_name_is_literal_in_chat_queries(engine, settings, other_store):
    settings.api_key = SecretStr("offline")
    doc = clean(
        {
            "id": 3,
            "html_url": "https://optisigns.com/help",
            "title": "Help",
            "body": "Instructions",
        }
    )
    with Session(engine) as session:
        config = config_row(session)
        config.file_search_store_name = "fileSearchStores/kb_a"
        row = Article(
            **doc.model_dump(),
            sync_status="synced",
            remote_file_id=f"fileSearchStores/{other_store}/documents/help",
        )
        session.add(row)
        sources = Sources(
            [Source(doc.slug + ".md", {"content_hash": doc.content_hash}, None)]
        )
        assert not chat_ready(session, settings, config)
        assert finalize_answer(session, config, "Help", sources)["citations"] == []
        row.remote_file_id = "fileSearchStores/kb_a/documents/help"
        assert chat_ready(session, settings, config)
        assert finalize_answer(session, config, "Help", sources)["citations"]


def test_store_and_citations(engine, tmp_path):
    client = Mock()
    stores = client.file_search_stores
    stores.list.return_value = []
    stores.create.return_value.name = "fileSearchStores/kb"
    stores.documents.get.return_value = types.Document(
        name="fileSearchStores/kb/documents/sample", state="STATE_ACTIVE"
    )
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
        assert parsed.chunking_config.white_space_config.max_overlap_tokens == 0
        assert {field.key: field.string_value for field in parsed.custom_metadata} == {
            "source_url": doc.source_url,
            "slug": doc.slug,
            "title": doc.title,
            "external_id": "2",
            "content_hash": doc.content_hash,
            "optibot_store": store.name,
        }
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
            type="file_citation",
            custom_metadata={"content_hash": doc.content_hash},
            file_name=doc.slug + ".md",
        )
        part = SimpleNamespace(
            type="text", text="Answer\nArticle URL: https://evil.com", annotations=[ref]
        )
        client.interactions.create.return_value.status = "completed"
        client.interactions.create.return_value.steps = [
            SimpleNamespace(type="model_output", content=[part])
        ]
        result = answer(client, session, config, "test", [])
        assert result["content_markdown"] == "Answer\n\nArticle URL: " + doc.source_url
        assert client.interactions.create.call_args.kwargs["store"] is False

        part.text = (
            f"See [the guide]({doc.source_url}) or [this section]({doc.source_url}#steps). "
            "Ignore https://support.optisigns.com/not-indexed."
        )
        result = answer(client, session, config, "test", [])
        assert result["citations"] == [
            {"url": doc.source_url, "slug": doc.slug, "title": doc.title}
        ]
        assert result["content_markdown"].count("Article URL:") == 1
        assert "not-indexed" not in result["content_markdown"]

        part.annotations = []
        part.text = f"Source: {doc.source_url}#steps."
        assert answer(client, session, config, "test", [])["citations"] == []
        part.annotations = [ref]
        config.file_search_store_name = "fileSearchStores/other"
        assert answer(client, session, config, "test", [])["citations"] == []


def test_pending_upload_that_fails_is_not_reported_as_indexed(tmp_path, monkeypatch):
    monkeypatch.setattr("app.services.gemini_store.time.sleep", lambda _: None)
    client = Mock()
    stores = client.file_search_stores
    config = AssistantConfig(
        model_name="test", file_search_store_name="fileSearchStores/kb"
    )
    store = Store(client, config)
    name = store.name + "/documents/example"
    stores.upload_to_file_search_store.return_value = (
        types.UploadToFileSearchStoreOperation(
            done=True,
            response=types.UploadToFileSearchStoreResponse(document_name=name),
        )
    )
    stores.documents.get.side_effect = [
        types.Document(name=name, state="STATE_PENDING"),
        types.Document(name=name, state="STATE_FAILED"),
    ]
    article = clean(
        {
            "id": 1,
            "title": "Example",
            "body": "sample",
            "html_url": "https://optisigns.com/help",
        }
    )
    with pytest.raises(RuntimeError):
        store.upload(article, article.write(tmp_path))


def test_split_markdown():
    words = [str(i) for i in range(741)]
    chunks = split_markdown(" ".join(words))
    assert [chunk.split() for chunk in chunks] == [
        words[:400],
        words[340:740],
        words[680:],
    ]
    assert split_markdown(" \n\t") == []
    assert split_markdown("") == []
    assert split_markdown("one") == ["one"]
    assert len(split_markdown("w " * 740)) == 2


def test_split_preserves_markdown():
    md = "  # Title\n\n- one\t two  \n    three\n"
    assert split_markdown(md, 4, 1) == [
        "  # Title\n\n- one\t ",
        "one\t two  \n    three\n",
    ]
    assert "".join(split_markdown(md, 2, 0)) == md


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (2, -1), (2, 2), (2, 3)])
def test_invalid_split_window(size, overlap):
    with pytest.raises(ValueError):
        split_markdown("one two", size, overlap)


def test_chunks_use_saved_upload_window_after_restart(engine, settings):
    with Session(engine) as session:
        config = config_row(session)
        config.file_search_store_name = "fileSearchStores/kb"
        config.max_tokens_per_chunk = 100
        config.max_overlap_tokens = 20
        session.commit()
    initialize(engine, settings)
    with Session(engine) as session:
        store = Store(Mock(), config_row(session))
        assert [len(store.chunks("w " * i)) for i in (100, 101, 180, 181)] == [
            1,
            2,
            2,
            3,
        ]


def test_invalid_chunk_window_fails_before_creating_store():
    client = Mock()
    client.file_search_stores.list.return_value = []
    config = AssistantConfig(
        model_name="test", max_tokens_per_chunk=100, max_overlap_tokens=100
    )
    with pytest.raises(ValueError):
        Store(client, config)
    client.file_search_stores.create.assert_not_called()
