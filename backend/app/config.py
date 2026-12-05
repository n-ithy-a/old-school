from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # The repository .env sits one level above backend/; a backend/.env takes priority when present.
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), env_ignore_empty=True, extra="ignore")

    database_url: str = "postgresql+psycopg://echo:echo@localhost:5432/echo"

    # Gemini is the provider for extraction, record linking and Ask.
    gemini_api_key: str | None = None
    gemini_extraction_model: str = "gemini-3.8-flash"
    gemini_judge_model: str = "gemini-3.5-flash-lite"

    # Retained for the Anthropic adapter in app.llm.client; unused unless an Anthropic SDK is supplied.
    anthropic_api_key: str | None = None
    anthropic_sonnet_model: str = "claude-sonnet-5-5"
    anthropic_haiku_model: str = "claude-haiku-5-5"

    # Secret token -> {"workspace_id": ..., "groups": [...], "admin": bool}. Supplied as JSON in the environment.
    echo_review_tokens: dict[str, dict] = Field(default_factory=dict)
    echo_review_origin: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
