import pytest

from partyping.db import Database
from partyping.domain import Actor
from partyping.service import Service


@pytest.fixture
def service(tmp_path):
    db = Database(f"sqlite:///{tmp_path / 'test.sqlite3'}")
    db.migrate()
    yield Service(db, clock=lambda: 2000000000.0)
    db.engine.dispose()


@pytest.fixture
def host():
    return Actor("1", "10")


@pytest.fixture
def party(service, host):
    return service.create(host, "20", "게임", "모집", 4)
