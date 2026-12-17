import json

import httpx
import pytest
from app.api.main import create_app
from app.db.models import Article, ArticleChunk
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlmodel import Session

STORE = "fileSearchStores/live"
URL = "https://support.optisigns.com/hc/en-us/articles/123-guide"
HASH = "a" * 64
DOCUMENT = STORE + "/documents/part-two"
METADATA = {
    "source_url": URL,
    "external_id": "123",
    "slug": "123-guide",
    "content_hash": HASH,
    "part": "2",
    "window": "400:60",
    "optibot_store": STORE,
}
GUIDE_CHUNK = {
    "retrievedContext": {
        "title": "123-guide.part-0002.md",
        "fileSearchStore": STORE,
        "customMetadata": [
            {"key": key, "stringValue": value} for key, value in METADATA.items()
        ],
    }
}


@pytest.fixture
def client(settings):
    settings.api_key = SecretStr("test")
    settings.gemini_store_name = STORE
    with TestClient(create_app(settings)) as client:
        with Session(client.app.state.engine) as session:
            row = Article(
                external_id=123,
                slug="123-guide",
                title="Guide",
                source_url=URL,
                content_hash=HASH,
                sync_status="synced",
                chunk_count=3,
                remote_file_id=STORE + "/documents/part-one",
                markdown_content="Example",
            )
            session.add(row)
            session.flush()
            names = [row.remote_file_id, DOCUMENT, STORE + "/documents/part-three"]
            for part, name in enumerate(names, 1):
                session.add(ArticleChunk(name=name, article_id=row.id, part=part))
            session.commit()
        yield client


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("status", [429, 503])
def test_chat_limits_provider_attempts(client, respx_mock, stream, status):
    upstream = respx_mock.post(url__regex=r".*/interactions.*").respond(
        status, json={"error": {"message": "busy", "code": status}}
    )
    if status == 503:
        method = "streamGenerateContent" if stream else "generateContent"
        fallback = respx_mock.post(url__regex=rf".*:{method}.*").respond(
            503, json={"error": {"message": "busy", "code": 503}}
        )

    headers = {"Accept": "text/event-stream"} if stream else {}
    response = client.post("/api/chat", json={"message": "How?"}, headers=headers)
    if stream:
        assert "event: error" in response.text
    else:
        assert response.status_code == 502
    assert upstream.call_count == 1
    assert upstream.calls.last.request.extensions["timeout"]["read"] <= 14
    if status == 429:
        assert len(respx_mock.calls) == 1
    else:
        assert fallback.call_count == 1
        assert fallback.calls.last.request.extensions["timeout"]["read"] == 12


def test_incomplete_interaction_never_resends_input(client, respx_mock):
    upstream = respx_mock.post(url__regex=r".*/interactions.*")
    upstream.side_effect = [
        httpx.Response(
            200,
            json={
                "id": "first",
                "status": "requires_continuation",
                "continuation_token": "dG9rX3Jhd18x",
                "steps": [
                    {
                        "type": "model_output",
                        "content": [{"type": "text", "text": "draft"}],
                    }
                ],
            },
        ),
        httpx.Response(503, json={"error": {"code": "service_unavailable"}}),
    ]
    response = client.post("/api/chat", json={"message": "How?"})
    assert response.status_code == 502
    assert "draft" not in response.text
    assert upstream.call_count == 1


@pytest.mark.parametrize("status,started", [(429, False), (503, True), (503, False)])
def test_errors_inside_successful_http_stream(
    client, respx_mock, status, started, caplog
):
    events = []
    if started:
        events.extend(
            [
                {
                    "event_type": "step.start",
                    "index": 0,
                    "step": {"type": "model_output"},
                },
                {
                    "event_type": "step.delta",
                    "index": 0,
                    "delta": {"type": "text", "text": "draft"},
                },
            ]
        )
    events.append(
        {"event_type": "error", "error": {"code": str(status), "message": "private"}}
    )
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
    )
    should_fallback = status == 503 and not started
    if should_fallback:
        candidate = {
            "content": {"role": "model", "parts": [{"text": "Open Settings."}]},
            "finishReason": "STOP",
            "groundingMetadata": {"groundingChunks": [GUIDE_CHUNK]},
        }
        respx_mock.post(url__regex=r".*:streamGenerateContent.*").respond(
            headers={"Content-Type": "text/event-stream"},
            text="data: " + json.dumps({"candidates": [candidate]}) + "\n\n",
        )
    response = client.post(
        "/api/chat", json={"message": "How?"}, headers={"Accept": "text/event-stream"}
    )
    assert "draft" not in response.text
    assert "private" not in response.text + caplog.text
    if should_fallback:
        assert "event: done" in response.text and URL in response.text
        assert len(respx_mock.calls) == 2
    else:
        assert "event: error" in response.text
        assert f"status={status}" in caplog.text
        assert len(respx_mock.calls) == 1


