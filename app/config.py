from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables and optional .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "ResolveOps Support Agent"
    app_env: Literal["local", "test", "staging", "production"] = "local"
    log_level: str = "INFO"
    database_url: str = "postgresql://resolveops:resolveops_local_dev@localhost:5432/resolveops"
    test_database_url: str = (
        "postgresql://resolveops:resolveops_local_dev@localhost:5432/resolveops_test"
    )
    llm_provider: Literal["mock", "gemini"] = "mock"
    gemini_api_key: str | None = None
    gemini_model: str = "gemini-3.5-flash-lite"
    embedding_provider: Literal["mock", "gemini"] = "mock"
    gemini_embedding_model: str = "gemini-embedding-2"
    embedding_dimensions: int = 1536
    reviewer_api_token: str | None = None


@lru_cache
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
