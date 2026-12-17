import json

from app.db.models import Article
from app.db.seed import config_row
from app.services.assistant import answer
from app.services.cleaner import clean
from app.services.gemini_store import Store, get_client
from pydantic import SecretStr
from sqlmodel import Session


def test_sdk_roundtrip(settings, engine, respx_mock):
    settings.api_key = SecretStr("offline")
    doc = clean(
        {
            "id": 42,
            "title": "Example",
            "body": "hello " * 400 + "last",
            "html_url": "https://optisigns.com/help",
        }
    )
    target = "https://generativelanguage.googleapis.com/upload/v1beta/mock"
    store_name = "fileSearchStores/demo"
    remote_name = store_name + "/documents/a"
    respx_mock.get(url__regex=r".*/fileSearchStores/demo/documents/a$").respond(
        json={"name": remote_name, "state": "STATE_ACTIVE"}
    )
    upload = respx_mock.post(url__regex=r".*:uploadToFileSearchStore.*").respond(
        json={}, headers={"x-goog-upload-url": target}
    )
    contents = respx_mock.post(target).respond(
        json={"done": True, "response": {"parent": store_name, "documentName": "a"}},
        headers={"x-goog-upload-status": "final"},
    )
    interaction = respx_mock.post(url__regex=r".*/interactions.*").respond(
        json={
            "id": "test",
            "object": "interaction",
            "status": "completed",
            "steps": [
                {
                    "type": "model_output",
                    "content": [
                        {
                            "type": "text",
                            "text": "Example answer",
                            "annotations": [
                                {
                                    "type": "file_citation",
                                    "custom_metadata": {
                                        "source_url": doc.source_url,
                                        "content_hash": doc.content_hash,
                                    },
                                }
                            ],
                        }
                    ],
                }
            ],
        }
    )
    with Session(engine) as session, get_client(settings) as client:
        config = config_row(session)
        config.file_search_store_name = store_name
        store = Store(client, config)
        path = doc.write(settings.articles).with_suffix(".part-0001.md")
        first, second = store.chunks(doc.markdown_content)
        assert second.endswith("last\n")
        path.write_bytes(first.encode())
        name = store.upload(doc, path)
        assert name == remote_name
        content = contents.calls.last.request.content
        assert content == first.encode()
        assert len(content.split()) == 400
        assert b"last" not in content
        body = json.loads(upload.calls.last.request.content)
        assert body["chunkingConfig"]["white_space_config"] == {
            "max_tokens_per_chunk": 512,
            "max_overlap_tokens": 0,
        }
        fields = {item["key"]: item["string_value"] for item in body["customMetadata"]}
        assert fields["part"] == "1"
        assert fields["window"] == "400:60"
        assert fields["content_hash"] == doc.content_hash
        respx_mock.get(url__regex=r".*/fileSearchStores/demo/documents.*").respond(
            json={
                "documents": [
                    {
                        "name": name,
                        "state": "STATE_ACTIVE",
                        "customMetadata": body["customMetadata"],
                    }
                ]
            }
        )
        recovered = Store(client, config).inventory(set())
        assert recovered[doc.external_id][0].name == name
        session.add(
            Article(**doc.model_dump(), sync_status="synced", remote_file_id=name)
        )
        session.commit()
        reply = answer(
            client,
            session,
            config,
            "How?",
            [
                {"role": "user", "content": "setup"},
                {"role": "model", "content": "ready"},
            ],
        )
        assert reply["citations"][0]["url"] == doc.source_url
        request = json.loads(interaction.calls.last.request.content)
        assert request["store"] is False
        assert request["system_instruction"] == config.system_prompt
        assert [step["type"] for step in request["input"]] == [
            "user_input",
            "model_output",
            "user_input",
        ]


def test_busy_interactions_preserves_file_search(settings, engine, respx_mock):
    settings.api_key = SecretStr("offline")
    store_name = "fileSearchStores/demo"
    respx_mock.post(url__regex=r".*/interactions.*").respond(
        503, json={"error": {"message": "busy", "code": "service_unavailable"}}
    )
    fallback = respx_mock.post(url__regex=r".*:generateContent.*").respond(
        json={
            "candidates": [
                {
                    "content": {"role": "model", "parts": [{"text": "See the guide."}]},
                    "finishReason": "STOP",
                    "groundingMetadata": {
                        "groundingChunks": [
                            {
                                "retrievedContext": {
                                    "title": "42-example.md",
                                    "documentName": store_name + "/documents/a",
                                }
                            }
                        ]
                    },
                }
            ]
        }
    )
    with Session(engine) as session, get_client(settings) as client:
        config = config_row(session)
        config.file_search_store_name = store_name
        doc = clean(
            {
                "id": 42,
                "title": "Example",
                "body": "hello",
                "html_url": "https://optisigns.com/help",
            }
        )
        session.add(
            Article(
                **doc.model_dump(),
                sync_status="synced",
                remote_file_id=store_name + "/documents/a",
            )
        )
        session.commit()
        result = answer(
            client,
            session,
            config,
            "How?",
            [
                {"role": "user", "content": "setup"},
                {"role": "model", "content": "ready"},
            ],
        )
        assert result["citations"][0]["url"] == doc.source_url
        body = json.loads(fallback.calls.last.request.content)
        assert body["tools"][0]["fileSearch"]["file_search_store_names"] == [store_name]
        assert body["systemInstruction"]["parts"][0]["text"] == config.system_prompt
        assert [turn["role"] for turn in body["contents"]] == ["user", "model", "user"]
