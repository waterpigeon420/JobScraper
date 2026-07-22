from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_ROOT = Path(__file__).resolve().parents[1]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", BACKEND_ROOT / ".env", ".env"),
        extra="ignore",
    )

    # Database
    database_url: str = "postgresql+asyncpg://user:pass@localhost:5432/jobscout"
    sync_database_url: str = "postgresql://user:pass@localhost:5432/jobscout"

    # DeepSeek query planning
    deepseek_api_key: str = ""
    deepseek_api_base: str = "https://api.deepseek.com"

    # TheirStack
    theirstack_api_key: str = ""

    # Verification
    stale_job_days: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
