"""Shared fixtures: a real PostgreSQL schema built by the Alembic migration.

The production target of this ticket is PostgreSQL 16, so the suite runs
against a real database: ``TEST_DATABASE_URL`` (or ``DATABASE_URL``) selects it
and the default is the ``docker compose`` service documented in README:

    docker compose up -d db
    pytest

Every test session also proves the migration applies, because the schema is
created by ``alembic upgrade head`` and never by ``metadata.create_all``.
"""

from __future__ import annotations

import os
import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parents[1]

TEST_DATABASE_URL = (
    os.getenv("TEST_DATABASE_URL")
    or os.getenv("DATABASE_URL")
    or "postgresql+psycopg://refattr:refattr_local_dev@127.0.0.1:55434/refattr"
)
# The application and the Alembic environment both read DATABASE_URL.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

from refattr.config import Settings  # noqa: E402
from refattr.db import make_engine, make_session_factory  # noqa: E402
from refattr.api.main import create_app  # noqa: E402
from refattr.leads import StubLeadDirectory  # noqa: E402

ALL_PERMISSIONS = (
    "ref.report.create,ref.report.read,ref.report.decide,"
    "ref.report.extend,ref.task.run,ref.rule.manage"
)
BASE_NOW = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


class FakeClock:
    """Mutable clock injected into the API so tests control "now"."""

    def __init__(self, value: datetime = BASE_NOW) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def set(self, value: datetime) -> None:
        self.value = value

    def advance(self, **delta: float) -> None:
        self.value = self.value + timedelta(**delta)


@pytest.fixture(scope="session")
def engine() -> Iterator[Engine]:
    eng = make_engine(TEST_DATABASE_URL)
    with eng.begin() as conn:
        conn.execute(text("DROP SCHEMA IF EXISTS public CASCADE"))
        conn.execute(text("CREATE SCHEMA public"))
    alembic_cfg = Config(str(ROOT / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(ROOT / "migrations"))
    alembic_cfg.set_main_option("sqlalchemy.url", TEST_DATABASE_URL)
    command.upgrade(alembic_cfg, "head")
    yield eng
    eng.dispose()


@pytest.fixture(autouse=True)
def clean_database(engine: Engine) -> Iterator[None]:
    tables = (
        "ref_protection_extension",
        "ref_prospect_key",
        "ref_report",
        "ref_rule_version",
        "ref_lead_stub",
        "ref_filer",
    )
    with engine.begin() as conn:
        conn.execute(text(f"TRUNCATE TABLE {', '.join(tables)} CASCADE"))
    yield


@pytest.fixture(scope="session")
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return make_session_factory(engine)


@pytest.fixture()
def session(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    db = session_factory()
    try:
        yield db
    finally:
        db.rollback()
        db.close()


@pytest.fixture(scope="session")
def settings() -> Settings:
    return Settings(
        database_url=TEST_DATABASE_URL,
        phone_hash_salt="test-salt",
        default_protection_days=90,
        default_extension_days=30,
        existing_customer_churn_months=12,
        existing_customer_follow_up_days=60,
    )


@pytest.fixture()
def org_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture()
def site_id() -> uuid.UUID:
    return uuid.uuid4()


@pytest.fixture()
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture(scope="session")
def app(settings: Settings):
    return create_app(settings, lead_directory=StubLeadDirectory())


@pytest.fixture()
def client(app, clock: FakeClock, org_id: uuid.UUID, site_id: uuid.UUID) -> Iterator[TestClient]:
    app.state.clock = clock
    headers = {
        "X-Org-Id": str(org_id),
        "X-Site-Id": str(site_id),
        "X-Actor-Id": str(uuid.uuid4()),
        "X-Permissions": ALL_PERMISSIONS,
    }
    with TestClient(app, headers=headers) as test_client:
        test_client.org_headers = headers  # type: ignore[attr-defined]
        yield test_client


@pytest.fixture()
def lead_directory() -> StubLeadDirectory:
    return StubLeadDirectory()
