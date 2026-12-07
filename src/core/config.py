"""Environment settings via pydantic-settings."""

from typing import Annotated

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: Annotated[
        str,
        Field(description="Display name of the FastAPI application."),
    ] = "FastAPI Template"
    API_V1_PREFIX: Annotated[
        str,
        Field(description="URL path prefix for all v1 API endpoints."),
    ] = "/api/v1"
    DEBUG: Annotated[
        bool,
        Field(description="Enable FastAPI debug mode and detailed tracebacks."),
    ] = False
    CORS_ORIGINS: Annotated[
        list[str],
        Field(description="Allowed origins for Cross-Origin Resource Sharing (CORS)."),
    ] = ["*"]


settings = Settings()
