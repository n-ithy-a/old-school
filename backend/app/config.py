from functools import lru_cache
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), env_ignore_empty=True, extra="ignore")

    database_url: str = "postgresql+psycopg://echo:echo@localhost:5432/echo"
    gemini_api_key: str | None = None
    gemini_api_key_fallback: str | None = None
    gemini_extraction_model: str = "gemini-3.5-flash"
    gemini_judge_model: str = "gemini-3.5-flash-lite"
    gemini_analogy_model: str = "gemini-3.5-flash-lite"
    echo_review_tokens: dict[str, dict[str, Any]] = Field(default_factory=dict)
    echo_mongo_uris: dict[str, str] = Field(default_factory=dict)
    echo_review_origin: str = "http://localhost:3000"
    github_webhook_secret: str | None = None
    github_token: str | None = None
    github_analogy_repos: dict[str, dict[str, Any]] = Field(default_factory=dict)


@lru_cache
def get_settings() -> Settings:
    return Settings()

