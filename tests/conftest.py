import pytest
from app.config import Settings
from app.db.seed import initialize
from app.db.session import database


@pytest.fixture
def settings(tmp_path, monkeypatch):
    for key in (
        "GEMINI_API_KEY",
        "GOOGLE_API_KEY",
        "API_KEY",
        "DATABASE_URL",
        "GEMINI_STORE_NAME",
        "ADMIN_API_KEY",
        "APP_ENV",
        "ARTICLES_DIR",
        "MAX_ARTICLES",
    ):
        monkeypatch.delenv(key, raising=False)
    return Settings(_env_file=None, data_dir=tmp_path)


@pytest.fixture
def engine(settings):
    engine = database(settings)
    initialize(engine, settings)
    yield engine
    engine.dispose()
