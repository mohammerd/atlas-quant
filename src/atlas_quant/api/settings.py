"""Environment-driven settings for the Atlas API."""
from __future__ import annotations

from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings loaded from ATLAS_* variables and Neon-managed auth variables."""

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
    market_data_redis_url: SecretStr | None = None
    cors_origins: tuple[str, ...] = ()
    neon_auth_base_url: str | None = Field(default=None, validation_alias="NEON_AUTH_BASE_URL")
    neon_auth_jwks_url: str | None = Field(default=None, validation_alias="NEON_AUTH_JWKS_URL")
    allowed_user_emails: str = ""
    open_registration: bool = False
    exchange_encryption_key: SecretStr | None = None
    cron_secret: SecretStr | None = Field(default=None, validation_alias="CRON_SECRET")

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

    @field_validator("market_data_redis_url")
    @classmethod
    def validate_market_data_redis_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value().strip()
        parsed = urlparse(raw)
        if parsed.scheme not in {"redis", "rediss"} or not parsed.hostname or parsed.fragment:
            raise ValueError("ATLAS_MARKET_DATA_REDIS_URL must be a redis:// or rediss:// URL")
        return value

    @field_validator("cron_secret")
    @classmethod
    def validate_cron_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and len(value.get_secret_value()) < 32:
            raise ValueError("CRON_SECRET must contain at least 32 characters")
        return value

    @field_validator("exchange_encryption_key")
    @classmethod
    def validate_exchange_encryption_key(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None:
            return None
        raw = value.get_secret_value()
        if len(raw) != 64:
            raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY must be 64 hexadecimal characters")
        try:
            decoded = bytes.fromhex(raw)
        except ValueError:
            raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY must be hexadecimal") from None
        if len(decoded) != 32:
            raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY must decode to 32 bytes")
        return value

    @field_validator("neon_auth_base_url", "neon_auth_jwks_url")
    @classmethod
    def validate_neon_auth_urls(cls, value: str | None) -> str | None:
        if value is None:
            return None
        candidate = value.strip()
        parsed = urlparse(candidate)
        if (
            not candidate
            or parsed.scheme != "https"
            or not parsed.netloc
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError("Neon Auth URLs must be absolute HTTPS URLs")
        return candidate.rstrip("/")

    @field_validator("allowed_user_emails")
    @classmethod
    def normalize_allowed_user_emails(cls, value: str) -> str:
        addresses = [item.strip().lower() for item in value.split(",") if item.strip()]
        if any("@" not in item or item.startswith("@") or item.endswith("@") for item in addresses):
            raise ValueError("ATLAS_ALLOWED_USER_EMAILS must contain valid email addresses")
        return ",".join(dict.fromkeys(addresses))

    @model_validator(mode="after")
    def validate_production_configuration(self) -> Settings:
        if self.environment == "production":
            if self.database_url is None:
                raise ValueError("ATLAS_DATABASE_URL is required in production")
            if not self.database_url.get_secret_value().startswith("postgresql"):
                raise ValueError("production database must use PostgreSQL")
            if not self.neon_auth_base_url or not self.neon_auth_jwks_url:
                raise ValueError(
                    "NEON_AUTH_BASE_URL and NEON_AUTH_JWKS_URL are required in production"
                )
            if self.exchange_encryption_key is None:
                raise ValueError("ATLAS_EXCHANGE_ENCRYPTION_KEY is required in production")
            if not self.allowed_user_email_set and not self.open_registration:
                raise ValueError(
                    "Configure ATLAS_ALLOWED_USER_EMAILS or explicitly enable "
                    "ATLAS_OPEN_REGISTRATION"
                )
            for origin in self.cors_origins:
                if not origin.startswith("https://"):
                    raise ValueError("production CORS origins must use HTTPS")
        return self

    @property
    def allowed_user_email_set(self) -> frozenset[str]:
        """Return normalized email addresses for invite-only admission mode."""
        return frozenset(
            item.strip().lower()
            for item in self.allowed_user_emails.split(",")
            if item.strip()
        )

    @property
    def neon_auth_issuer(self) -> str | None:
        """Return the origin Neon Auth uses as the JWT issuer."""
        if self.neon_auth_base_url is None:
            return None
        parsed = urlparse(self.neon_auth_base_url)
        if not parsed.scheme or not parsed.netloc:
            return None
        return f"{parsed.scheme}://{parsed.netloc}"

    @property
    def exchange_encryption_key_value(self) -> str | None:
        """Return the encryption key only to the internal credential vault."""
        return self.exchange_encryption_key.get_secret_value() if self.exchange_encryption_key else None

    @property
    def database_url_value(self) -> str | None:
        """Return the URL only for internal engine construction."""
        return self.database_url.get_secret_value() if self.database_url else None

    @property
    def market_data_redis_url_value(self) -> str | None:
        """Return the shared stream URL only to internal market-data clients."""
        return self.market_data_redis_url.get_secret_value() if self.market_data_redis_url else None
