import time
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx

from app.services.cleaner import Document, clean

BASE = "https://support.optisigns.com/api/v2/help_center"
FIRST = (
    BASE
    + "/en-us/articles.json?per_page=100&include=sections&sort_by=updated_at&sort_order=desc"
)
SEARCH = BASE + "/articles/search.json?query=youtube&locale=en-us"
YOUTUBE_ID = 360051014713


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


def youtube_guide(client: httpx.Client) -> dict:
    guides = {
        item["id"]: item for item in page(client, SEARCH)["results"] if published(item)
    }
    if YOUTUBE_ID in guides:
        return guides[YOUTUBE_ID]
    for item in guides.values():
        if item["title"].strip().lower() == "how to use youtube with optisigns":
            return item
    raise ValueError("YouTube guide unavailable")


def changed_since(article: dict, since: datetime) -> bool:
    for key in ("updated_at", "created_at"):
        if not article.get(key):
            continue
        stamp = datetime.fromisoformat(article[key])
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
        if stamp >= since:
            return True
    return False


def scrape(
    limit: int = 50,
    *,
    since: datetime | None = None,
    known_ids: set[int] | None = None,
) -> list[Document]:
    """Cap initial discovery only. Recheck known articles and include all later changes."""
    known_ids = known_ids or set()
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
            if limit and not known_ids and len(articles) >= limit:
                break
            url = data["next_page"]
            if not url and data.get("page", 1) < data.get("page_count", 1):
                raise ValueError("Incomplete article listing")
        if not limit and expected is None:
            raise ValueError("Incomplete full scan")
        if not url and expected is not None and len(fetched) != expected:
            raise ValueError("Incomplete full scan")
        guide = articles.get(YOUTUBE_ID) or youtube_guide(client)
        articles[guide["id"]] = guide

    if limit:
        selected = known_ids.intersection(articles) | {guide["id"]}
        if known_ids and since is not None:
            # SQLite returns the UTC run start without timezone information.
            if since.tzinfo is None:
                since = since.replace(tzinfo=UTC)
            since = since.replace(microsecond=0)
            selected.update(
                key for key, item in articles.items() if changed_since(item, since)
            )
        for key in articles:
            if len(selected) >= limit:
                break
            selected.add(key)
        articles = {key: item for key, item in articles.items() if key in selected}
    if len(articles) < 30:
        raise ValueError("At least 30 published articles are required")
    return [
        clean(item, sections.get(item.get("section_id"))) for item in articles.values()
    ]
