"""Settings, from the environment and then ``.env`` (written by the operator, never by code)."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def _split(names: str) -> list[str]:
    return [name.strip() for name in names.split(",") if name.strip()]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # The bot, and the one chat it answers. Messages from any other chat are ignored.
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: int | None = None
    # Long-poll timeout for getUpdates, in seconds. Connections left idle for longer get dropped.
    telegram_poll_seconds: int = Field(default=25, ge=1, le=60)

    # Both choices are free: Gemini's free tier, or a local model served by Ollama.
    model_provider: Literal["google", "ollama"] = "google"
    google_api_key: SecretStr | None = None
    # Flash models, comma-separated, in order of preference. A request that fails on one model
    # (overloaded, out of quota, timed out) moves on to the next. Google retires model names, or
    # routes them to a newer model; `t2-3po models` lists the ones a key can use.
    gemini_model: str = "gemini-3.5-flash-lite,gemini-3.6-flash"
    gemini_min_interval_seconds: float = Field(default=7.0, ge=0)
    ollama_model: str = "qwen3:4b"
    ollama_base_url: str = "http://localhost:11434/v1"
    # With MODEL_PROVIDER=google, fall back to Ollama when Gemini fails or is rate limited.
    ollama_fallback: bool = False

    # The deployed droids sit side by side with this app.
    apps_dir: Path = Path("..")
    # This app's own state: the SQLite database and dry-run reports.
    state_dir: Path = Path("var")
    # How often to look for new advice and failed runs, in seconds.
    watch_seconds: int = Field(default=60, ge=5)
    dry_run_timeout_seconds: int = Field(default=900, ge=10)

    # Pull requests for accepted suggestions use the gh CLI. Without a token, gh's own login is
    # used; a token here should be limited to the t2-* repos (contents and pull requests).
    github_token: SecretStr | None = None
    gh_path: str = "gh"
    # How often to look for pull requests that are ready to review, in seconds. 0 turns it off.
    pulls_seconds: int = Field(default=300, ge=0)

    # The apps whose merged version bumps `t2-hq auto-deploy` releases and deploys, comma-separated.
    # Empty turns it off.
    auto_deploy: str = "t2-d2,t2-k2,t2-bb8,t2-3po,t2-r2,t2-hq"

    log_level: str = "INFO"

    @field_validator("gemini_model")
    @classmethod
    def _names_a_model(cls, value: str) -> str:
        if not _split(value):
            raise ValueError("GEMINI_MODEL must name at least one model")
        return value

    @field_validator("auto_deploy")
    @classmethod
    def _names_apps(cls, value: str) -> str:
        unknown = set(_split(value)) - {"t2-d2", "t2-k2", "t2-bb8", "t2-3po", "t2-r2", "t2-hq"}
        if unknown:
            raise ValueError(f"AUTO_DEPLOY has unknown apps: {', '.join(sorted(unknown))}")
        return value

    @property
    def auto_deploy_apps(self) -> list[str]:
        return _split(self.auto_deploy)

    @property
    def gemini_models(self) -> list[str]:
        """The Gemini models to try, in order, from the comma-separated ``GEMINI_MODEL``."""
        return _split(self.gemini_model)
