from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """App settings, read from environment variables or a local .env file."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "AI Scheduling Assistant"
    environment: str = "development"
    database_url: str = "postgresql+asyncpg://scheduler:scheduler@localhost:5432/scheduler"
    cors_origins: list[str] = ["http://localhost:5173"]

    # Where the browser reaches the app. In dev the Vite server proxies /api to FastAPI,
    # so the OAuth redirect and the session cookie both live on this origin.
    public_url: str = "http://localhost:5173"

    # Signs the session cookie. Must be set to a long random value outside development.
    session_secret: str = "dev-only-change-me"
    # Fernet key that encrypts OAuth tokens at rest. Generate with:
    #   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
    token_encryption_key: str = ""

    google_client_id: str = ""
    google_client_secret: str = ""

    # Claude. The SDK also accepts ANTHROPIC_API_KEY directly from the environment.
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-opus-5-5"
    # low | medium | high | xhigh | max. Scheduling chat is short, tool-driven turns.
    anthropic_effort: str = "medium"
    agent_max_steps: int = 8

    # How often the background job prepares reminders for upcoming events. 0 turns it off
    # (tests do this; with several API workers, run it in only one of them).
    reminder_sync_seconds: int = 60

    # Slack bot (optional). Bot token (xoxb-) plus either an app-level token (xapp-) for
    # Socket Mode, which needs no public URL, or the signing secret for HTTP events at
    # /api/slack/events.
    slack_bot_token: str = ""
    slack_app_token: str = ""
    slack_signing_secret: str = ""

    @property
    def slack_enabled(self) -> bool:
        return bool(self.slack_bot_token and (self.slack_app_token or self.slack_signing_secret))

    # Built React app to serve (the production Docker image sets this). Empty in dev,
    # where Vite serves the frontend.
    static_dir: str = ""

    @field_validator("database_url")
    @classmethod
    def _async_driver(cls, url: str) -> str:
        # Hosts like Render, Railway and Heroku hand out postgres:// URLs; use asyncpg.
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+asyncpg://" + url[len(prefix) :]
        return url

    @property
    def google_redirect_uri(self) -> str:
        return f"{self.public_url.rstrip('/')}/api/auth/google/callback"

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
