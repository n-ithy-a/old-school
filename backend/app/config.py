from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://echo:echo@localhost:5432/echo"
    anthropic_api_key: str | None = None
    anthropic_sonnet_model: str = "claude-sonnet-5-5"
    anthropic_haiku_model: str = "claude-haiku-5-5"


@lru_cache
def get_settings() -> Settings:
    return Settings()

