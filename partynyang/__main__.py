import logging
import os

from dotenv import load_dotenv

from .config import ROOT


def main():
    load_dotenv(ROOT / ".env")
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN이 없습니다. .env.example을 .env로 복사하고 토큰을 설정하세요.")
    from partynyang.bot import PartyNyang
    from partynyang.db import Database
    from partynyang.instance import InstanceLock

    try:
        db = Database()
    except ValueError as error:
        raise SystemExit(str(error)) from error
    try:
        with InstanceLock(db.url):
            db.migrate()
            PartyNyang(db).run(token, log_handler=None)
    finally:
        db.engine.dispose()


if __name__ == "__main__":
    main()
