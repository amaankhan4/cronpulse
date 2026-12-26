import pytest
from pydantic import ValidationError

from app.core.config import Settings

VALID_DATABASE_URL = "postgresql+psycopg://user:password@localhost:5432/database"
PRODUCTION_SMTP = {
    "email_backend": "smtp",
    "smtp_host": "smtp.example.com",
    "smtp_from_email": "alerts@example.com",
}


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "app_secret_key": "test-only-secret-key-with-at-least-32-characters",
        "database_url": VALID_DATABASE_URL,
    }
    values.update(overrides)
    return Settings(**values)


def make_production_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "app_env": "production",
        "app_base_url": "https://cronpulse.example",
        **PRODUCTION_SMTP,
    }
    values.update(overrides)
    return make_settings(**values)


def test_short_secret_key_is_rejected() -> None:
    with pytest.raises(ValidationError, match="APP_SECRET_KEY"):
        make_settings(app_secret_key="too-short")


def test_non_psycopg_database_url_is_rejected() -> None:
    with pytest.raises(ValidationError, match="postgresql\\+psycopg"):
        make_settings(database_url="postgresql://user:password@localhost/database")


def test_base_url_is_normalized() -> None:
    settings = make_settings(app_base_url="https://example.com/")
    assert settings.app_base_url == "https://example.com"


def test_production_disables_api_docs() -> None:
    settings = make_production_settings()
    assert settings.docs_enabled is False


def test_development_enables_api_docs() -> None:
    settings = make_settings(app_env="development")
    assert settings.docs_enabled is True


def test_production_requires_https_base_url() -> None:
    with pytest.raises(ValidationError, match="https://"):
        make_production_settings(app_base_url="http://cronpulse.example")


def test_production_rejects_insecure_cookie_override() -> None:
    with pytest.raises(ValidationError, match="SESSION_COOKIE_SECURE"):
        make_production_settings(session_cookie_secure=False)


def test_production_uses_secure_host_cookie_names() -> None:
    settings = make_production_settings()
    assert settings.cookie_secure is True
    assert settings.session_cookie_name == "__Host-cronpulse_session"
    assert settings.csrf_cookie_name == "__Host-cronpulse_csrf"


def test_production_rejects_console_email_backend() -> None:
    with pytest.raises(ValidationError, match="EMAIL_BACKEND must be smtp in production"):
        make_settings(
            app_env="production",
            app_base_url="https://cronpulse.example",
            email_backend="console",
        )


def test_production_rejects_unencrypted_smtp() -> None:
    with pytest.raises(ValidationError, match="SMTP_SECURITY must use TLS in production"):
        make_production_settings(smtp_security="none")


def test_smtp_backend_requires_host_from_and_credentials_together() -> None:
    with pytest.raises(ValidationError, match="SMTP_HOST is required"):
        make_settings(email_backend="smtp", smtp_from_email="alerts@example.com")
    with pytest.raises(ValidationError, match="SMTP_FROM_EMAIL is required"):
        make_settings(email_backend="smtp", smtp_host="smtp.example.com")
    with pytest.raises(ValidationError, match="SMTP_USERNAME and SMTP_PASSWORD"):
        make_settings(
            email_backend="smtp",
            smtp_host="smtp.example.com",
            smtp_from_email="alerts@example.com",
            smtp_username="mailer",
        )
    with pytest.raises(ValidationError, match="SMTP_USERNAME and SMTP_PASSWORD"):
        make_settings(
            email_backend="smtp",
            smtp_host="smtp.example.com",
            smtp_from_email="alerts@example.com",
            smtp_password="secret",
        )


def test_smtp_config_validation_rejects_injection_and_reports_configured() -> None:
    with pytest.raises(ValidationError, match="SMTP_HOST"):
        make_settings(smtp_host="smtp.example.com\r\nHELLO")
    with pytest.raises(ValidationError, match="SMTP_FROM_EMAIL"):
        make_settings(smtp_from_email="alerts@example.com\r\nBcc: victim@example.com")
    with pytest.raises(ValidationError, match="SMTP_FROM_EMAIL"):
        make_settings(smtp_from_email="not-an-email")

    smtp = make_settings(
        email_backend="smtp",
        smtp_host="smtp.example.com",
        smtp_from_email="Alerts@Example.com",
        smtp_username="mailer",
        smtp_password="app-password",
    )
    assert smtp.smtp_from_email == "Alerts@example.com"
    assert smtp.smtp_configured is True
    assert "app-password" not in repr(smtp)
    assert make_settings().smtp_configured is False


