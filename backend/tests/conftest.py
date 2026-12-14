import os
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.core.platform import compatible_loop_factory
from app.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]
TEST_SECRET_KEY = "test-only-secret-key-with-at-least-32-characters"
DEFAULT_TEST_DATABASE_URL = (
    "postgresql+psycopg://cronpulse:cronpulse_dev_password@localhost:5432/cronpulse_test"
)


@pytest.fixture(scope="session")
def test_settings() -> Settings:
    return Settings(
        _env_file=None,
        app_env="test",
        app_secret_key=TEST_SECRET_KEY,
        database_url=os.getenv("TEST_DATABASE_URL", DEFAULT_TEST_DATABASE_URL),
        log_level="INFO",
    )


@pytest.fixture(scope="session")
def migrated_database(test_settings: Settings) -> None:
    """Apply migrations to the dedicated test database once per session."""

    env = os.environ.copy()
    env.update(
        {
            "APP_ENV": "test",
            "APP_SECRET_KEY": TEST_SECRET_KEY,
            "DATABASE_URL": test_settings.database_url.get_secret_value(),
            "LOG_LEVEL": "WARNING",
        }
    )
    result = subprocess.run(  # noqa: S603 - fixed executable and arguments
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    if result.returncode != 0:
        pytest.fail(
            "Could not migrate the test database. Is PostgreSQL running and is "
            "TEST_DATABASE_URL correct?\n"
            f"stdout:\n{result.stdout}\n"
            f"stderr:\n{result.stderr}"
        )


@pytest.fixture
def test_app(test_settings: Settings) -> FastAPI:
    app = create_app(test_settings)

    @app.get("/test/validation", include_in_schema=False)
    async def validation_route(q: int) -> dict[str, int]:
        return {"q": q}

    @app.get("/test/items/{secret}", include_in_schema=False)
    async def templated_route(secret: str) -> dict[str, str]:
        return {"secret": secret}

    @app.get("/test/http-error", include_in_schema=False)
    async def http_error_route() -> None:
        raise HTTPException(status_code=409, detail="Test conflict")

    @app.get("/test/unhandled", include_in_schema=False)
    async def unhandled_route() -> None:
        raise RuntimeError("sensitive internal detail")

    return app


def testclient_kwargs() -> dict[str, Any]:
    loop_factory = compatible_loop_factory()
    if loop_factory is None:
        return {}
    return {"backend_options": {"loop_factory": loop_factory}}


@pytest.fixture
def client(test_app: FastAPI) -> Iterator[TestClient]:
    with TestClient(
        test_app,
        raise_server_exceptions=False,
        **testclient_kwargs(),
    ) as test_client:
        yield test_client


@pytest.fixture
def unavailable_db_client() -> Iterator[TestClient]:
    settings = Settings(
        _env_file=None,
        app_env="test",
        app_secret_key=TEST_SECRET_KEY,
        database_url=("postgresql+psycopg://cronpulse:not-the-real-password@127.0.0.1:1/cronpulse"),
        db_connect_timeout_seconds=1,
        log_level="WARNING",
    )
    with TestClient(
        create_app(settings),
        raise_server_exceptions=False,
        **testclient_kwargs(),
    ) as test_client:
        yield test_client


@pytest.fixture
def ready_client(
    test_settings: Settings,
    migrated_database: None,
) -> Iterator[TestClient]:
    with TestClient(
        create_app(test_settings),
        raise_server_exceptions=False,
        **testclient_kwargs(),
    ) as test_client:
        yield test_client
