"""Environment-driven settings for the Atlas API."""
from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings loaded from ATLAS_* environment variables or a local .env file."""

    model_config = SettingsConfigDict(
        env_prefix="ATLAS_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        populate_by_name=True,
    )

    environment: Literal["development", "test", "production"] = Field(
        default="development",
        validation_alias="ATLAS_ENV",
    )
    database_url: SecretStr | None = None
    cors_origins: tuple[str, ...] = ()

    @field_validator("cors_origins")
    @classmethod
    def validate_cors_origins(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        normalized: list[str] = []
        for value in values:
            candidate = value.strip().rstrip("/")
            parsed = urlparse(candidate)
            if (
                not candidate
                or candidate == "*"
                or parsed.scheme not in {"http", "https"}
                or not parsed.netloc
                or parsed.path
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "CORS origins must be explicit HTTP(S) origins; wildcards are forbidden"
                )
            if candidate not in normalized:
                normalized.append(candidate)
        return tuple(normalized)

    @model_validator(mode="after")
    def validate_production_configuration(self) -> Settings:
        if self.environment == "production":
            if self.database_url is None:
                raise ValueError("ATLAS_DATABASE_URL is required in production")
            if not self.database_url.get_secret_value().startswith("postgresql"):
                raise ValueError("production database must use PostgreSQL")
            for origin in self.cors_origins:
                if not origin.startswith("https://"):
                    raise ValueError("production CORS origins must use HTTPS")
        return self

    @property
    def database_url_value(self) -> str | None:
        """Return the URL only for internal engine construction."""
        return self.database_url.get_secret_value() if self.database_url else None
