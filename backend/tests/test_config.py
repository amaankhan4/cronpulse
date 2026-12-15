import pytest
from pydantic import ValidationError

from app.core.config import Settings

VALID_DATABASE_URL = "postgresql+psycopg://user:password@localhost:5432/database"


def make_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "_env_file": None,
        "app_env": "test",
        "app_secret_key": "test-only-secret-key-with-at-least-32-characters",
        "database_url": VALID_DATABASE_URL,
    }
    values.update(overrides)
    return Settings(**values)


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
    settings = make_settings(app_env="production", app_base_url="https://cronpulse.example")
    assert settings.docs_enabled is False


def test_development_enables_api_docs() -> None:
    settings = make_settings(app_env="development")
    assert settings.docs_enabled is True


def test_production_requires_https_base_url() -> None:
    with pytest.raises(ValidationError, match="https://"):
        make_settings(app_env="production", app_base_url="http://cronpulse.example")


def test_production_rejects_insecure_cookie_override() -> None:
    with pytest.raises(ValidationError, match="SESSION_COOKIE_SECURE"):
        make_settings(
            app_env="production",
            app_base_url="https://cronpulse.example",
            session_cookie_secure=False,
        )


def test_production_uses_secure_host_cookie_names() -> None:
    settings = make_settings(app_env="production", app_base_url="https://cronpulse.example")
    assert settings.cookie_secure is True
    assert settings.session_cookie_name == "__Host-cronpulse_session"
    assert settings.csrf_cookie_name == "__Host-cronpulse_csrf"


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
