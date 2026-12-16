import runpy

import pytest
from app.config import ROOT
from app.db.models import SyncRun
from app.services.cleaner import clean
from sqlmodel import Session, select


def test_cron_missing_key_and_explicit_prepare(settings, engine, monkeypatch):
    article = clean(
        {
            "id": 1,
            "title": "Guide",
            "body": "Steps",
            "html_url": "https://optisigns.com/guide",
        }
    )
    monkeypatch.setattr("app.config.Settings", lambda: settings)
    monkeypatch.setattr("app.services.sync_pipeline.scrape", lambda n, **kw: [article])
    monkeypatch.setattr("sys.argv", ["main.py", "--trigger", "cron"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")
    assert result.value.code == 1
    path = settings.articles / "1-guide.md"
    assert not path.exists()
    with Session(engine) as session:
        run = session.exec(select(SyncRun)).one()
        assert run.trigger_type == "cron"
        assert run.status == "failed"
        assert run.finished_at and run.error_message

    monkeypatch.setattr("sys.argv", ["main.py", "--trigger", "cron", "--prepare"])
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(ROOT / "main.py"), run_name="__main__")
    assert result.value.code == 0
    assert path.read_text(encoding="utf-8") == article.markdown_content
    with Session(engine) as session:
        assert len(session.exec(select(SyncRun)).all()) == 1
