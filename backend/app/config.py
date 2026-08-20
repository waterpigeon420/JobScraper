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

    # Hugging Face / local embeddings
    # Used only when downloading a gated or private embedding model. Keep this
    # value in .env; it is never written to the embedding cache or reports.
    hf_token: str = ""
    # "auto" uses CUDA when PyTorch can access an NVIDIA GPU and otherwise
    # falls back to CPU. Set this to "cpu" to explicitly disable GPU use.
    embedding_device: str = "auto"
    embedding_batch_size: int = 32

    # Verification
    stale_job_days: int = 60


@lru_cache
def get_settings() -> Settings:
    return Settings()