def uncited_reply(client, respx_mock, message, text, verdict, stream):
    upstream = respx_mock.post(url__regex=r".*/interactions.*")
    part = {"type": "text", "text": text}
    if stream:
        events = [
            {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
            {"event_type": "step.delta", "index": 0, "delta": part},
            {
                "event_type": "interaction.completed",
                "interaction": {"status": "completed"},
            },
        ]
        upstream.respond(
            headers={"Content-Type": "text/event-stream"},
            text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
        )
    else:
        upstream.respond(
            json={
                "id": "test",
                "status": "completed",
                "steps": [{"type": "model_output", "content": [part]}],
            }
        )
    respx_mock.post(url__regex=r".*:generateContent.*").respond(
        json={
            "candidates": [
                {
                    "finishReason": "STOP",
                    "content": {"role": "model", "parts": [{"text": verdict}]},
                }
            ]
        }
    )
    headers = {"Accept": "text/event-stream"} if stream else {}
    response = client.post("/api/chat", json={"message": message}, headers=headers)
    assert response.status_code == 200
    if stream:
        assert "event: delta" not in response.text and '"verified"' not in response.text
        return json.loads(response.text.split("event: done\ndata: ")[1])
    return response.json()


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "message,text,verdict",
    [
        ("lolo", "What would you like help with in OptiSigns?", "CLARIFY"),
        ("Chào bạn", "Chào bạn! Mình có thể giúp gì cho bạn?", "SOCIAL"),
        ("World news?", "I can only help with OptiSigns questions.", "SCOPE"),
        ("Hi", "Hello! I'm the support assistant for OptiSigns.com.", "SOCIAL"),
    ],
)
def test_conversation_keeps_gemini_wording(
    client, respx_mock, stream, message, text, verdict
):
    reply = uncited_reply(client, respx_mock, message, text, verdict, stream)
    assert reply == {"content_markdown": text, "citations": []}
    assert int(respx_mock.calls.last.request.headers["X-Server-Timeout"]) >= 10
    check = json.loads(respx_mock.calls.last.request.content)
    assert "tools" not in check
    assert json.loads(check["contents"][0]["parts"][0]["text"]) == text


@pytest.mark.parametrize("stream", [False, True])
def test_each_gemini_call_including_classification_consumes_quota(
    client, respx_mock, monkeypatch, stream
):
    now = 100
    monkeypatch.setattr("app.services.gemini_store.monotonic", lambda: now)
    quota = client.app.state.chat_quota
    for _ in range(13):
        quota.before_send(None)

    reply = uncited_reply(client, respx_mock, "Hi", "Hello!", "SOCIAL", stream)
    assert reply["content_markdown"] == "Hello!"
    assert len(respx_mock.calls) == 2
    monkeypatch.setattr("app.api.routes.chat.CHAT_TIMEOUT", 0.2)
    headers = {} if stream else {"Accept": "text/event-stream"}
    blocked = client.post("/api/chat", json={"message": "Thanks"}, headers=headers)
    if stream:
        assert blocked.status_code == 502
    else:
        assert "event: error" in blocked.text
    assert len(respx_mock.calls) == 2
    now += 61
    retry = client.post(
        "/api/chat",
        json={"message": "Thanks"},
        headers={"Accept": "text/event-stream"} if stream else {},
    )
    assert "Hello!" in retry.text
    assert len(respx_mock.calls) == 4


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("verdict", ["BLOCK", "UNKNOWN"])
def test_unsupported_claim_is_not_an_assistant_turn(
    client, respx_mock, stream, verdict
):
    text = "Did you know OptiSigns is free forever?"
    reply = uncited_reply(client, respx_mock, "Pricing?", text, verdict, stream)
    assert reply == {"status": "unverified", "content_markdown": "", "citations": []}


