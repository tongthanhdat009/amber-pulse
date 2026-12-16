import pytest
from app.db.models import Article, AssistantConfig, SyncRun, SyncRunItem
from app.db.seed import initialize
from app.db.session import database
from sqlmodel import Session, select


def test_seed(engine, settings):
    with Session(engine) as session:
        config = session.exec(select(AssistantConfig)).one()
        assert (
            config.system_prompt
            == """You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply."""
        )
        config.file_search_store_name = "fileSearchStores/existing"
        session.commit()
    initialize(engine, settings, True)
    initialize(engine, settings, True)
    with Session(engine) as session:
        assert (
            session.exec(select(AssistantConfig)).one().file_search_store_name
            == "fileSearchStores/existing"
        )
        assert len(session.exec(select(Article)).all()) == 3
        assert len(session.exec(select(SyncRun)).all()) == 2
        assert len(session.exec(select(SyncRunItem)).all()) == 6
    settings.app_env = "production"
    with pytest.raises(ValueError):
        initialize(engine, settings, True)


def test_in_memory(settings):
    settings.database_url = "sqlite:///:memory:"
    engine = database(settings)
    initialize(engine, settings)
    with Session(engine) as session:
        assert session.exec(select(AssistantConfig)).one().max_overlap_tokens == 60
