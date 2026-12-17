import json
from collections import OrderedDict
from hashlib import sha256
from threading import Lock
from time import monotonic

from sqlmodel import Session, select

from app.db.models import Article, ArticleChunk, AssistantConfig, in_store
from app.services.assistant import article_title

TTL_SECONDS = 300
MAX_ENTRIES = 128
MAX_REPLY_BYTES = 64 * 1024


class ChatCache:
    """Share finalized answers across JSON and streaming requests in this process."""

    def __init__(self):
        self._entries: OrderedDict[bytes, tuple[float, bytes]] = OrderedDict()
        self._lock = Lock()

    @staticmethod
    def key(
        session: Session, config: AssistantConfig, turns: list[dict], client_id: str
    ) -> bytes:
        store = config.file_search_store_name
        inputs = (
            client_id,
            turns,
            config.model_name,
            config.system_prompt,
            store,
            config.embedding_model,
            config.max_tokens_per_chunk,
            config.max_overlap_tokens,
        )
        digest = sha256(json.dumps(inputs, sort_keys=True).encode())
        sources = (
            select(
                Article.external_id,
                Article.slug,
                Article.title,
                Article.source_url,
                Article.content_hash,
                Article.remote_file_id,
                Article.chunk_count,
                ArticleChunk.name,
                ArticleChunk.part,
            )
            .outerjoin(ArticleChunk, ArticleChunk.article_id == Article.id)
            .where(
                Article.sync_status == "synced", in_store(Article.remote_file_id, store)
            )
            .order_by(Article.id, ArticleChunk.name)
        )
        for row in session.exec(sources):
            digest.update(json.dumps(tuple(row)).encode())
        return digest.digest()

    def get(self, key: bytes) -> dict | None:
        with self._lock:
            now = monotonic()
            while self._entries and next(iter(self._entries.values()))[0] <= now:
                self._entries.popitem(last=False)
            entry = self._entries.get(key)
        return json.loads(entry[1]) if entry else None

    def put(self, key: bytes, result: dict) -> None:
        """Accept only finalize_answer outputs. Uncited successes passed classification."""
        if result.keys() != {"content_markdown", "citations"}:
            return
        content = result["content_markdown"]
        citations = result["citations"]
        body = content.partition("\n\nArticle URL: ")[0].strip()
        if not body or (citations and body == article_title(citations[0])):
            return

        payload = json.dumps(result).encode()
        if len(payload) > MAX_REPLY_BYTES:
            return
        with self._lock:
            self._entries[key] = (monotonic() + TTL_SECONDS, payload)
            self._entries.move_to_end(key)
            if len(self._entries) > MAX_ENTRIES:
                self._entries.popitem(last=False)
