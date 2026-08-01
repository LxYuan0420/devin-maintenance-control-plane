"""Typed, immutable settings loaded from the process environment."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

SERVICE_VERSION = "0.1.0"

TRIGGER_LABEL = "devin-remediate"
SAFETY_LABEL = "low-risk"


class Settings(BaseSettings):
    """Configuration for the maintenance control plane.

    Values come from environment variables only. Secrets are never logged or
    returned by any endpoint.
    """

    model_config = SettingsConfigDict(frozen=True, extra="ignore")

    devin_api_key: str = Field(default="")
    devin_org_id: str = Field(default="")
    devin_api_base_url: str = Field(default="https://api.devin.ai")
    webhook_secret: str = Field(default="")
    target_repository: str = Field(default="")
    task_db_path: str = Field(default="/data/tasks.db")
    estimated_engineer_hours_per_task: float = Field(default=2.0)
    app_env: str = Field(default="production")
    poll_interval_seconds: int = Field(default=30)

    @property
    def is_development(self) -> bool:
        return self.app_env.lower() == "development"

    @property
    def devin_configured(self) -> bool:
        return bool(self.devin_api_key and self.devin_org_id)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
