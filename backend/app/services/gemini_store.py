import time
from collections import defaultdict
from math import ceil
from pathlib import Path

from google import genai
from google.genai import errors, types

from app.config import Settings
from app.db.models import AssistantConfig
from app.services.cleaner import Document

STORE_LABEL = "optibot-kb-store"


def get_client(settings: Settings):
    if not settings.api_key:
        raise ValueError("Gemini key required")
    return genai.Client(
        api_key=settings.api_key.get_secret_value(),
        http_options=types.HttpOptions(
            timeout=75000, retry_options=types.HttpRetryOptions(attempts=1)
        ),
    )


def chunk_estimate(md: str, size=400, overlap=60) -> int:
    words = len(md.split())
    return max(1, ceil((words - overlap) / (size - overlap))) if words else 0


def metadata(doc: types.Document) -> dict:
    return {field.key: field.string_value for field in doc.custom_metadata or []}


class Store:
    def __init__(self, client, config: AssistantConfig):
        self.client = client
        self.stores = client.file_search_stores
        self.window = {
            "max_tokens_per_chunk": config.max_tokens_per_chunk,
            "max_overlap_tokens": config.max_overlap_tokens,
        }
        self.name = config.file_search_store_name
        if not self.name:
            target = next(
                (s for s in self.stores.list() if s.display_name == STORE_LABEL), None
            )
            if target is None:
                target = self.stores.create(
                    config={
                        "display_name": STORE_LABEL,
                        "embedding_model": config.embedding_model,
                    }
                )
            self.name = target.name
        if not self.name:
            raise ValueError("No store name returned")

    def inventory(self) -> dict[int, list[types.Document]]:
        grouped = defaultdict(list)
        for doc in self.stores.documents.list(parent=self.name):
            fields = metadata(doc)
            external = fields.get("external_id") or ""
            if (
                external.isdigit()
                and fields.get("content_hash")
                and doc.name
                and doc.name.startswith(self.name + "/documents/")
            ):
                grouped[int(external)].append(doc)
        return grouped

    def upload(self, article: Document, path: Path) -> str:
        config = {
            "display_name": path.name,
            "custom_metadata": [
                {"key": key, "string_value": str(getattr(article, key))}
                for key in (
                    "source_url",
                    "slug",
                    "title",
                    "external_id",
                    "content_hash",
                )
            ],
            "chunking_config": {"white_space_config": self.window},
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
