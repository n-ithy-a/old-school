from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CACHE_DIR = str(Path(__file__).resolve().parents[1] / ".cache" / "llm")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=("../.env", ".env"), env_ignore_empty=True, extra="ignore")

    database_url: str = "postgresql+psycopg://echo:echo@localhost:5432/echo_final"
    # Groq is the only default/live provider. Legacy providers require explicit selection.
    llm_provider: str = "groq"
    groq_api_key: str | None = None
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Main model: drafting, extraction, judging. Fast model: query rewrite and claim verification.
    groq_model_main: str = "openai/gpt-oss-120b"
    groq_model_fast: str = "openai/gpt-oss-20b"
    # Per-minute throttling is waited out up to this many seconds; longer waits mean the daily limit is reached.
    groq_max_throttle_wait: float = 20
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
    # GitHub issues as evidence: the repo to follow (owner/name) and the background sync interval.
    github_repo: str | None = None
    github_sync_minutes: float = 5
    github_analogy_repos: dict[str, dict[str, Any]] = Field(default_factory=dict)

    @property
    def provider(self) -> str:
        value = (self.llm_provider or "groq").strip().lower()
        if value not in {"groq", "gemini", "xai"}:
            raise ValueError(f"LLM_PROVIDER must be groq, gemini or xai (got {value!r})")
        return value

    @property
    def provider_label(self) -> str:
        return {"groq": "Groq", "gemini": "Google Gemini", "xai": "xAI Grok"}[self.provider]

    @property
    def llm_api_key(self) -> str | None:
        return {"groq": self.groq_api_key, "gemini": self.gemini_api_key, "xai": self.xai_api_key}[self.provider]

    def _pick(self, groq: str, gemini: str, xai: str) -> str:
        return {"groq": groq, "gemini": gemini, "xai": xai}[self.provider]

    @property
    def extraction_model(self) -> str:
        return self._pick(self.groq_model_main, self.gemini_extraction_model, self.xai_extraction_model)

    @property
    def judge_model(self) -> str:
        return self._pick(self.groq_model_main, self.gemini_judge_model, self.xai_judge_model)

    @property
    def analogy_model(self) -> str:
        return self._pick(self.groq_model_main, self.gemini_analogy_model, self.xai_analogy_model)

    @property
    def fast_model(self) -> str:
        """Query rewrite and claim verification."""
        return self._pick(self.groq_model_fast, self.gemini_judge_model, self.xai_judge_model)


@lru_cache
def get_settings() -> Settings:
    return Settings()
