import argparse
import re
from collections.abc import AsyncIterator
from contextlib import aclosing
from dataclasses import dataclass, field

from google.genai._interactions import APIStatusError, APITimeoutError
from sqlmodel import Session, select

from app.config import Settings
from app.db.models import Article, ArticleChunk, AssistantConfig, in_store
from app.db.seed import config_row
from app.db.session import database
from app.services.cleaner import valid_url
from app.services.gemini_store import get_client

CITATION = re.compile(r"(?im)^[ \t>*•-]*Article URL:.*$")
ARTICLE_SUFFIX = re.compile(r"(?:\.part-[0-9]{4,})?\.md\Z")
ARTICLE_LINK = re.compile(r"""https://[^\s)<>"'\]*`]+""")


@dataclass
class Sources:
    urls: list[str] = field(default_factory=list)
    filenames: list[str] = field(default_factory=list)

    def annotations(self, refs):
        for ref in refs or []:
            if ref.type == "file_citation":
                url = (ref.custom_metadata or {}).get("source_url")
                if url:
                    self.urls.append(url)
                if ref.file_name:
                    self.filenames.append(ref.file_name)

    def grounding(self, metadata):
        if not metadata:
            return
        for chunk in metadata.grounding_chunks or []:
            context = chunk.retrieved_context
            if not context:
                continue
            if context.title:
                self.filenames.append(context.title)
            self.urls.extend(
                item.string_value
                for item in context.custom_metadata or []
                if item.key == "source_url" and item.string_value
            )


def interaction_options(config: AssistantConfig, turns: list[dict]):
    return {
        "model": config.model_name,
        "store": False,
        "system_instruction": config.system_prompt,
        "input": [
            {
                "type": "user_input" if turn["role"] == "user" else "model_output",
                "content": [{"type": "text", "text": turn["content"]}],
            }
            for turn in turns
        ],
        "generation_config": {"thinking_level": "low"},
        "timeout": 25,
        "tools": [
            {
                "type": "file_search",
                "file_search_store_names": [config.file_search_store_name],
            }
        ],
    }


def generate_options(config: AssistantConfig, turns: list[dict]):
    return {
        "model": config.model_name,
        "contents": [
            {"role": turn["role"], "parts": [{"text": turn["content"]}]}
            for turn in turns
        ],
        "config": {
            "system_instruction": config.system_prompt,
            "tools": [
                {
                    "file_search": {
                        "file_search_store_names": [config.file_search_store_name]
                    }
                }
            ],
            "thinking_config": {"thinking_level": "LOW"},
            "http_options": {"timeout": 45000},
        },
    }


def can_retry(exc):
    return isinstance(exc, APITimeoutError) or exc.status_code in (502, 503, 504)


def answer(
    client, session: Session, config: AssistantConfig, message: str, history: list[dict]
):
    turns = [*history, {"role": "user", "content": message}]
    sources = Sources()
    try:
        reply = client.interactions.create(**interaction_options(config, turns))
    except (APIStatusError, APITimeoutError) as exc:
        if not can_retry(exc):
            raise
        result = client.models.generate_content(**generate_options(config, turns))
        if not result.candidates:
            raise ValueError("No candidate")
        sources.grounding(result.candidates[0].grounding_metadata)
        content = result.text or ""
    else:
        texts = []
        for step in reply.steps or []:
            if step.type != "model_output":
                continue
            for part in step.content or []:
                if part.type == "text":
                    texts.append(part.text or "")
                    sources.annotations(part.annotations)
        content = "\n".join(texts)
    return finalize_answer(session, config, content, sources)


async def stream_text(
    client, config: AssistantConfig, turns: list[dict], sources: Sources
) -> AsyncIterator[str]:
    started = False
    outputs = set()
    try:
        stream = await client.interactions.create(
            stream=True, **interaction_options(config, turns)
        )
        async with stream:
            async for event in stream:
                if (
                    event.event_type == "step.start"
                    and event.step.type == "model_output"
                ):
                    outputs.add(event.index)
                elif event.event_type == "step.delta" and event.index in outputs:
                    delta = event.delta
                    if delta.type == "text" and delta.text:
                        started = True
                        yield delta.text
                    elif delta.type == "text_annotation_delta":
                        sources.annotations(delta.annotations)
                elif event.event_type == "interaction.completed":
                    if event.interaction.status == "completed":
                        return
                    raise ValueError("Incomplete Gemini response")
                elif event.event_type == "error":
                    raise ValueError("Gemini stream failed")
        raise ValueError("Gemini stream ended early")
    except (APIStatusError, APITimeoutError) as exc:
        # Replaying a prompt after a visible delta would splice two different answers.
        if started or not can_retry(exc):
            raise

    stream = await client.models.generate_content_stream(
        **generate_options(config, turns)
    )
    async with aclosing(stream):
        async for chunk in stream:
            if not chunk.candidates:
                continue
            candidate = chunk.candidates[0]
            sources.grounding(candidate.grounding_metadata)
            if chunk.text:
                yield chunk.text
            if candidate.finish_reason == "STOP":
                return
    raise ValueError("Incomplete Gemini response")


def finalize_answer(
    session: Session, config: AssistantConfig, content: str, sources: Sources
):
    urls = sources.urls.copy()
    filenames = sources.filenames
    if not content.strip():
        raise ValueError("No answer")
    # Gemini also cites inline Markdown links without a standalone Article URL line.
    urls.extend(link.rstrip(".,;:!?") for link in ARTICLE_LINK.findall(content))
    content = CITATION.sub("", content).strip()
    slugs = [ARTICLE_SUFFIX.sub("", name) for name in filenames]
    urls = list(dict.fromkeys(url.partition("#")[0] for url in urls if valid_url(url)))
    rows = session.exec(
        select(Article).where(
            Article.sync_status == "synced",
            in_store(Article.remote_file_id, config.file_search_store_name),
            (Article.source_url.in_(urls))
            | (Article.slug.in_(slugs))
            | (Article.remote_file_id.in_(filenames))
            | Article.id.in_(
                select(ArticleChunk.article_id).where(ArticleChunk.name.in_(filenames))
            ),
        )
    ).all()
    by_url = {row.source_url: row for row in rows if valid_url(row.source_url)}
    citations = [
        {"url": url, "slug": by_url[url].slug, "title": by_url[url].title}
        for url in dict.fromkeys([*urls, *by_url])
        if url in by_url
    ][:3]
    for citation in citations:
        content += "\n\nArticle URL: " + citation["url"]
    return {"content_markdown": content, "citations": citations}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("question")
    args = parser.parse_args()
    settings = Settings()
    with Session(database(settings)) as session:
        config = config_row(session)
        if not config or not config.file_search_store_name or not settings.api_key:
            raise SystemExit("Run a sync with a Gemini key first.")
        with get_client(settings) as client:
            print(
                answer(client, session, config, args.question, [])["content_markdown"]
            )
            docs = client.file_search_stores.documents.list(
                parent=config.file_search_store_name
            )
            print("Indexed documents:")
            for doc in docs:
                print(doc.state, doc.display_name)


if __name__ == "__main__":
    main()
