import asyncio
import json

import pytest
from app.api.main import create_app
from app.db.models import Article, ArticleChunk, SyncRun, now
from app.db.session import SYNC_LOCK_ID, lock
from fastapi.testclient import TestClient
from google.genai._interactions import APIError as InteractionError
from httpx import Request
from pydantic import SecretStr
from sqlmodel import Session


@pytest.mark.parametrize("latest", ["cli", "manual"])
def test_log_includes_each_cron_delta_after_a_newer_run(settings, latest):
    with TestClient(create_app(settings)) as c:
        with Session(c.app.state.engine) as session:
            session.add(
                SyncRun(
                    trigger_type="cron",
                    status="success",
                    finished_at=now(),
                    articles_fetched=12,
                    added_count=2,
                    updated_count=3,
                    skipped_count=7,
                    uploaded_count=4,
                )
            )
            session.add(
                SyncRun(
                    trigger_type="cron",
                    status="failed",
                    finished_at=now(),
                    articles_fetched=9,
                    skipped_count=8,
                )
            )
            session.add(
                SyncRun(
                    trigger_type=latest,
                    status="success",
                    finished_at=now(),
                    log_output="Latest run details",
                )
            )
            session.commit()
        log = c.get("/api/sync/runs/latest/log").text
        assert "Latest run details" in log
        recent = [line for line in log.splitlines() if line.startswith("#")]
        assert len(recent) == 2
        assert "failed" in recent[0]
        assert "Added: 0 | Updated: 0 | Skipped: 8 | Uploaded: 0" in recent[0]
        assert "success" in recent[1]
        assert "Added: 2 | Updated: 3 | Skipped: 7 | Uploaded: 4" in recent[1]


def test_logs_and_permissions(settings):
    with TestClient(create_app(settings)) as c:
        with Session(c.app.state.engine) as session:
            session.add(
                SyncRun(
                    trigger_type="cron",
                    status="success",
                    finished_at=now(),
                    log_output="ok key=secret Bearer secret postgresql+psycopg://secret AIzasecret AQ.secret fileSearchStores/secret",
                )
            )
            session.add(SyncRun(trigger_type="manual", status="running"))
            session.commit()
        response = c.get("/api/sync/runs/latest/log")
        assert (
            response.status_code == 200
            and "ok" in response.text
            and "secret" not in response.text
        )
        assert response.headers["cache-control"] == "no-store"
        assert "secret" not in c.get("/api/sync/runs").text
        assert "secret" not in c.get("/api/sync/runs/1").text
        assert c.post("/api/sync/trigger").status_code == 503
        settings.admin_api_key = SecretStr("test")
        settings.api_key = SecretStr("offline")
        assert c.post("/api/sync/trigger").status_code == 403
        with lock(c.app.state.engine, settings, SYNC_LOCK_ID):
            assert (
                c.post("/api/sync/trigger", headers={"X-Admin-Key": "test"}).status_code
                == 409
            )


def test_chat_limit_and_trigger(settings, monkeypatch):
    settings.app_env = "production"
    settings.gemini_store_name = "fileSearchStores/test"
    settings.admin_api_key = SecretStr("admin")
    settings.api_key = SecretStr("test")
    monkeypatch.setattr(
        "app.api.routes.chat.answer",
        lambda *a: {"content_markdown": "ok", "citations": []},
    )
    monkeypatch.setattr("app.api.routes.chat.get_client", lambda s, quota: Session())
    monkeypatch.setattr("app.services.sync_pipeline.get_client", lambda s: Session())
    monkeypatch.setattr(
        "app.services.sync_pipeline.scrape",
        lambda n, **kw: (_ for _ in ()).throw(ValueError()),
    )
    with TestClient(create_app(settings)) as c:
        assert not c.get("/api/health").json()["chat_ready"]
        assert c.post("/api/chat", json={"message": "test"}).status_code == 503
        with Session(c.app.state.engine) as session:
            session.add(
                Article(
                    external_id=1,
                    slug="first",
                    title="Test",
                    source_url="https://optisigns.com/test",
                    remote_file_id="fileSearchStores/test/documents/first",
                    content_hash="0" * 64,
                    markdown_content="Content",
                    sync_status="synced",
                )
            )
            session.commit()
        config = c.get("/api/config/assistant").json()
        assert config["chat_ready"]
        assert "system_prompt" not in config
        assert c.post("/api/chat", json={"message": "x" * 1001}).status_code == 422

        def unavailable(*args):
            raise InteractionError(
                "Private provider message",
                Request("POST", "https://example.com"),
                body={},
            )

        with monkeypatch.context() as patch:
            patch.setattr("app.api.routes.chat.answer", unavailable)
            r = c.post(
                "/api/chat",
                json={"message": "test"},
                headers={"CF-Connecting-IP": "127.0.0.2"},
            )
            assert r.status_code == 502
            assert "Private provider message" not in r.text
        for i in range(21):
            r = c.post("/api/chat", json={"message": "test"})
            assert r.status_code == (200 if i < 20 else 429)
        for i in range(2):
            r = c.post("/api/sync/trigger", headers={"X-Admin-Key": "admin"})
            assert r.status_code == 202
            assert (
                c.get("/api/sync/runs/" + str(r.json()["run_id"])).json()["status"]
                == "failed"
            )


