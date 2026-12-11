from pathlib import Path

from .config import resolve_database_url


class InstanceLock:
    def __init__(self, database_url):
        database_url = resolve_database_url(database_url)
        if not database_url.startswith("sqlite:///") or ":memory:" in database_url:
            raise ValueError("실행에는 파일 기반 SQLite URL이 필요합니다.")
        self.path = Path(database_url.removeprefix("sqlite:///") + ".lock")
        self.handle = None

    def __enter__(self):
        import os

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = self.path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self.handle.seek(0)
                if self.handle.read(1) == b"":
                    self.handle.write(b"0")
                    self.handle.flush()
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            self.handle.close()
            self.handle = None
            raise SystemExit("같은 DB를 사용하는 PartyNyang이 이미 실행 중입니다.") from exc
        return self

    def __exit__(self, *args):
        if self.handle:
            self.handle.close()
