import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from p2p.db.seed import seed
from p2p.domain.clock import Clock
from p2p.workflow.locks import acquire_cost_center_lock

_DATABASE_URL = os.getenv("P2P_TEST_POSTGRES_URL")


@pytest.mark.skipif(
    not _DATABASE_URL,
    reason="set P2P_TEST_POSTGRES_URL to a disposable PostgreSQL test database",
)
def test_postgres_migrations_seed_and_advisory_lock() -> None:
    assert _DATABASE_URL is not None
    if not _DATABASE_URL.startswith("postgresql+psycopg://"):
        pytest.fail("P2P_TEST_POSTGRES_URL must use postgresql+psycopg://")

    admin_engine = create_engine(_DATABASE_URL)
    schema = f"p2p_test_{uuid4().hex}"
    test_engine: Engine | None = None
    created_schema = False
    try:
        with admin_engine.begin() as connection:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            created_schema = True

        test_engine = create_engine(
            _DATABASE_URL,
            connect_args={"options": f"-c search_path={schema}"},
        )
        project_root = Path(__file__).resolve().parents[1]
        alembic_config = Config(str(project_root / "alembic.ini"))
        with test_engine.connect() as connection:
            alembic_config.attributes["connection"] = connection
            command.upgrade(alembic_config, "head")
            assert connection.execute(
                text("SELECT to_regclass('purchase_requests')")
            ).scalar_one() == "purchase_requests"
            command.downgrade(alembic_config, "base")
            command.upgrade(alembic_config, "head")

        with Session(test_engine) as session:
            seed(session, Clock())
            assert session.execute(
                text("SELECT COUNT(*) FROM principals")
            ).scalar_one() >= 3

        _assert_advisory_lock_serializes(test_engine)
    finally:
        if test_engine is not None:
            test_engine.dispose()
        if created_schema:
            with admin_engine.begin() as connection:
                connection.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        admin_engine.dispose()


def _assert_advisory_lock_serializes(engine: Engine) -> None:
    first_acquired = Event()
    release_first = Event()
    second_acquired = Event()

    def first_writer() -> None:
        with Session(engine) as session:
            acquire_cost_center_lock(session, "CC-100")
            first_acquired.set()
            if not release_first.wait(timeout=10):
                raise TimeoutError("test did not release first PostgreSQL lock")
            session.commit()

    def second_writer() -> None:
        if not first_acquired.wait(timeout=10):
            raise TimeoutError("first PostgreSQL writer did not acquire the lock")
        with Session(engine) as session:
            acquire_cost_center_lock(session, "CC-100")
            second_acquired.set()
            session.commit()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(first_writer)
        assert first_acquired.wait(timeout=10)
        second = executor.submit(second_writer)
        try:
            assert not second_acquired.wait(timeout=0.1)
        finally:
            release_first.set()
        first.result(timeout=10)
        second.result(timeout=10)

    assert second_acquired.is_set()
