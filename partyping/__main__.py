import logging
import os

from dotenv import load_dotenv


def main():
    load_dotenv()
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    token = os.getenv("DISCORD_TOKEN")
    if not token:
        raise SystemExit("DISCORD_TOKEN이 없습니다. .env.example을 .env로 복사하고 토큰을 설정하세요.")
    from partyping.bot import PartyPingBot
    from partyping.db import Database
    from partyping.instance import InstanceLock

    db = Database()
    with InstanceLock(db.url):
        db.migrate()
        PartyPingBot(db).run(token, log_handler=None)


if __name__ == "__main__":
    main()
