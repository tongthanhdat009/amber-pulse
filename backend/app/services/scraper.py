import time
from urllib.parse import urlsplit

import httpx

from app.services.cleaner import Document, clean

BASE = "https://support.optisigns.com/api/v2/help_center"
FIRST = (
    BASE
    + "/en-us/articles.json?per_page=100&include=sections&sort_by=created_at&sort_order=asc"
)
SEARCH = BASE + "/articles/search.json?query=youtube&locale=en-us"


def page(client: httpx.Client, url: str) -> dict:
    if (
        not url.startswith(BASE + "/")
        or urlsplit(url).netloc != "support.optisigns.com"
    ):
        raise ValueError("Unexpected pagination host")
    for attempt in range(4):
        try:
            result = client.get(url)
        except httpx.TransportError:
            if attempt == 3:
                raise
            time.sleep(2**attempt)
            continue
        if result.status_code != 429 and result.status_code < 500 or attempt == 3:
            result.raise_for_status()
            return result.json()
        delay = result.headers.get("Retry-After", "")
        time.sleep(max(2**attempt, int(delay) if delay.isdigit() else 0))


def published(article):
    return not article.get("draft") and bool((article.get("body") or "").strip())


def scrape(limit: int = 50) -> list[Document]:
    articles = {}
    sections = {}
    seen = set()
    fetched = set()
    expected = None
    url = FIRST
    with httpx.Client(timeout=30) as client:
        while url:
            if url in seen:
                raise ValueError("Repeated pagination URL")
            seen.add(url)
            data = page(client, url)
            if expected is None:
                expected = data.get("count")
            sections.update({s["id"]: s["name"] for s in data.get("sections", [])})
            for item in data["articles"]:
                fetched.add(item["id"])
                if published(item):
                    articles[item["id"]] = item
                if limit and len(articles) >= limit:
                    break
            if limit and len(articles) >= limit:
                break
            url = data["next_page"]
            if not url and data.get("page", 1) < data.get("page_count", 1):
                raise ValueError("Incomplete article listing")
        if not limit and (expected is None or len(fetched) != expected):
            raise ValueError("Incomplete full scan")
        if not any(
            "how to use youtube with optisigns" in a["title"].lower()
            for a in articles.values()
        ):
            guides = [
                item
                for item in page(client, SEARCH)["results"]
                if published(item) and "youtube" in item["title"].lower()
            ]
            if not guides:
                raise ValueError("YouTube guide unavailable")
            guide = guides[0]
            if limit and len(articles) >= limit and guide["id"] not in articles:
                articles.popitem()
            articles[guide["id"]] = guide
    if len(articles) < 30:
        raise ValueError("At least 30 published articles are required")
    return [
        clean(item, sections.get(item.get("section_id"))) for item in articles.values()
    ]
