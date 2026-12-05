from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CACHE_DIR = str(Path(__file__).resolve().parents[1] / ".cache" / "llm")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), env_ignore_empty=True, extra="ignore")

    database_url: str = "postgresql+psycopg://echo:echo@localhost:5432/echo_final"
    # gemini | xai. When unset: xai if XAI_API_KEY is present, otherwise gemini.
    llm_provider: str | None = None
    xai_api_key: str | None = None
    xai_base_url: str = "https://api.x.ai/v1"
    xai_extraction_model: str = "grok-4.3"
    xai_judge_model: str = "grok-4.3"
    xai_analogy_model: str = "grok-4.3"
    gemini_api_key: str | None = None
    gemini_base_url: str = "https://generativelanguage.googleapis.com/v1beta"
    gemini_extraction_model: str = "gemini-3.5-flash-lite"
    gemini_judge_model: str = "gemini-3.5-flash"
    gemini_analogy_model: str = "gemini-3.5-flash-lite"
    # Comma-separated models tried in order when a model's daily free-tier quota is exhausted.
    gemini_fallback_models: str = "gemini-3.1-flash-lite,gemini-3.1-flash-lite-preview,gemini-3-flash-preview,gemma-4-31b-it,gemma-4-26b-a4b-it"
    # Calls per minute per model (0 disables pacing); 429 waits longer than the maximum are raised.
    gemini_requests_per_minute: float = 14
    gemini_max_retry_wait: float = 300
    # Every model response is cached on disk by hash(model + prompt). Set to "off" to disable.
    llm_cache_dir: str = DEFAULT_CACHE_DIR
    echo_review_tokens: dict[str, dict[str, Any]] = Field(default_factory=dict)
    echo_mongo_uris: dict[str, str] = Field(default_factory=dict)
    echo_review_origin: str = "http://localhost:3000"
    github_webhook_secret: str | None = None
    github_token: str | None = None
    github_analogy_repos: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @property
    def provider(self) -> str:
        if self.llm_provider in {"gemini", "xai"}:
            return self.llm_provider
        return "xai" if self.xai_api_key else "gemini"

    @property
    def provider_label(self) -> str:
        return "Google Gemini" if self.provider == "gemini" else "xAI Grok"

    @property
    def llm_api_key(self) -> str | None:
        return self.gemini_api_key if self.provider == "gemini" else self.xai_api_key

    @property
    def extraction_model(self) -> str:
        return self.gemini_extraction_model if self.provider == "gemini" else self.xai_extraction_model

    @property
    def judge_model(self) -> str:
        return self.gemini_judge_model if self.provider == "gemini" else self.xai_judge_model

    @property
    def analogy_model(self) -> str:
        return self.gemini_analogy_model if self.provider == "gemini" else self.xai_analogy_model


@lru_cache
def get_settings() -> Settings:
    return Settings()
