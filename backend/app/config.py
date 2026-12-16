from pathlib import Path

from pydantic import AliasChoices, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]
PROMPT = """You are OptiBot, the customer-support bot for OptiSigns.com.
• Tone: helpful, factual, concise.
• Only answer using the uploaded docs.
• Max 5 bullet points; else link to the doc.
• Cite up to 3 "Article URL:" lines per reply."""
STARTERS = [
    "How do I add a YouTube video?",
    "How do I set up my first screen?",
    "How do I create a split screen?",
    "How does content caching work?",
]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        extra="ignore",
        env_ignore_empty=True,
        populate_by_name=True,
        hide_input_in_errors=True,
    )
    api_key: SecretStr | None = Field(
        default=None,
        validation_alias=AliasChoices("GEMINI_API_KEY", "GOOGLE_API_KEY", "API_KEY"),
    )
    admin_api_key: SecretStr | None = None
    gemini_store_name: str | None = Field(
        None, pattern=r"^fileSearchStores/[a-zA-Z0-9_-]+$"
    )
    gemini_model: str = "gemini-3.1-flash-lite"
    app_env: str = "development"
    database_url: str | None = Field(default=None, repr=False)
    data_dir: Path = ROOT / "data"
    articles_dir: Path | None = None
    max_articles: int = Field(50, ge=0)
    run_migrations: bool = True

    @property
    def articles(self) -> Path:
        return self.articles_dir or self.data_dir / "articles"
