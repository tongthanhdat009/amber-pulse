import re
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import normalize
from urllib.parse import urlsplit

from bs4 import BeautifulSoup, Comment
from markdownify import markdownify
from pydantic import BaseModel, PositiveInt, field_validator


def valid_url(url: str) -> bool:
    if not isinstance(url, str) or re.search(r"[\s\\\x00-\x1f]", url):
        return False
    try:
        parts = urlsplit(url)
        return parts.scheme == "https" and parts.netloc.lower() in (
            "support.optisigns.com",
            "optisigns.com",
        )
    except ValueError:
        return False


class Document(BaseModel, frozen=True):
    external_id: PositiveInt
    slug: str
    title: str
    section_name: str | None
    source_url: str
    markdown_content: str
    content_hash: str
    zendesk_updated_at: datetime | None

    @field_validator("source_url")
    @classmethod
    def validate_source(cls, value):
        if not valid_url(value):
            raise ValueError("Unexpected article host")
        return value

    def write(self, directory: Path) -> Path:
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / f"{self.slug}.md"
        with NamedTemporaryFile(
            dir=directory, suffix=".md.tmp", delete_on_close=False
        ) as tmp:
            tmp.write(self.markdown_content.encode())
            tmp.close()
            Path(tmp.name).replace(path)
        return path


def code_language(pre):
    for tag in (pre, pre.find("code")):
        if tag:
            for name in tag.get("class", []):
                if name.startswith(("language-", "lang-")):
                    return name.split("-", 1)[1]
    return ""


def clean(article: dict, section_name: str | None = None) -> Document:
    soup = BeautifulSoup(article["body"], "html.parser")
    for node in soup.select(
        "script,style,iframe,noscript,svg,nav,aside,.breadcrumbs,.breadcrumb,.ad,.ads,.advertisement,[role=navigation]"
    ):
        node.decompose()
    for comment in soup.find_all(string=lambda node: isinstance(node, Comment)):
        comment.extract()
    for h in soup.find_all("h1"):
        h.name = "h2"
    body = markdownify(
        str(soup),
        heading_style="ATX",
        bullets="-",
        code_language_callback=code_language,
    )
    title = " ".join(article["title"].split())
    ascii_title = normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    stem = re.sub("[^a-z0-9]+", "-", ascii_title)[:90].strip("-") or "article"
    url = article["html_url"]
    md = f"# {title}\n\nArticle URL: {url}\n\n{body.strip()}\n".replace(
        "\r\n", "\n"
    ).replace("\r", "\n")
    return Document(
        external_id=article["id"],
        slug=f"{int(article['id'])}-{stem}",
        title=title,
        section_name=section_name,
        source_url=url,
        markdown_content=md,
        content_hash=sha256(md.encode()).hexdigest(),
        zendesk_updated_at=article.get("updated_at"),
    )
