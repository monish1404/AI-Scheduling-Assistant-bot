from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings, read from environment variables or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "SmartSchedule AI"
    environment: str = "development"
    database_url: str = (
        "postgresql+asyncpg://smartschedule:smartschedule@localhost:5432/smartschedule"
    )
    cors_origins: list[str] = ["http://localhost:5173"]

    # Filled in by later milestones.
    anthropic_api_key: str = ""
    google_client_id: str = ""
    google_client_secret: str = ""


@lru_cache
def get_settings() -> Settings:
    return Settings()