@pytest.mark.parametrize("stream", [False, True])
def test_classification_never_approves_a_mismatched_source(client, respx_mock, stream):
    metadata = {
        "groundingChunks": [GUIDE_CHUNK],
        "groundingSupports": [{"groundingChunkIndices": [8]}],
    }
    frames = [metadata, metadata] if stream else [metadata]
    result = fallback_reply(client, respx_mock, *frames)
    assert result == {"status": "unverified", "content_markdown": "", "citations": []}
    assert sum("/models/" in call.request.url.path for call in respx_mock.calls) == 1


@pytest.mark.parametrize(
    "text",
    [
        "[Hi](/help)",
        "https://example.com",
        "Visit optisigns.com/login",
        "Try optisigns.com.example.org",
        "- Hello",
    ],
)
def test_uncited_markup_never_reaches_conversation_classifier(client, respx_mock, text):
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        json={
            "id": "test",
            "status": "completed",
            "steps": [
                {"type": "model_output", "content": [{"type": "text", "text": text}]}
            ],
        }
    )
    result = client.post("/api/chat", json={"message": "Hello"}).json()
    assert result == {"status": "unverified", "content_markdown": "", "citations": []}


@pytest.mark.parametrize(
    "reference",
    [
        None,
        {"file_name": STORE + "/documents/not-published", "custom_metadata": METADATA},
        {"file_name": DOCUMENT, "custom_metadata": {**METADATA, "part": "3"}},
        {"file_name": DOCUMENT, "custom_metadata": {**METADATA, "window": "111:20"}},
        {"file_name": DOCUMENT, "custom_metadata": {**METADATA, "part": "1"}},
        {"file_name": "123-guide.part-0002.md"},
        {"custom_metadata": {"source_url": URL}},
        {"custom_metadata": {**METADATA, "content_hash": "b" * 64}},
        {"custom_metadata": {**METADATA, "part": "4"}},
        {"custom_metadata": {**METADATA, "window": "100:20"}},
        {"custom_metadata": {**METADATA, "optibot_store": "fileSearchStores/other"}},
    ],
)
def test_unverified_article_is_never_cited(client, respx_mock, reference):
    annotations = [{"type": "file_citation", **reference}] if reference else []
    part = {
        "type": "text",
        "text": f"Read [this guide]({URL}).\nArticle URL: {URL}",
        "annotations": annotations,
    }
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        json={
            "id": "test",
            "status": "completed",
            "steps": [{"type": "model_output", "content": [part]}],
        }
    )
    reply = client.post("/api/chat", json={"message": "How?"}).json()
    assert reply["citations"] == []
    assert URL not in reply["content_markdown"]


@pytest.mark.parametrize(
    "reference",
    [
        {"file_name": DOCUMENT},
        {
            "document_uri": STORE,
            "file_name": "123-guide.part-0002.md",
            "custom_metadata": METADATA,
        },
    ],
)
def test_stream_hides_links_until_validated(client, respx_mock, reference):
    def delta(kind, **data):
        return {"event_type": "step.delta", "index": 0, "delta": {"type": kind, **data}}

    events = [
        {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
        delta("text", text="Open "),
        delta("text", text="Settings. htt"),
        delta("text", text="ps://support.optisigns.com/made-up"),
        delta("text", text=f"\nArticle URL: {URL}"),
        delta(
            "text_annotation_delta",
            annotations=[{"type": "file_citation", **reference}],
        ),
        {"event_type": "interaction.completed", "interaction": {"status": "completed"}},
    ]
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
    )
    stream = client.post(
        "/api/chat", json={"message": "How?"}, headers={"Accept": "text/event-stream"}
    )
    data = [
        json.loads(line[6:])
        for line in stream.text.splitlines()
        if line.startswith("data: ")
    ]
    assert "made-up" not in stream.text
    assert data[:2] == [{"phase": "verifying"}, {"phase": "verified"}]
    assert "".join(part["text"] for part in data[2:-1]) == "Open Settings."
    assert data[-1]["citations"] == [
        {"url": URL, "title": "Guide", "slug": "123-guide"}
    ]
    assert data[-1]["content_markdown"] == "Open Settings.\n\nArticle URL: " + URL