def test_verified_chunks_require_the_complete_synced_article(settings):
    settings.gemini_store_name = "fileSearchStores/test"
    with (
        TestClient(create_app(settings)) as client,
        Session(client.app.state.engine) as session,
    ):
        row = Article(
            external_id=42,
            slug="42-guide",
            title="Guide",
            source_url="https://support.optisigns.com/guide",
            content_hash="a" * 64,
            markdown_content="Guide",
            sync_status="synced",
            chunk_count=2,
            remote_file_id="fileSearchStores/test/documents/1",
        )
        session.add(row)
        session.flush()
        session.add(ArticleChunk(name=row.remote_file_id, article_id=row.id, part=1))
        session.commit()

        def verified():
            return client.get("/api/articles").json()[0]["chunks_verified"]

        assert not verified()
        second = ArticleChunk(
            name="fileSearchStores/test/documents/2", article_id=row.id
        )
        session.add(second)
        session.commit()
        assert not verified()
        second.part = 2
        session.commit()
        assert verified()
        row.sync_status = "failed"
        session.commit()
        assert not verified()


def test_streaming_chat(settings, respx_mock):
    settings.gemini_store_name = "fileSearchStores/test"
    settings.api_key = SecretStr("test")
    headers = {"Accept": "text/event-stream"}
    payload = {"message": "How?"}
    upstream = respx_mock.post(url__regex=r".*/interactions.*")
    url = "https://support.optisigns.com/guide"

    def delta(kind, **data):
        return {"event_type": "step.delta", "index": 1, "delta": {"type": kind, **data}}

    def send(client, events):
        upstream.respond(
            headers={"Content-Type": "text/event-stream"},
            text="".join(f"data: {json.dumps(e)}\n\n" for e in events),
        )
        response = client.post("/api/chat", json=payload, headers=headers)
        assert response.headers["content-type"].startswith("text/event-stream")
        assert "no-transform" in response.headers["cache-control"]
        assert "private" not in response.text
        lines = [
            line for line in response.text.splitlines() if line.startswith("data: ")
        ]
        return [json.loads(line[6:]) for line in lines]

    with TestClient(create_app(settings)) as c:
        assert c.post("/api/chat", json=payload, headers=headers).status_code == 503
        with Session(c.app.state.engine) as session:
            session.add(
                Article(
                    external_id=1,
                    slug="first",
                    title="Guide",
                    source_url=url,
                    remote_file_id="fileSearchStores/test/documents/a",
                    content_hash="0" * 64,
                    markdown_content="Guide",
                    sync_status="synced",
                )
            )
            session.commit()
        events = [
            {"event_type": "step.start", "index": 0, "step": {"type": "thought"}},
            {
                "event_type": "step.delta",
                "index": 0,
                "delta": {"type": "text", "text": "private"},
            },
            {
                "event_type": "step.start",
                "index": 1,
                "step": {"type": "model_output", "content": []},
            },
            delta("text", text="Xin\n"),
            delta("text", text="chào"),
            delta(
                "text_annotation_delta",
                annotations=[
                    {
                        "type": "file_citation",
                        "file_name": "first.md",
                        "document_uri": settings.gemini_store_name,
                        "custom_metadata": {
                            "source_url": url,
                            "slug": "first",
                            "external_id": "1",
                            "content_hash": "0" * 64,
                        },
                    }
                ],
            ),
            {
                "event_type": "interaction.completed",
                "interaction": {"id": "test", "status": "completed"},
            },
        ]
        data = send(c, events)
        assert data[:2] == [{"phase": "verifying"}, {"phase": "verified"}]
        assert data[2:-1] == [{"text": "Xin\n"}, {"text": "chào"}]
        assert data[-1] == {
            "content_markdown": "Xin\nchào\n\nArticle URL: " + url,
            "citations": [{"url": url, "title": "Guide", "slug": "first"}],
        }
        assert json.loads(upstream.calls.last.request.content)["stream"] is True
        for filenames in (
            ["first.md"],
            ["fileSearchStores/test/documents/a"],
            ["first.part-0002.md"],
            ["first.part-0001.md", "first.part-0002.md"],
        ):
            references = delta(
                "text_annotation_delta",
                annotations=[
                    {"type": "file_citation", "file_name": name} for name in filenames
                ],
            )
            result = send(c, [*events[:-2], references, events[-1]])
            if filenames == ["fileSearchStores/test/documents/a"]:
                assert result == data
            else:
                assert not any(
                    "text" in part or part.get("phase") == "verified" for part in result
                )
                assert "Xin" not in result[-1]["content_markdown"]
                assert result[-1]["citations"] == []
        interrupted = send(c, events[:-1])
        assert interrupted[:-1] == [{"phase": "verifying"}]
        assert "detail" in interrupted[-1]


