from functools import lru_cache
from ipaddress import IPv4Network, IPv6Network, ip_network
from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from email_validator import EmailNotValidError, validate_email
from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
PROJECT_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Environment-backed application settings.

    Production configuration intentionally has no secret defaults. Missing or invalid
    configuration must fail startup rather than run with insecure fallbacks.
    """

    model_config = SettingsConfigDict(
        env_file=(PROJECT_DIR / ".env", BACKEND_DIR / ".env"),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    app_name: str = "CronPulse"
    app_env: Literal["development", "test", "production"] = "development"
    app_base_url: str = "http://localhost:8000"
    app_secret_key: SecretStr
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"

    api_host: str = "0.0.0.0"  # noqa: S104 - required for containers
    api_port: int = Field(default=8000, ge=1, le=65535)

    database_url: SecretStr
    db_pool_size: int = Field(default=10, ge=1, le=100)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_pool_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    db_pool_recycle_seconds: int = Field(default=1800, ge=60)
    db_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    db_statement_timeout_ms: int = Field(default=5000, ge=100, le=120_000)
    db_lock_timeout_ms: int = Field(default=2000, ge=100, le=60_000)
    db_idle_in_transaction_timeout_ms: int = Field(default=30_000, ge=1_000, le=600_000)

    session_ttl_days: int = Field(default=14, ge=1, le=90)
    session_cookie_secure: bool | None = None
    max_request_body_bytes: int = Field(default=64 * 1024, ge=1024, le=1024 * 1024)
    max_monitors_per_user: int = Field(default=100, ge=1, le=10_000)
    auth_rate_window_seconds: int = Field(default=15 * 60, ge=60, le=24 * 60 * 60)
    login_email_rate_limit: int = Field(default=5, ge=1, le=100)
    login_ip_rate_limit: int = Field(default=20, ge=1, le=1_000)
    register_ip_rate_limit: int = Field(default=10, ge=1, le=1_000)
    forgot_password_email_rate_limit: int = Field(default=3, ge=1, le=100)
    forgot_password_ip_rate_limit: int = Field(default=10, ge=1, le=1_000)
    reset_password_ip_rate_limit: int = Field(default=10, ge=1, le=1_000)
    password_reset_ttl_minutes: int = Field(default=45, ge=30, le=60)
    trusted_proxy_cidrs: str = ""

    heartbeat_token_rate_limit_per_minute: int = Field(default=120, ge=1, le=100_000)
    heartbeat_token_burst: int = Field(default=30, ge=1, le=10_000)
    heartbeat_ip_rate_limit_per_minute: int = Field(default=600, ge=1, le=100_000)
    heartbeat_ip_burst: int = Field(default=120, ge=1, le=10_000)
    heartbeat_rate_limit_max_keys: int = Field(default=10_000, ge=100, le=1_000_000)

    alert_cooldown_seconds: int = Field(default=300, ge=0, le=86_400)
    worker_poll_interval_seconds: float = Field(default=5.0, ge=1.0, le=60.0)
    worker_batch_size: int = Field(default=500, ge=1, le=500)
    execution_retention_days: int = Field(default=30, ge=1, le=365)
    retention_interval_seconds: int = Field(default=3600, ge=10, le=86_400)

    metrics_enabled: bool = True
    metrics_host: str = "0.0.0.0"  # noqa: S104 - internal container port, never published
    metrics_port: int = Field(default=9100, ge=0, le=65_535)
    graceful_shutdown_seconds: int = Field(default=20, ge=1, le=120)

    email_backend: Literal["console", "smtp"] = "console"
    smtp_host: str = ""
    smtp_port: int = Field(default=587, ge=1, le=65_535)
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"
    smtp_username: str = ""
    smtp_password: SecretStr | None = None
    smtp_from_email: str = ""
    smtp_timeout_seconds: int = Field(default=10, ge=1, le=60)
    notification_max_attempts: int = Field(default=5, ge=1, le=10)
    notification_stale_lock_seconds: int = Field(default=300, ge=30, le=86_400)
    notification_retention_days: int = Field(default=30, ge=1, le=365)
    outbox_poll_interval_seconds: float = Field(default=5.0, ge=1.0, le=60.0)
    outbox_batch_size: int = Field(default=20, ge=1, le=100)

    @field_validator("app_name")
    @classmethod
    def validate_app_name(cls, value: str) -> str:
        name = value.strip()
        if not name:
            raise ValueError("APP_NAME cannot be empty")
        if len(name) > 100:
            raise ValueError("APP_NAME must be at most 100 characters")
        if any(ord(char) < 32 or ord(char) == 127 for char in name):
            raise ValueError("APP_NAME cannot contain control characters")
        return name

    @field_validator("app_secret_key")
    @classmethod
    def validate_secret_key(cls, value: SecretStr) -> SecretStr:
        if len(value.get_secret_value()) < 32:
            raise ValueError("APP_SECRET_KEY must be at least 32 characters")
        return value

    @field_validator("database_url")
    @classmethod
    def validate_database_url(cls, value: SecretStr) -> SecretStr:
        url = value.get_secret_value()
        if not url.startswith("postgresql+psycopg://"):
            raise ValueError("DATABASE_URL must use the postgresql+psycopg:// scheme")
        return value

    @field_validator("app_base_url")
    @classmethod
    def validate_base_url(cls, value: str) -> str:
        if not value.startswith(("http://", "https://")):
            raise ValueError("APP_BASE_URL must start with http:// or https://")
        return value.rstrip("/")

    @field_validator("metrics_host")
    @classmethod
    def validate_metrics_host(cls, value: str) -> str:
        host = value.strip()
        if not host:
            raise ValueError("METRICS_HOST cannot be empty")
        if len(host) > 255 or any(char.isspace() for char in host):
            raise ValueError("METRICS_HOST must be a hostname or IP address")
        return host

    @field_validator("trusted_proxy_cidrs")
    @classmethod
    def validate_trusted_proxy_cidrs(cls, value: str) -> str:
        for item in value.split(","):
            if item.strip():
                try:
                    ip_network(item.strip(), strict=False)
                except ValueError as exc:
                    raise ValueError(f"Invalid TRUSTED_PROXY_CIDRS entry: {item.strip()}") from exc
        return value

    @field_validator("smtp_host")
    @classmethod
    def validate_smtp_host(cls, value: str) -> str:
        host = value.strip()
        if len(host) > 255:
            raise ValueError("SMTP_HOST must be at most 255 characters")
        if any(char in host for char in ("\r", "\n", "\x00", "\t", " ")):
            raise ValueError("SMTP_HOST must be a single hostname without control characters")
        return host

    @field_validator("smtp_username")
    @classmethod
    def validate_smtp_username(cls, value: str) -> str:
        username = value.strip()
        if len(username) > 320:
            raise ValueError("SMTP_USERNAME must be at most 320 characters")
        if any(char in username for char in ("\r", "\n", "\x00")):
            raise ValueError("SMTP_USERNAME cannot contain control characters")
        return username

    @field_validator("smtp_from_email")
    @classmethod
    def validate_smtp_from_email(cls, value: str) -> str:
        candidate = value.strip()
        if not candidate:
            return ""
        if any(char in candidate for char in ("\r", "\n", "\x00")):
            raise ValueError("SMTP_FROM_EMAIL cannot contain control characters")
        try:
            validated = validate_email(candidate, check_deliverability=False)
        except EmailNotValidError as exc:
            raise ValueError("SMTP_FROM_EMAIL must be a valid email address") from exc
        return validated.normalized

    @model_validator(mode="after")
    def validate_production_security(self) -> Settings:
        password = self.smtp_password_value
        if self.email_backend == "smtp":
            if not self.smtp_host:
                raise ValueError("SMTP_HOST is required when EMAIL_BACKEND is smtp")
            if not self.smtp_from_email:
                raise ValueError("SMTP_FROM_EMAIL is required when EMAIL_BACKEND is smtp")
            if bool(self.smtp_username) != bool(password):
                raise ValueError("SMTP_USERNAME and SMTP_PASSWORD must be set together")
        if self.app_env != "production":
            return self
        if not self.app_base_url.startswith("https://"):
            raise ValueError("APP_BASE_URL must use https:// in production")
        if self.session_cookie_secure is False:
            raise ValueError("SESSION_COOKIE_SECURE cannot be disabled in production")
        if self.email_backend != "smtp":
            raise ValueError("EMAIL_BACKEND must be smtp in production")
        if self.smtp_security == "none":
            raise ValueError("SMTP_SECURITY must use TLS in production")
        return self

    @property
    def docs_enabled(self) -> bool:
        return self.app_env != "production"

    @property
    def cookie_secure(self) -> bool:
        if self.session_cookie_secure is not None:
            return self.session_cookie_secure
        return self.app_env == "production"

    @property
    def session_cookie_name(self) -> str:
        prefix = "__Host-" if self.app_env == "production" else ""
        return f"{prefix}cronpulse_session"

    @property
    def csrf_cookie_name(self) -> str:
        prefix = "__Host-" if self.app_env == "production" else ""
        return f"{prefix}cronpulse_csrf"

    @property
    def session_ttl_seconds(self) -> int:
        return self.session_ttl_days * 24 * 60 * 60

    @property
    def allowed_origin(self) -> str:
        parts = urlsplit(self.app_base_url)
        return f"{parts.scheme}://{parts.netloc}"

    @property
    def trusted_proxy_networks(self) -> tuple[IPv4Network | IPv6Network, ...]:
        return tuple(
            ip_network(item.strip(), strict=False)
            for item in self.trusted_proxy_cidrs.split(",")
            if item.strip()
        )

    @property
    def smtp_password_value(self) -> str:
        if self.smtp_password is None:
            return ""
        return self.smtp_password.get_secret_value()

    @property
    def smtp_configured(self) -> bool:
        return (
            self.email_backend == "smtp"
            and bool(self.smtp_host)
            and bool(self.smtp_from_email)
            and (not self.smtp_username or bool(self.smtp_password_value))
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
