from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Float,
    Index,
    Integer,
    MetaData,
    String,
    Table,
    create_engine,
    event,
    text,
)
from sqlalchemy.pool import StaticPool

from .config import resolve_database_url

metadata = MetaData()
guilds = Table(
    "guilds", metadata, Column("id", String, primary_key=True), Column("settings", JSON, nullable=False)
)
games = Table(
    "games",
    metadata,
    Column("guild_id", String, primary_key=True),
    Column("name", String, primary_key=True),
    Column("role_id", String),
)
parties = Table(
    "parties",
    metadata,
    Column("id", String, primary_key=True),
    Column("guild_id", String, nullable=False, index=True),
    Column("data", JSON, nullable=False),
)
outbox = Table(
    "outbox",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("party_id", String, nullable=False, index=True),
    Column("kind", String, nullable=False),
    Column("payload", JSON, nullable=False),
    Column("created", Float, nullable=False),
    Column("state", String, nullable=False, default="pending"),
    Column("attempts", Integer, nullable=False, default=0),
)


class Database:
    def __init__(self, url=None):
        self.url = resolve_database_url(url)
        if self.url.startswith("sqlite:///") and ":memory:" not in self.url:
            Path(self.url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
        kwargs = {"poolclass": StaticPool} if ":memory:" in self.url else {}
        self.engine = create_engine(
            self.url, connect_args={"check_same_thread": False, "timeout": 30}, **kwargs
        )

        @event.listens_for(self.engine, "connect")
        def setup(conn, record):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA journal_mode=WAL")

    @contextmanager
    def transaction(self):
        with self.engine.connect() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            try:
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise

    def migrate(self):
        from alembic import command
        from alembic.config import Config

        root = Path(__file__).resolve().parent.parent
        config = Config(str(root / "alembic.ini"))
        config.set_main_option("script_location", str(root / "migrations"))
        config.set_main_option("sqlalchemy.url", self.url.replace("%", "%%"))
        config.attributes["database_url"] = self.url
        command.upgrade(config, "head")

    def verify_schema(self):
        with self.engine.connect() as conn:
            conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()


receipts = Table(
    "receipts",
    metadata,
    Column("id", String, primary_key=True),
    Column("party_id", String, nullable=False),
    Column("created", Float, nullable=False),
)

reminders = Table(
    "reminders",
    metadata,
    Column("message_id", String, primary_key=True),
    Column("party_id", String, nullable=False, index=True),
    Column("channel_id", String, nullable=False),
)

team_sessions = Table(
    "team_sessions",
    metadata,
    Column("id", String, primary_key=True),
    Column("guild_id", String, nullable=False),
    Column("owner_id", String, nullable=False),
    Column("active", Boolean, nullable=False),
    Column("data", JSON, nullable=False),
)
Index(
    "ix_active_team_owner",
    team_sessions.c.guild_id,
    team_sessions.c.owner_id,
    unique=True,
    sqlite_where=team_sessions.c.active.is_(True),
)

team_results = Table(
    "team_results",
    metadata,
    Column("id", String, primary_key=True),
    Column("guild_id", String, nullable=False),
    Column("data", JSON, nullable=False),
)
