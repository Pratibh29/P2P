from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./p2p.db"
    policy_path: str = "policies/procurement_v1.yaml"
    app_name: str = "P2P Procurement Agent"


@lru_cache
def get_settings() -> Settings:
    return Settings()
