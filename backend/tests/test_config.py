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
    settings = make_settings(app_env="production")
    assert settings.docs_enabled is False


def test_development_enables_api_docs() -> None:
    settings = make_settings(app_env="development")
    assert settings.docs_enabled is True