@pytest.mark.parametrize("finish", ["STOP", "MAX_TOKENS"])
def test_search_without_annotations_rechecks_grounding(client, respx_mock, finish):
    events = [
        {
            "event_type": "step.start",
            "index": 0,
            "step": {"type": "file_search_result", "call_id": "search"},
        },
        {"event_type": "step.start", "index": 1, "step": {"type": "model_output"}},
        {
            "event_type": "step.delta",
            "index": 1,
            "delta": {"type": "text", "text": "Read https://support.optisigns.com/bad"},
        },
        {"event_type": "interaction.completed", "interaction": {"status": "completed"}},
    ]
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
    )
    candidate = {
        "finishReason": finish,
        "content": {
            "role": "model",
            "parts": [
                {"text": "Use [Settings][1].\n\n[1]: /hc/en-us/articles/made-up"}
            ],
        },
        "groundingMetadata": {"groundingChunks": [GUIDE_CHUNK]},
    }
    respx_mock.post(url__regex=r".*:generateContent.*").respond(
        json={"candidates": [candidate]}
    )
    stream = client.post(
        "/api/chat", json={"message": "How?"}, headers={"Accept": "text/event-stream"}
    )
    assert "Read " not in stream.text and "/bad" not in stream.text
    if finish != "STOP":
        assert "event: delta" not in stream.text
        assert '"verified"' not in stream.text
        assert "event: error" in stream.text
        assert "event: done" not in stream.text
        return
    final = json.loads(stream.text.split("event: done\ndata: ")[1])
    assert final["content_markdown"] == "Use Settings.\n\nArticle URL: " + URL


def fallback_reply(client, respx_mock, *metadata, finish="STOP", citations=None):
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        503, json={"error": {"message": "busy", "code": "service_unavailable"}}
    )
    candidates = [{"groundingMetadata": item} for item in metadata]
    if citations is not None:
        candidates[0]["citationMetadata"] = citations
    candidates[0]["content"] = {"role": "model", "parts": [{"text": "Use Settings."}]}
    candidates[-1]["finishReason"] = finish
    if len(candidates) == 1:
        respx_mock.post(url__regex=r".*:generateContent.*").respond(
            json={"candidates": candidates}
        )
        return client.post("/api/chat", json={"message": "How?"}).json()

    respx_mock.post(url__regex=r".*:streamGenerateContent.*").respond(
        headers={"Content-Type": "text/event-stream"},
        text="".join(
            "data: " + json.dumps({"candidates": [candidate]}) + "\n\n"
            for candidate in candidates
        ),
    )
    stream = client.post(
        "/api/chat", json={"message": "How?"}, headers={"Accept": "text/event-stream"}
    )
    result = json.loads(stream.text.split("event: done\ndata: ")[1])
    if not result["citations"]:
        assert "event: delta" not in stream.text and '"verified"' not in stream.text
    return result


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "citations",
    [
        {},
        {"citationSources": []},
        {"citationSources": [{"uri": "https://example.org"}]},
    ],
)
def test_empty_external_citations_preserve_file_search(
    client, respx_mock, stream, citations
):
    frames = [{"groundingChunks": [GUIDE_CHUNK]}]
    if stream:
        frames.append({"groundingSupports": [{"groundingChunkIndices": [0]}]})
    result = fallback_reply(client, respx_mock, *frames, citations=citations)
    if citations.get("citationSources"):
        assert result.get("status") == "unverified"
    else:
        assert result["content_markdown"] == "Use Settings.\n\nArticle URL: " + URL


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "uri,name,accepted",
    [
        (DOCUMENT, None, True),
        (DOCUMENT, DOCUMENT, True),
        (DOCUMENT + "/?foo=1", DOCUMENT, True),
        (DOCUMENT + "/chunks/1", DOCUMENT, True),
        (STORE + "/documents/part-three/", DOCUMENT, False),
        (STORE + "/documents/part-three/?foo=1", DOCUMENT, False),
        (STORE + "/documents/part-three/chunks/1", DOCUMENT, False),
        (STORE + "/documents/part%2Dthree#chunk", DOCUMENT, False),
        ("https://example.org/" + DOCUMENT, DOCUMENT, False),
        (STORE + "/documents/part-three", None, False),
        (STORE + "/documents/part-three", DOCUMENT, False),
        (
            "https://generativelanguage.googleapis.com/v1beta/"
            + STORE
            + "/documents/part-three",
            DOCUMENT,
            False,
        ),
        ("fileSearchStores/other/documents/part-two", None, False),
    ],
)
def test_grounding_checks_document_uri(client, respx_mock, stream, uri, name, accepted):
    context = {**GUIDE_CHUNK["retrievedContext"], "uri": uri, "documentName": name}
    frames = [{"groundingChunks": [{"retrievedContext": context}]}]
    if stream:
        frames.append({"groundingSupports": [{"groundingChunkIndices": [0]}]})
    result = fallback_reply(client, respx_mock, *frames)
    assert bool(result["citations"]) == accepted
    assert ("Use Settings." in result["content_markdown"]) == accepted


