from app.api import main
from fastapi.testclient import TestClient


def test_ui_links_serve_index_without_masking_assets_or_api(
    settings, tmp_path, monkeypatch
):
    monkeypatch.setattr(main, "ROOT", tmp_path)
    dist = tmp_path / "frontend/dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<main>OptiBot</main>", encoding="utf-8")
    (dist / "assets/app.js").write_text("start()", encoding="utf-8")

    with TestClient(main.create_app(settings), follow_redirects=False) as client:
        for path in (
            "/",
            "/chat",
            "/chat/thread-123",
            "/knowledge-base",
            "/knowledge-base/setup-player",
            "/sync-logs",
        ):
            page = client.get(path)
            assert page.status_code == 200, path
            assert page.headers["content-type"].startswith("text/html")
            assert page.text == "<main>OptiBot</main>"
            head = client.head(path)
            assert head.status_code == 200, path
            assert head.headers["content-length"] == str(len(page.content))
            assert head.content == b""

        assert client.get("/assets/app.js").text == "start()"
        assert client.get("/api/health").json()["database"] == "ok"
        for path in (
            "/unknown",
            "/chat/id/extra",
            "/api/unknown",
            "/assets/missing.js",
        ):
            assert client.get(path).status_code == 404, path
        assert client.post("/chat").status_code == 405


def test_api_without_frontend_build(settings, tmp_path, monkeypatch):
    monkeypatch.setattr(main, "ROOT", tmp_path)
    with TestClient(main.create_app(settings)) as client:
        assert client.get("/api/health").json()["database"] == "ok"
        assert client.get("/").status_code == 404
        assert client.get("/chat/thread-123").status_code == 404