@pytest.fixture
def chat_browser(settings):
    settings.app_env = "production"
    settings.gemini_store_name = "fileSearchStores/chat"
    settings.api_key = SecretStr("offline")
    with TestClient(create_app(settings), base_url="https://testserver") as browser:
        with Session(browser.app.state.engine) as session:
            session.add(
                Article(
                    external_id=1,
                    slug="first",
                    title="Guide",
                    source_url="https://optisigns.com/test",
                    remote_file_id="fileSearchStores/chat/documents/first",
                    content_hash="0" * 64,
                    markdown_content="Guide",
                    sync_status="synced",
                )
            )
            session.commit()
        yield browser


def test_private_chat_replay(chat_browser, monkeypatch):
    result = {
        "content_markdown": "Select Apps.\n\nArticle URL: https://optisigns.com/test",
        "citations": [
            {"url": "https://optisigns.com/test", "title": "Guide", "slug": "first"}
        ],
    }
    calls = []

    def reply(*args):
        calls.append(1)
        return result

    monkeypatch.setattr("app.api.routes.chat.answer", reply)
    monkeypatch.setattr("app.api.routes.chat.get_client", lambda s, quota: Session())
    payload = {"message": "How?"}
    first = chat_browser.post("/api/chat", json=payload)
    assert first.json() == result
    assert first.headers["x-chat-cache"] == "miss"
    assert "HttpOnly" in first.headers["set-cookie"]
    assert "Secure" in first.headers["set-cookie"]
    stream = chat_browser.post(
        "/api/chat", json=payload, headers={"accept": "text/event-stream"}
    )
    assert stream.headers["x-chat-cache"] == "hit"
    assert stream.text.index('"verified"') < stream.text.index("event: delta")
    assert json.loads(stream.text.split("event: done\ndata: ")[1]) == result
    assert chat_browser.app.state.limits.count == 2
    assert len(calls) == 1
    chat_browser.cookies.clear()
    new_browser = chat_browser.post("/api/chat", json=payload)
    assert new_browser.headers["x-chat-cache"] == "miss"
    assert len(calls) == 2


def test_stream_deadline_discards_partial_and_allows_retry(chat_browser, monkeypatch):
    attempts = []

    async def stalled(*args):
        attempts.append(1)
        yield "private draft"
        await asyncio.sleep(1)

    monkeypatch.setattr("app.api.routes.chat.stream_text", stalled)
    monkeypatch.setattr("app.api.routes.chat.CHAT_TIMEOUT", 0.1)
    for _ in range(2):
        response = chat_browser.post(
            "/api/chat",
            json={"message": "How?"},
            headers={"accept": "text/event-stream"},
        )
        assert "event: error" in response.text
        assert "event: done" not in response.text
        assert "private draft" not in response.text
        assert response.headers["x-chat-cache"] == "miss"
    assert len(attempts) == 2
