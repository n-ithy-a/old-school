from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    # The repository .env sits one level above backend/; a backend/.env takes priority when present.
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), env_ignore_empty=True, extra="ignore")

    database_url: str = "postgresql+psycopg://echo:echo@localhost:5432/echo"
    # Echo's MongoDB container is published on 27018 so it never collides with a locally installed MongoDB.
    mongo_url: str = "mongodb://localhost:27018"

    # Gemini is the only LLM provider: extraction, record linking and Ask.
    gemini_api_key: str | None = None
    gemini_extraction_model: str = "gemini-3.8-flash"
    gemini_judge_model: str = "gemini-3.5-flash-lite"
    # Calls per minute per model; 0 disables pacing. Longer quota waits than the maximum are raised.
    gemini_requests_per_minute: float = 10
    gemini_max_retry_wait: float = 120

    # Secret token -> {"workspace_id": ..., "groups": [...], "admin": bool}. Supplied as JSON in the environment.
    echo_review_tokens: dict[str, dict] = Field(default_factory=dict)
    echo_review_origin: str = "http://localhost:3000"


@lru_cache
def get_settings() -> Settings:
    return Settings()
