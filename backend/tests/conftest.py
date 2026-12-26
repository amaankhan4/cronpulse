import os
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any

import psycopg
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
        metrics_port=0,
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
        metrics_enabled=False,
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


def _sync_database_url(settings: Settings) -> str:
    return settings.database_url.get_secret_value().replace(
        "postgresql+psycopg://", "postgresql://", 1
    )


@pytest.fixture
def database(
    test_settings: Settings, migrated_database: None
) -> Callable[[], psycopg.Connection[Any]]:
    def connect() -> psycopg.Connection[Any]:
        return psycopg.connect(_sync_database_url(test_settings), autocommit=True)

    return connect


@pytest.fixture
def clean_database(
    test_settings: Settings,
    migrated_database: None,
    database: Callable[[], psycopg.Connection[Any]],
) -> Iterator[None]:
    def truncate() -> None:
        with database() as connection:
            connection.execute(
                "TRUNCATE TABLE notifications, password_reset_tokens, incidents, "
                "executions, monitors, rate_limit_events, sessions, users RESTART IDENTITY CASCADE"
            )

    truncate()
    yield
    truncate()


@pytest.fixture
def client_factory(
    test_settings: Settings,
    clean_database: None,
) -> Iterator[Callable[[Settings | None], TestClient]]:
    with ExitStack() as stack:

        def factory(settings: Settings | None = None) -> TestClient:
            return stack.enter_context(
                TestClient(
                    create_app(settings or test_settings),
                    raise_server_exceptions=False,
                    **testclient_kwargs(),
                )
            )

        yield factory


@pytest.fixture
def auth_client(
    client_factory: Callable[[Settings | None], TestClient],
) -> TestClient:
    return client_factory()
