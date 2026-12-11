import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

from partyping.bot import PartyPingBot
from partyping.db import Database
from partyping.domain import Actor, check_teams
from partyping.presenter import Presenter
from partyping.service import Service


def test_full_state_survives_new_database_connection(service, host):
    p = service.create(host, "20", "게임", "모집", 6, reminder_enabled=True)
    for user in range(1, 8):
        service.execute(p.id, Actor(str(user), "10"), "join", request_id=f"join-{user}")
    service.execute(p.id, host, "deputy_add", user="2")
    service.execute(p.id, host, "group_add", users=["1", "2", "3"])
    p = service.execute(p.id, host, "team_form", count=3, size=2, mode="balance")
    team = next(n for n, t in enumerate(p.teams) if "1" in t)
    service.execute(p.id, host, "team_lock", user="1", team=team)
    service.execute(p.id, host, "team_confirm")
    service.execute(p.id, host, "voice", channel="88")
    service.execute(p.id, host, "ready_start")
    service.execute(p.id, host, "ready", request_id="ready-once")
    service.message_state(p.id, message_id="42")
    service.record_reminder(p.id, "99", "20")
    before = service.get(p.id).dump()
    service.db.engine.dispose()
    db = Database(service.db.url)
    try:
        db.migrate()
        restarted = Service(db, service.clock)
        restarted.restore()
        after = restarted.get(p.id)
        assert after.dump() == before
        assert after.waiting == ["7"] and after.voice == {"common": "88"}
        assert after.deputies == ["2"] and after.team_confirmed
        assert restarted.reminder_history(p.id)[0]["message_id"] == "99"
        assert restarted.execute(p.id, host, "ready", request_id="ready-once").ready == ["1"]
        check_teams(after)
    finally:
        db.engine.dispose()


def test_bulk_deleted_originals_stop_only_matching_recruitment(service, host):
    p = service.create(host, "20", "게임", "모집", 4)
    other = service.create(host, "20", "게임", "다른 모집", 4)
    service.message_state(p.id, message_id="123")
    service.message_state(other.id, message_id="124")

    async def run():
        bot = PartyPingBot(service.db)
        bot.service = service
        bot.presenter = Presenter(bot)
        bot.presenter.delete_reminder = AsyncMock()
        await bot.on_raw_bulk_message_delete(SimpleNamespace(guild_id=10, message_ids={123, 999}))
        assert service.get(p.id).phase == "cancelled"
        assert service.get(other.id).active
        bot.presenter.delete_reminder.assert_awaited_once()
        await bot.close()

    asyncio.run(run())


def test_deleted_recruitment_channel_cleans_reminders_in_other_channel(service, host):
    p = service.create(host, "20", "게임", "모집", 4)
    service.message_state(p.id, message_id="123")
    service.record_reminder(p.id, "456", "30")

    async def run():
        bot = PartyPingBot(service.db)
        bot.service = service
        bot.presenter = Presenter(bot)
        bot.presenter.delete_reminder = AsyncMock(return_value=False)
        await bot.on_guild_channel_delete(SimpleNamespace(id=20, guild=SimpleNamespace(id=10)))
        stored = service.get(p.id)
        assert not stored.active and not stored.accepting
        assert stored.dirty  # 권한 복구 후 남은 리마인더 정리를 재시도한다.
        bot.presenter.delete_reminder.assert_awaited_once()
        await bot.close()

    asyncio.run(run())