@pytest.mark.parametrize("mode", ["json", "stream", "split", "unattributed"])
def test_fallback_cites_only_supported_fourth_article(client, respx_mock, mode):
    chunks = []
    with Session(client.app.state.engine) as session:
        for number in range(120, 123):
            name = f"{STORE}/documents/{number}"
            session.add(
                Article(
                    external_id=number,
                    slug=f"{number}-other",
                    title="Other",
                    source_url=f"https://support.optisigns.com/hc/en-us/articles/{number}-other",
                    content_hash=f"{number:064x}",
                    sync_status="synced",
                    chunk_count=1,
                    remote_file_id=name,
                    markdown_content="Other",
                )
            )
            chunks.append({"retrievedContext": {"documentName": name}})
        session.commit()
    chunks.append(GUIDE_CHUNK)
    retrieved = {"groundingChunks": chunks}
    supported = {"groundingSupports": [{"groundingChunkIndices": [3]}]}
    frames = {
        "json": [retrieved | supported],
        "stream": [retrieved, retrieved | supported],
        "split": [retrieved, supported],
        "unattributed": [retrieved],
    }
    result = fallback_reply(client, respx_mock, *frames[mode])
    if mode == "unattributed":
        assert result["citations"] == []
        assert "Article URL:" not in result["content_markdown"]
        return
    assert result["citations"] == [{"url": URL, "title": "Guide", "slug": "123-guide"}]
    assert result["content_markdown"] == "Use Settings.\n\nArticle URL: " + URL


@pytest.mark.parametrize("indices", [[], [-1], [1], [0, 9]])
def test_fallback_rejects_invalid_supports(client, respx_mock, indices):
    metadata = {
        "groundingChunks": [GUIDE_CHUNK],
        "groundingSupports": [{"groundingChunkIndices": indices}],
    }
    result = fallback_reply(client, respx_mock, metadata)
    assert result["citations"] == []
    assert URL not in result["content_markdown"]


def test_fallback_accepts_published_document_id_alone(client, respx_mock):
    context = {"retrievedContext": {"documentName": DOCUMENT}}
    result = fallback_reply(client, respx_mock, {"groundingChunks": [context]})
    assert result["citations"] == [{"url": URL, "title": "Guide", "slug": "123-guide"}]


def test_fallback_rejects_crossed_chunk_ids_within_one_article(client, respx_mock):
    context = {
        **GUIDE_CHUNK["retrievedContext"],
        "documentName": STORE + "/documents/part-three",
    }
    metadata = {"groundingChunks": [{"retrievedContext": context}]}
    result = fallback_reply(client, respx_mock, metadata)
    assert not result["citations"]
    assert "Use Settings." not in result["content_markdown"]


def test_fallback_does_not_publish_truncated_answer(client, respx_mock):
    metadata = {"groundingChunks": [GUIDE_CHUNK]}
    reply = fallback_reply(client, respx_mock, metadata, finish="MAX_TOKENS")
    assert "detail" in reply and "content_markdown" not in reply


def test_interrupted_interaction_is_retryable(client, respx_mock):
    part = {
        "type": "text",
        "text": "Use Setti",
        "annotations": [{"type": "file_citation", "file_name": DOCUMENT}],
    }
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        json={
            "id": "partial",
            "status": "in_progress",
            "steps": [{"type": "model_output", "content": [part]}],
        }
    )
    result = client.post("/api/chat", json={"message": "How?"})
    assert result.status_code == 502
    assert "Use Setti" not in result.text
