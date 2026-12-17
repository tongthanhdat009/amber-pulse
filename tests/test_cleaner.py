from datetime import datetime
from hashlib import sha256

import httpx
import pytest
from app.services.cleaner import clean, valid_url
from app.services.scraper import FIRST, SEARCH, scrape


def source(i):
    return {
        "id": 999999999999 + i,
        "body": "<p>Body</p>",
        "title": f"Example {i}",
        "html_url": f"https://support.optisigns.com/hc/en-us/articles/{i}",
    }


GUIDE = dict(source(100), id=360051014713, title="How to Use YouTube with OptiSigns")


def test_clean(tmp_path):
    data = source(0)
    data["body"] = """<!-- noise --><nav>noise</nav><script>noise</script>
    <h1>Heading</h1><a href="/hc/a">Relative</a>
    <p><a href="#CreatingAYouTubeApp">Creating a YouTube App</a></p>
    <h2 id="CreatingAYouTubeApp">Creating a YouTube App</h2>
    <pre><code class="language-json">{"a":42}</code></pre>"""
    doc = clean(data)
    assert "noise" not in doc.markdown_content
    for part in [
        "## Heading",
        "[Relative](/hc/a)",
        "[Creating a YouTube App](#CreatingAYouTubeApp)",
        "## Creating a YouTube App",
        "\n```json",
        "Article URL: " + data["html_url"],
    ]:
        assert part in doc.markdown_content
    path = doc.write(tmp_path)
    assert path.name.isascii() and b"\r" not in path.read_bytes()
    assert sha256(path.read_bytes()).hexdigest() == doc.content_hash
    assert all(
        not valid_url(url)
        for url in [
            "https://optisigns.com@x.com",
            "//evil",
            "javascript:x",
            "https://optisigns.com.evil",
        ]
    )


def test_paging_and_retry(respx_mock, monkeypatch):
    monkeypatch.setattr("app.services.scraper.time.sleep", lambda _: None)
    next_page = (
        "https://support.optisigns.com/api/v2/help_center/en-us/articles.json?page=2"
    )
    respx_mock.get(FIRST).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "1"}),
            httpx.Response(
                200,
                json={
                    "articles": [source(i) for i in range(20)],
                    "next_page": next_page,
                },
            ),
        ]
    )
    respx_mock.get(next_page).respond(
        json={
            "articles": [
                dict(source(32), draft=True),
                *[source(i) for i in range(20, 31)],
            ],
            "next_page": None,
        }
    )
    respx_mock.get(SEARCH).respond(json={"results": [GUIDE]})
    docs = scrape(30)
    assert len(docs) == 30 and docs[-1].external_id == GUIDE["id"]
    assert not any(d.title == "Example 32" for d in docs)


def test_truncated_fetch(respx_mock):
    respx_mock.get(FIRST).respond(
        json={
            "articles": [source(i) for i in range(35)],
            "page_count": 2,
            "next_page": None,
        }
    )
    with pytest.raises(ValueError):
        scrape(0)


def test_bootstrap_prefers_recent_updates_and_pins_the_youtube_guide(respx_mock):
    articles = [
        dict(
            source(i),
            created_at=f"2020-01-{i:02}T00:00:00Z",
            updated_at=f"2025-01-{i:02}T00:00:00Z",
        )
        for i in range(1, 32)
    ]
    articles[0]["updated_at"] = "2026-01-01T00:00:00Z"
    articles[1]["title"] = "YouTube"

    def listing(request):
        params = request.url.params
        ordered = sorted(
            articles,
            key=lambda article: article[params["sort_by"]],
            reverse=params["sort_order"] == "desc",
        )
        return httpx.Response(200, json={"articles": ordered, "next_page": None})

    respx_mock.get(FIRST).mock(side_effect=listing)
    respx_mock.get(SEARCH).respond(
        json={"results": [dict(source(99), title="YouTube Dashboard"), GUIDE]}
    )
    docs = scrape(30)
    assert len(docs) == 30
    assert {d.external_id for d in docs} == {
        GUIDE["id"],
        source(1)["id"],
        *(source(i)["id"] for i in range(4, 32)),
    }


def test_incremental_rechecks_known_and_finds_changes_across_pages(respx_mock):
    known = [GUIDE, *(source(i) for i in range(29))]
    known[-1]["body"] = "<p>Revised body</p>"
    draft = dict(source(30), draft=True)
    created = dict(source(31), created_at="2026-01-02T00:00:00Z")
    edited = dict(source(32), updated_at="2026-01-01T07:00:00+07:00", section_id=7)
    old = dict(source(33), updated_at="2025-12-31T23:59:59Z")
    next_page = FIRST + "&page=2"
    respx_mock.get(FIRST).respond(
        json={"articles": [created, *known[:-1]], "next_page": next_page}
    )
    respx_mock.get(next_page).respond(
        json={
            "articles": [edited, old, draft, known[-1]],
            "sections": [{"id": 7, "name": "Setup"}],
            "next_page": None,
        }
    )
    ids = {article["id"] for article in known}
    docs = scrape(30, since=datetime(2026, 1, 1), known_ids=ids | {draft["id"]})
    by_id = {doc.external_id: doc for doc in docs}
    assert by_id.keys() == ids | {created["id"], edited["id"]}
    assert by_id[edited["id"]].section_name == "Setup"
    assert "Revised body" in by_id[known[-1]["id"]].markdown_content


def test_first_sync_preserves_prepared_selection(respx_mock):
    prepared = [GUIDE, *(source(i) for i in range(29))]
    ids = {item["id"] for item in prepared}
    respx_mock.get(FIRST).respond(
        json={"articles": [source(30), *prepared], "next_page": None}
    )
    assert {d.external_id for d in scrape(30, known_ids=ids)} == ids


def test_full_scan_checks_count_even_with_known_articles(respx_mock):
    articles = [GUIDE, *(source(i) for i in range(31))]
    respx_mock.get(FIRST).respond(
        json={"articles": articles, "count": len(articles) + 1, "next_page": None}
    )
    with pytest.raises(ValueError, match="Incomplete full scan"):
        scrape(0, since=datetime(2026, 1, 1), known_ids={GUIDE["id"]})


def test_incremental_replaces_unpublished_article_at_minimum(respx_mock):
    known = [GUIDE, *(source(i) for i in range(29))]
    respx_mock.get(FIRST).respond(
        json={"articles": [*known[:-1], source(80)], "next_page": None}
    )
    docs = scrape(
        30, since=datetime(2026, 1, 1), known_ids={item["id"] for item in known}
    )
    assert len(docs) == 30
    assert docs[-1].external_id == source(80)["id"]
