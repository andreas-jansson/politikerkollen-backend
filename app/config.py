from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parent.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=ROOT / ".env", extra="ignore")

    database_url: str = ""
    environment: str = "development"
    cors_origins: str = "http://localhost:3001"
    raw_data_dir: Path = Path("data/raw")
    requests_per_second: float = 4
    http_timeout: float = 90
    user_agent: str = "politikerkollen/0.1"

    @property
    def raw_dir(self) -> Path:
        return self.raw_data_dir if self.raw_data_dir.is_absolute() else ROOT / self.raw_data_dir


@lru_cache
def get_settings() -> Settings:
    return Settings()
