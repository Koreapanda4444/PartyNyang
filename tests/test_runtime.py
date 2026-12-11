from io import StringIO

import pytest
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import inspect

from partyping.db import Database, metadata
from partyping.instance import InstanceLock


def test_migration_matches_declared_schema(service):
    with service.db.engine.connect() as c:
        differences = compare_metadata(MigrationContext.configure(c), metadata)
    assert differences == []


def test_explicit_database_url_overrides_ambient_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{tmp_path / 'unrelated.sqlite3'}")
    db = Database(f"sqlite:///{tmp_path / 'target.sqlite3'}")
    try:
        db.migrate()
        db.verify_schema()
        assert "parties" in inspect(db.engine).get_table_names()
        assert not (tmp_path / "unrelated.sqlite3").exists()
    finally:
        db.engine.dispose()


def test_alembic_roundtrip_and_offline_sql(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", f"sqlite:///{tmp_path / 'nested' / 'test.sqlite3'}")
    command.upgrade(config, "head")
    command.downgrade(config, "base")
    command.upgrade(config, "head")
    stream = StringIO()
    offline = Config("alembic.ini", output_buffer=stream)
    command.upgrade(offline, "head", sql=True)
    assert "CREATE TABLE parties" in stream.getvalue()
    assert "CREATE TABLE reminders" in stream.getvalue()


def test_single_instance_lock_releases(tmp_path):
    url = f"sqlite:///{tmp_path / 'a.sqlite3'}"
    with InstanceLock(url):
        with pytest.raises(SystemExit, match="이미 실행"):
            with InstanceLock(url):
                pass
    with InstanceLock(url):
        pass


def test_missing_token_is_clear(monkeypatch):
    from partyping import __main__

    monkeypatch.setattr(__main__, "load_dotenv", lambda: False)
    monkeypatch.delenv("DISCORD_TOKEN", raising=False)
    with pytest.raises(SystemExit, match="DISCORD_TOKEN이 없습니다"):
        __main__.main()
