import os
from collections.abc import Generator
from urllib.parse import urlparse

import pytest
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.orm import Session

from alembic import command
from app.config import get_settings
from app.db import session as db_session
from app.main import app


def _assert_test_database_url(url: str) -> None:
    db_name = urlparse(url).path.lstrip("/")
    if not db_name.endswith("_test"):
        raise RuntimeError(
            f"Refusing to run tests against non-test database {db_name!r}. "
            "TEST_DATABASE_URL must point to a database ending with '_test'."
        )


@pytest.fixture(autouse=True)
def force_mock_embeddings(monkeypatch: pytest.MonkeyPatch) -> Generator[None, None, None]:
    """Always use mock embeddings in tests, regardless of local .env settings."""
    monkeypatch.setenv("EMBEDDING_PROVIDER", "mock")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    get_settings.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()


@pytest.fixture(scope="session", autouse=True)
def configure_test_database() -> Generator[None, None, None]:
    """Bind SQLAlchemy, FastAPI get_db, and Alembic strictly to TEST_DATABASE_URL."""
    os.environ["EMBEDDING_PROVIDER"] = "mock"
    get_settings.cache_clear()
    settings = get_settings()
    test_url = settings.test_database_url
    _assert_test_database_url(test_url)

    test_engine = db_session.create_db_engine(test_url)
    original_engine = db_session.engine

    # Point shared engine & sessionmaker (already imported by tests) to the test DB.
    db_session.engine = test_engine
    db_session.SessionLocal.configure(bind=test_engine)

    # Confirm actual connected DB ends with _test.
    with test_engine.connect() as conn:
        active_db = conn.execute(text("SELECT current_database()")).scalar_one()
        if not active_db.endswith("_test"):
            raise RuntimeError(f"Connected to non-test database {active_db!r}; aborting tests.")

    # Run migrations against the test database.
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", db_session.normalize_database_url(test_url))
    command.upgrade(alembic_cfg, "head")

    def _override_get_db() -> Generator[Session, None, None]:
        db = db_session.SessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[db_session.get_db] = _override_get_db

    try:
        yield
    finally:
        app.dependency_overrides.pop(db_session.get_db, None)
        db_session.engine = original_engine
        db_session.SessionLocal.configure(bind=original_engine)
        test_engine.dispose()
