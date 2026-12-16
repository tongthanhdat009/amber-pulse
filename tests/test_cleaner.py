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


def test_clean(tmp_path):
    data = source(0)
    data["body"] = """<!-- noise --><nav>noise</nav><script>noise</script>
    <h1>Heading</h1><a href="/hc/a">Relative</a>
    <pre><code class="language-json">{"a":42}</code></pre>"""
    doc = clean(data)
    assert "noise" not in doc.markdown_content
    for part in [
        "## Heading",
        "[Relative](/hc/a)",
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
    respx_mock.get(SEARCH).respond(
        json={"results": [dict(source(51), title="YouTube")]}
    )
    docs = scrape(30)
    assert len(docs) == 30 and docs[-1].title == "YouTube"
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
