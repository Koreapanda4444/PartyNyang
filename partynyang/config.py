import os
from pathlib import Path

from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

ROOT = Path(__file__).resolve().parent.parent


def resolve_database_url(value=None):
    configured = value or os.getenv("DATABASE_URL")
    if configured:
        try:
            url = make_url(configured)
        except ArgumentError as error:
            raise ValueError("DATABASE_URL에 올바른 SQLite 주소를 입력하세요.") from error
        if url.get_backend_name() != "sqlite" or not url.database:
            raise ValueError("DATABASE_URL에는 파일 기반 SQLite 경로를 지정하세요.")
        if url.database == ":memory:":
            return str(url)
        path = Path(url.database).expanduser()
        if not path.is_absolute():
            path = ROOT / path
        path = path.resolve()
    else:
        current = ROOT / "data" / "partynyang.sqlite3"
        legacy = ROOT / "data" / "partyping.sqlite3"
        for candidate in (current, legacy):
            if not candidate.exists() and any(
                Path(str(candidate) + suffix).exists() for suffix in ("-wal", "-shm")
            ):
                raise ValueError(
                    "DB 본체 없이 WAL 또는 SHM 파일만 있습니다. 파일을 확인하고 DATABASE_URL을 지정하세요."
                )
        if current.exists() and legacy.exists():
            raise ValueError("기존 DB와 파티냥 DB가 모두 있습니다. 사용할 DB를 DATABASE_URL로 지정하세요.")
        path = legacy if legacy.exists() else current
        url = make_url("sqlite:///")
    if not path.exists() and any(Path(str(path) + suffix).exists() for suffix in ("-wal", "-shm")):
        raise ValueError("지정한 경로에 DB 본체 없이 WAL 또는 SHM 파일만 있습니다. 파일을 먼저 확인하세요.")
    return url.set(database=str(path)).render_as_string(hide_password=False)
