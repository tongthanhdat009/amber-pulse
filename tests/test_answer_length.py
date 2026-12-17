import json

import pytest
from app.api.main import create_app
from app.db.models import Article
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlmodel import Session

STORE = "fileSearchStores/test"
DOCUMENT = STORE + "/documents/guide"
URL = "https://support.optisigns.com/hc/en-us/articles/123-guide"
FIVE_ITEMS = "1. Open Settings\n2) Select Screens\n   * Add a screen\n+ Pair\n• Save"


@pytest.fixture
def client(settings):
    settings.gemini_store_name = STORE
    settings.api_key = SecretStr("test")
    with TestClient(create_app(settings)) as client:
        with Session(client.app.state.engine) as session:
            session.add(
                Article(
                    external_id=123,
                    slug="123-guide",
                    title="Guide",
                    source_url=URL,
                    content_hash="0" * 64,
                    remote_file_id=DOCUMENT,
                    markdown_content="Guide",
                    sync_status="synced",
                )
            )
            session.commit()
        yield client


def chat(client, respx_mock, text, stream=False):
    upstream = respx_mock.post(url__regex=r".*/interactions.*")
    annotations = [{"type": "file_citation", "file_name": DOCUMENT}]
    payload = {"message": "How do I add a screen?"}
    if not stream:
        part = {"type": "text", "text": text, "annotations": annotations}
        upstream.respond(
            json={
                "id": "test",
                "status": "completed",
                "steps": [{"type": "model_output", "content": [part]}],
            }
        )
        return client.post("/api/chat", json=payload).json()

    def delta(kind, **data):
        return {"event_type": "step.delta", "index": 0, "delta": {"type": kind, **data}}

    events = [
        {"event_type": "step.start", "index": 0, "step": {"type": "model_output"}},
        *(delta("text", text=line) for line in text.splitlines(keepends=True)),
        delta("text_annotation_delta", annotations=annotations),
        {"event_type": "interaction.completed", "interaction": {"status": "completed"}},
    ]
    headers = {"Accept": "text/event-stream"}
    upstream.respond(
        headers={"Content-Type": "text/event-stream"},
        text="".join(f"data: {json.dumps(event)}\n\n" for event in events),
    )
    response = client.post("/api/chat", json=payload, headers=headers)
    events, done = response.text.split("event: done\ndata: ")
    result = json.loads(done)
    streamed = "".join(
        json.loads(line[6:]).get("text", "")
        for line in events.splitlines()
        if line.startswith("data: ")
    )
    assert streamed == result["content_markdown"].partition("\n\nArticle URL: ")[0]
    return result


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "text",
    [FIVE_ITEMS + "\n- Publish", "Article URL: " + URL, "<" + URL + ">", "- " + URL],
)
def test_link_only_answer_uses_verified_article_title(client, respx_mock, stream, text):
    reply = chat(client, respx_mock, text, stream)
    assert reply["content_markdown"] == "Guide\n\nArticle URL: " + URL


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("marker", ["- ", "•", "•\u00a0", "•\u202f"])
def test_sixth_item_replaces_list_with_verified_document(
    client, respx_mock, stream, marker
):
    text = FIVE_ITEMS + f"\n{marker}Publish\nArticle URL: https://example.org/invented"
    result = chat(client, respx_mock, text, stream)
    assert result["citations"] == [{"url": URL, "title": "Guide", "slug": "123-guide"}]
    body, link = result["content_markdown"].split("\n\nArticle URL: ")
    assert link == URL
    assert body and "Open Settings" not in body and "Publish" not in body
    assert "invented" not in body


@pytest.mark.parametrize("fence", ["```", "~~~"])
def test_five_items_ignore_fenced_examples_and_citations(client, respx_mock, fence):
    text = f"{fence}yaml\n- example\n{fence}\n\n- - -\n\n{FIVE_ITEMS}"
    result = chat(client, respx_mock, text + "\n- Article URL: https://example.org")
    assert result["content_markdown"] == f"{text}\n\nArticle URL: {URL}"


@pytest.mark.parametrize("stream", [False, True])
def test_url_only_bullets_do_not_replace_a_verified_answer(client, respx_mock, stream):
    text = (
        FIVE_ITEMS
        + "\n\nArticle URLs:\n*   https://example.org/1\n*   https://example.org/2"
    )
    result = chat(client, respx_mock, text, stream)
    assert result["content_markdown"] == f"{FIVE_ITEMS}\n\nArticle URL: {URL}"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize("prefix", ["+ ", "6. ", "▪ ", "•\u00a0", "> 1) ", "● "])
def test_citation_prefix_does_not_count_as_sixth_item(
    client, respx_mock, stream, prefix
):
    content = FIVE_ITEMS + f"\n{prefix}Article URL: https://example.org/fake"
    reply = chat(client, respx_mock, content, stream)
    assert reply["content_markdown"] == f"{FIVE_ITEMS}\n\nArticle URL: {URL}"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "label",
    [
        "**Article URL**: https://example.org",
        "__Article URL:__ https://example.org",
        "[Article URL:](https://example.org)",
    ],
)
def test_formatted_citation_keeps_five_steps(client, respx_mock, stream, label):
    reply = chat(client, respx_mock, FIVE_ITEMS + "\n6. " + label, stream)
    assert reply["content_markdown"] == f"{FIVE_ITEMS}\n\nArticle URL: {URL}"


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "content",
    [
        "● Publish\n" * 6,
        "&bull; Publish  \n" * 6,
        "&#8226; Publish  \n" * 6,
        "**•** Publish  \n" * 6,
        "<strong>•</strong> Publish  \n" * 6,
        "<span>&bull;</span> Publish  \n" * 6,
        "&#x200B;&bull; Publish  \n" * 6,
        "&lrm;&bull; Publish  \n" * 6,
        "\U0001f539 Publish  \n" * 6,
        "\u2705 Publish  \n" * 6,
        "Intro\n\u00a0~~~\n" + "- Publish\n" * 6,
        "Intro\n\u00a0~~~\n" + "• Publish\n" * 6,
    ],
)
def test_visible_sixth_bullet_is_never_sent(client, respx_mock, stream, content):
    reply = chat(client, respx_mock, content, stream)
    assert "Publish" not in reply["content_markdown"]
    assert reply["content_markdown"].endswith("Article URL: " + URL)


@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(
    "padding,newline", [("\u00a0", "\n"), ("\u202f", "\r\n"), ("", "\r")]
)
def test_unicode_list_spacing(client, respx_mock, stream, padding, newline):
    content = newline.join(padding + marker + "Step" for marker in "•◦▪‣⁃•")
    reply = chat(client, respx_mock, content, stream)
    assert "Step" not in reply["content_markdown"]
    assert reply["content_markdown"].endswith("Article URL: " + URL)


@pytest.mark.parametrize(
    "content",
    [
        "> ~~~\n> - example\n\n" + "- Publish\n" * 6,
        "- Outer\n  - inner\n  - inner\n- Outer\n- - Publish",
    ],
)
def test_markdown_list_boundaries(client, respx_mock, content):
    reply = chat(client, respx_mock, content)
    assert "Publish" not in reply["content_markdown"]
    assert reply["content_markdown"].endswith("Article URL: " + URL)