def test_app_name_rejects_control_characters() -> None:
    with pytest.raises(ValidationError, match="APP_NAME"):
        make_settings(app_name="CronPulse\r\nBcc: x@example.com")


def test_development_uses_local_cookie_names() -> None:
    settings = make_settings(app_env="development")
    assert settings.cookie_secure is False
    assert settings.session_cookie_name == "cronpulse_session"
    assert settings.csrf_cookie_name == "cronpulse_csrf"


def test_allowed_origin_omits_base_path() -> None:
    settings = make_settings(app_base_url="https://cronpulse.example/app")
    assert settings.allowed_origin == "https://cronpulse.example"


def test_invalid_trusted_proxy_cidr_is_rejected() -> None:
    with pytest.raises(ValidationError, match="TRUSTED_PROXY_CIDRS"):
        make_settings(trusted_proxy_cidrs="not-a-network")


def test_trusted_proxy_networks_are_parsed() -> None:
    settings = make_settings(trusted_proxy_cidrs="10.0.0.0/8, 2001:db8:ffff::/48")

    assert len(settings.trusted_proxy_networks) == 2


def test_hardening_settings_have_safe_defaults() -> None:
    settings = make_settings()

    assert settings.max_monitors_per_user == 100
    assert 30 <= settings.password_reset_ttl_minutes <= 60
    assert settings.password_reset_ttl_minutes == 45
    assert settings.forgot_password_email_rate_limit == 3
    assert settings.forgot_password_ip_rate_limit == 10
    assert settings.reset_password_ip_rate_limit == 10
    assert settings.execution_retention_days == 30
    assert settings.retention_interval_seconds == 3600
    assert settings.heartbeat_token_burst == 30
    assert settings.heartbeat_token_rate_limit_per_minute == 120
    assert settings.heartbeat_ip_burst == 120
    assert settings.heartbeat_ip_rate_limit_per_minute == 600
    assert settings.heartbeat_rate_limit_max_keys == 10_000
    assert settings.metrics_enabled is True
    assert settings.metrics_host == "0.0.0.0"  # noqa: S104 - default binds internal port
    assert settings.metrics_port == 9100
    assert settings.graceful_shutdown_seconds == 20


def test_hardening_setting_bounds_are_validated() -> None:
    with pytest.raises(ValidationError):
        make_settings(max_monitors_per_user=0)
    with pytest.raises(ValidationError):
        make_settings(password_reset_ttl_minutes=29)
    with pytest.raises(ValidationError):
        make_settings(password_reset_ttl_minutes=61)
    with pytest.raises(ValidationError):
        make_settings(execution_retention_days=0)
    with pytest.raises(ValidationError):
        make_settings(execution_retention_days=366)
    with pytest.raises(ValidationError):
        make_settings(retention_interval_seconds=9)
    with pytest.raises(ValidationError):
        make_settings(metrics_port=65_536)
    with pytest.raises(ValidationError, match="METRICS_HOST"):
        make_settings(metrics_host=" ")
    with pytest.raises(ValidationError, match="METRICS_HOST"):
        make_settings(metrics_host="bad host")
    with pytest.raises(ValidationError):
        make_settings(graceful_shutdown_seconds=0)
    with pytest.raises(ValidationError):
        make_settings(heartbeat_token_burst=0)
    with pytest.raises(ValidationError):
        make_settings(heartbeat_rate_limit_max_keys=99)

    configured = make_settings(
        max_monitors_per_user=250,
        password_reset_ttl_minutes=30,
        execution_retention_days=7,
        metrics_port=0,
        graceful_shutdown_seconds=30,
    )
    assert configured.max_monitors_per_user == 250
    assert configured.password_reset_ttl_minutes == 30
    assert configured.execution_retention_days == 7
    assert configured.metrics_port == 0
    assert configured.graceful_shutdown_seconds == 30
