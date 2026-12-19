from functools import lru_cache
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./p2p.db"
    policy_path: str = "policies/procurement_v1.yaml"
    app_name: str = "P2P Procurement Agent"
    llm_provider: Literal["fake", "anthropic"] = "fake"
    llm_model: str = "claude-3-5-sonnet-latest"
    anthropic_api_key: str | None = None
    llm_max_tokens: int = 512


@lru_cache
def get_settings() -> Settings:
    return Settings()
