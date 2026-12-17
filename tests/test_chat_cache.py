from concurrent.futures import ThreadPoolExecutor

import pytest
from app.db.models import Article, ArticleChunk
from app.db.seed import config_row
from app.services.assistant import Source, Sources, finalize_answer
from app.services.chat_cache import ChatCache
from google.genai.types import GenerateContentResponse
from sqlmodel import Session

STORE = "fileSearchStores/live"
DOCUMENT = STORE + "/documents/guide"
HISTORY = {"role": "model", "content": "Which screen?"}
QUESTION = {"role": "user", "content": "The first."}
TURNS = [HISTORY, QUESTION]
GREETING = {"content_markdown": "Hello!", "citations": []}


@pytest.fixture
def catalog(engine):
    with Session(engine) as session:
        config = config_row(session)
        config.file_search_store_name = STORE
        article = Article(
            external_id=123,
            slug="guide",
            title="1. *Pair* [a screen]",
            source_url="https://support.optisigns.com/guide",
            content_hash="a" * 64,
            markdown_content="Open Settings.",
            remote_file_id=DOCUMENT,
            sync_status="synced",
            chunk_count=1,
        )
        session.add(article)
        session.flush()
        chunk = ArticleChunk(name=DOCUMENT, article_id=article.id, part=1)
        session.add(chunk)
        session.commit()
        yield session, config, article, chunk


def test_cache_requires_exact_history_message_and_client(catalog):
    session, config, _, _ = catalog
    cache = ChatCache()
    key = cache.key(session, config, TURNS, "one")
    cache.put(key, GREETING)
    assert cache.get(cache.key(session, config, TURNS, "one")) == GREETING
    assert cache.get(cache.key(session, config, TURNS, "two")) is None
    for changed in (
        [QUESTION],
        [dict(HISTORY, role="user"), QUESTION],
        [dict(HISTORY, content="Which device?"), QUESTION],
        [HISTORY, dict(QUESTION, content="The first?")],
    ):
        assert cache.get(cache.key(session, config, changed, "one")) is None


def test_configuration_and_synced_source_changes_invalidate_cache(catalog):
    session, config, article, chunk = catalog
    cache = ChatCache()
    for row, field, value in (
        (config, "model_name", "other"),
        (config, "system_prompt", "New prompt"),
        (config, "max_tokens_per_chunk", 500),
        (config, "max_overlap_tokens", 80),
        (article, "content_hash", "b" * 64),
        (article, "title", "New title"),
        (article, "source_url", "https://support.optisigns.com/new"),
        (chunk, "part", 2),
        (chunk, "name", STORE + "/documents/new"),
        (article, "sync_status", "pending"),
        (config, "file_search_store_name", "fileSearchStores/other"),
    ):
        cache.put(cache.key(session, config, TURNS, "one"), GREETING)
        setattr(row, field, value)
        session.commit()
        assert cache.get(cache.key(session, config, TURNS, "one")) is None, field


def test_verified_answer_is_isolated_from_caller_mutation(catalog):
    session, config, _, _ = catalog
    cache = ChatCache()
    sources = Sources(references=[Source(DOCUMENT, {}, STORE)])
    result = finalize_answer(session, config, "Open Settings.", sources)
    cache.put(b"key", result)
    result["citations"].clear()
    reply = cache.get(b"key")
    assert reply["citations"][0]["slug"] == "guide"
    reply["citations"].clear()
    assert cache.get(b"key")["citations"][0]["slug"] == "guide"


def test_only_successful_answers_survive_finalization(catalog):
    session, config, _, _ = catalog
    cache = ChatCache()
    sources = Sources(references=[Source(DOCUMENT, {}, STORE)])
    fallback = finalize_answer(session, config, "", sources)
    assert fallback["citations"]
    for failure in (
        fallback,
        finalize_answer(session, config, "Unsupported.", Sources()),
        {"detail": "Upstream error"},
        dict(GREETING, status="unverified"),
        dict(GREETING, content_markdown="  "),
        dict(GREETING, content_markdown="a" * 65536),
    ):
        cache.put(b"key", failure)
        assert cache.get(b"key") is None

    verdict = GenerateContentResponse.model_validate(
        {
            "candidates": [
                {"finishReason": "STOP", "content": {"parts": [{"text": "SOCIAL"}]}}
            ]
        }
    )
    cache.put(b"key", finalize_answer(session, config, "Hello!", Sources(), verdict))
    assert cache.get(b"key") == GREETING


def test_hits_do_not_extend_expiry(monkeypatch):
    now = 100
    monkeypatch.setattr("app.services.chat_cache.monotonic", lambda: now)
    cache = ChatCache()
    cache.put(b"key", GREETING)
    now += 299
    assert cache.get(b"key") == GREETING
    now += 1
    assert cache.get(b"key") is None


def test_concurrent_writes_and_eviction():
    cache = ChatCache()
    cache.put(b"oldest", GREETING)

    def round_trip(index):
        key = str(index).encode()
        reply = dict(GREETING, content_markdown=f"Hello {index}!")
        cache.put(key, reply)
        assert cache.get(key) == reply

    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(round_trip, range(128)))
    assert cache.get(b"oldest") is None
    assert all(cache.get(str(index).encode()) for index in range(128))
