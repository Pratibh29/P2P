from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from p2p.db.schema import init_db
from p2p.workflow.locks import acquire_cost_center_lock


def test_sqlite_cost_center_lock_serializes_writers(tmp_path: Path) -> None:
    engine = create_engine(
        f"sqlite:///{tmp_path / 'lock-test.db'}",
        connect_args={"timeout": 5},
    )
    init_db(engine)
    first_acquired = Event()
    release_first = Event()
    second_acquired = Event()

    def first_writer() -> None:
        with Session(engine) as session:
            acquire_cost_center_lock(session, "CC-100")
            first_acquired.set()
            if not release_first.wait(timeout=5):
                raise TimeoutError("test did not release first writer")
            session.commit()

    def second_writer() -> None:
        if not first_acquired.wait(timeout=5):
            raise TimeoutError("first writer did not acquire the lock")
        with Session(engine) as session:
            acquire_cost_center_lock(session, "CC-100")
            second_acquired.set()
            session.commit()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(first_writer)
        assert first_acquired.wait(timeout=5)
        second = executor.submit(second_writer)
        try:
            assert not second_acquired.wait(timeout=0.1)
        finally:
            release_first.set()
        first.result(timeout=5)
        second.result(timeout=5)

    engine.dispose()
    assert second_acquired.is_set()
