import asyncio
import logging
import re
import time
from collections import defaultdict, deque
from pathlib import Path
from threading import Lock
from time import monotonic

from google import genai
from google.genai import errors, types

from app.config import Settings
from app.db.models import AssistantConfig
from app.services.cleaner import Document, valid_url

STORE_LABEL = "optibot-kb-store"
logger = logging.getLogger("uvicorn.error.optibot")


class ChatQuota:
    """Meter individual Gemini HTTP requests across the two chat transports."""

    def __init__(self, rpm: int = 15):
        self._starts = deque(maxlen=rpm)
        self._lock = Lock()
        self._queue = asyncio.Lock()

    def _delay(self) -> float:
        with self._lock:
            now = monotonic()
            if len(self._starts) == self._starts.maxlen:
                remaining = self._starts[0] + 60.5 - now
                if remaining > 0:
                    return remaining
            self._starts.append(now)
        logger.info("Gemini chat request")
        return 0

    def before_send(self, request):
        deadline = monotonic() + 30
        while delay := self._delay():
            if monotonic() + delay > deadline:
                raise TimeoutError("Gemini quota wait exceeded")
            time.sleep(delay)

    async def before_send_async(self, request):
        async with self._queue:
            while delay := self._delay():
                await asyncio.sleep(delay)


def get_client(settings: Settings, quota: ChatQuota | None = None):
    if not settings.api_key:
        raise ValueError("Gemini key required")
    options = types.HttpOptions(
        timeout=75000, retry_options=types.HttpRetryOptions(attempts=1)
    )
    if quota is not None:
        options.client_args = {"event_hooks": {"request": [quota.before_send]}}
        options.async_client_args = {
            "event_hooks": {"request": [quota.before_send_async]}
        }
    client = genai.Client(
        api_key=settings.api_key.get_secret_value(),
        http_options=options,
    )
    # In google-genai 2.34, Interactions counts attempts=1 as one extra retry.
    # Both transports have their own retry policy and create() has no override.
    client.interactions.sdk_configuration.retry_config = None
    client.aio.interactions.sdk_configuration.retry_config = None
    return client


def _validate_window(size: int, overlap: int) -> None:
    if not 0 <= overlap < size:
        raise ValueError(
            "Chunk overlap must be nonnegative and smaller than the window"
        )


def split_markdown(md: str, size: int = 400, overlap: int = 60) -> list[str]:
    """Slice the original Markdown so whitespace and line breaks survive."""
    _validate_window(size, overlap)
    starts = [word.start() for word in re.finditer(r"\S+", md)]
    if not starts:
        return []
    starts[0] = 0
    chunks = []
    first = 0
    while first + size < len(starts):
        chunks.append(md[starts[first] : starts[first + size]])
        first += size - overlap
    chunks.append(md[starts[first] :])
    return chunks


def metadata(doc: types.Document) -> dict:
    return {field.key: field.string_value for field in doc.custom_metadata or []}


class Store:
    def __init__(self, client, config: AssistantConfig):
        _validate_window(config.max_tokens_per_chunk, config.max_overlap_tokens)
        self.client = client
        self.stores = client.file_search_stores
        self.window = {
            "max_tokens_per_chunk": config.max_tokens_per_chunk,
            "max_overlap_tokens": config.max_overlap_tokens,
        }
        self.name = config.file_search_store_name
        if not self.name:
            target = self.stores.create(
                config={
                    "display_name": STORE_LABEL,
                    "embedding_model": config.embedding_model,
                }
            )
            self.name = target.name
        if not self.name:
            raise ValueError("No store name returned")

    @property
    def window_id(self) -> str:
        return f"{self.window['max_tokens_per_chunk']}:{self.window['max_overlap_tokens']}"

    def chunks(self, md: str) -> list[str]:
        return split_markdown(
            md, self.window["max_tokens_per_chunk"], self.window["max_overlap_tokens"]
        )

    def inventory(self, known_names: set[str]) -> dict[int, list[types.Document]]:
        grouped = defaultdict(list)
        prefix = self.name + "/documents/"
        documents = {
            doc.name: doc
            for doc in self.stores.documents.list(parent=self.name)
            if doc.name and doc.name.startswith(prefix)
        }
        for name in known_names - documents.keys():
            if not name.startswith(prefix):
                continue
            try:
                doc = self.stores.documents.get(name=name)
            except errors.ClientError as exc:
                if exc.code == 404:
                    continue
                raise
            if doc.name != name:
                raise ValueError("Unexpected document returned by Gemini")
            documents[name] = doc
        for doc in documents.values():
            fields = metadata(doc)
            external = fields.get("external_id") or ""
            digest = fields.get("content_hash") or ""
            if not re.fullmatch(r"[1-9][0-9]{0,18}", external) or not digest:
                continue
            if "optibot_store" in fields:
                if (
                    fields["optibot_store"] != self.name
                    or not valid_url(fields.get("source_url"))
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)
                ):
                    continue
            elif doc.name not in known_names:
                continue
            grouped[int(external)].append(doc)
        return grouped

    def upload(self, article: Document, path: Path) -> str:
        fields = {
            "source_url": article.source_url,
            "slug": article.slug,
            "title": article.title,
            "external_id": str(article.external_id),
            "content_hash": article.content_hash,
            "optibot_store": self.name,
        }
        part = re.fullmatch(rf"{re.escape(article.slug)}\.part-([0-9]+)\.md", path.name)
        if part:
            fields["part"] = str(int(part[1]))
            fields["window"] = self.window_id
        config = {
            "display_name": path.name,
            "custom_metadata": [
                {"key": key, "string_value": value} for key, value in fields.items()
            ],
            "chunking_config": {
                "white_space_config": {
                    "max_tokens_per_chunk": 512,
                    "max_overlap_tokens": 0,
                }
            },
        }
        try:
            op = self.stores.upload_to_file_search_store(
                file_search_store_name=self.name, file=path, config=config
            )
        except errors.ClientError as exc:
            if (
                exc.code not in (400, 415)
                or "mime" not in str(exc).lower()
                and exc.code != 415
            ):
                raise
            op = self.stores.upload_to_file_search_store(
                file_search_store_name=self.name,
                file=path,
                config={**config, "mime_type": "text/plain"},
            )
        deadline = time.monotonic() + 120
        while not op.done:
            if time.monotonic() >= deadline:
                raise TimeoutError("Indexing deadline reached")
            time.sleep(2)
            op = self.client.operations.get(op)
        if op.error or not op.response or not op.response.document_name:
            raise RuntimeError("File indexing failed")
        name = op.response.document_name
        if "/" not in name:
            name = f"{self.name}/documents/{name}"
        if not name.startswith(self.name + "/documents/"):
            raise ValueError("Unexpected document parent")
        document = self.stores.documents.get(name=name)
        while document.state == "STATE_PENDING":
            if time.monotonic() >= deadline:
                raise TimeoutError("Indexing deadline reached")
            time.sleep(2)
            document = self.stores.documents.get(name=name)
        if document.name != name or document.state != "STATE_ACTIVE":
            raise RuntimeError("File indexing failed")
        return name

    def delete(self, name: str):
        if not name.startswith(self.name + "/documents/"):
            raise ValueError("Unexpected document parent")
        try:
            self.stores.documents.delete(name=name, config={"force": True})
        except errors.ClientError as exc:
            if exc.code != 404:
                raise

    def stats(self):
        info = self.stores.get(name=self.name)
        return f"activeDocumentsCount: {info.active_documents_count} | sizeBytes: {info.size_bytes}"
