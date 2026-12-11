import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord
from sqlalchemy import select

from partyping.db import outbox
from partyping.domain import Actor
from partyping.interactions import ActionButton
from partyping.presenter import Presenter


class Message:
    def __init__(self, channel, message_id, **kwargs):
        self.channel, self.id = channel, message_id
        self.author = SimpleNamespace(id=999)
        self.embeds = [kwargs["embed"]] if kwargs.get("embed") else []
        self.view = kwargs.get("view")
        self.deleted = False
        self.error = None
        self.hook = None

    async def edit(self, **kwargs):
        if self.error:
            raise self.error
        if self.hook:
            self.hook()
            self.hook = None
        self.embeds = [kwargs["embed"]]
        self.view = kwargs["view"]

    async def delete(self):
        self.deleted = True


class Channel:
    def __init__(self):
        self.id = 20
        self.guild = SimpleNamespace(id=10)
        self.messages = {}
        self.calls = []
        self.error = None

    async def send(self, *args, **kwargs):
        if self.error:
            raise self.error
        self.calls.append((args, kwargs))
        msg = Message(self, 1000 + len(self.messages), **kwargs)
        self.messages[msg.id] = msg
        return msg

    def get_partial_message(self, message_id):
        return self.messages[message_id]

    async def history(self, limit, after=None):
        for msg in reversed(list(self.messages.values())[-limit:] if limit else list(self.messages.values())):
            if not msg.deleted:
                yield msg


def setup(service):
    channel = Channel()
    bot = SimpleNamespace(
        service=service,
        user=SimpleNamespace(id=999),
        get_channel=lambda id: channel,
        fetch_channel=AsyncMock(return_value=channel),
    )
    bot.presenter = Presenter(bot)
    return bot, channel


def forbidden():
    return discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "권한 없음")


def not_found():
    return discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "삭제됨")


def test_create_refresh_and_recover_missing_id(service, host, party):
    async def run():
        bot, channel = setup(service)
        await bot.presenter.refresh(party.id)
        await bot.presenter.refresh(party.id)
        assert len(channel.calls) == 1
        p = service.get(party.id)
        assert p.message_id and not p.dirty
        service.message_state(p.id, message_id=None)
        await bot.presenter.refresh(p.id)
        assert len(channel.calls) == 1
        assert service.get(p.id).message_id == p.message_id

    asyncio.run(run())


def test_reminder_button_updates_original(service, host, monkeypatch):
    async def run():
        bot, channel = setup(service)
        p = service.create(host, "20", "게임", "모집", 2, reminder_enabled=True)
        await bot.presenter.refresh(p.id)
        service.execute(p.id, host, "instant")
        await bot.presenter.drain()
        original_id = int(service.get(p.id).message_id)
        reminder = next(
            m
            for m in channel.messages.values()
            if any(isinstance(c, ActionButton) for c in (m.view.children if m.view else []))
            and m.id != original_id
        )
        button = next(c for c in reminder.view.children if isinstance(c, ActionButton))
        i = SimpleNamespace(
            client=bot,
            id=123,
            user=SimpleNamespace(id=2),
            response=SimpleNamespace(defer=AsyncMock(), is_done=lambda: True),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        monkeypatch.setattr("partyping.interactions.actor", lambda i: Actor("2", "10"))
        await button.callback(i)
        assert service.get(p.id).participants == ["2"]
        assert any(f.name == "참가자 1/2" for f in channel.messages[original_id].embeds[0].fields)

    asyncio.run(run())


def test_failed_edit_remains_dirty_then_recovers(service, host, party):
    async def run():
        bot, channel = setup(service)
        await bot.presenter.refresh(party.id)
        msg = channel.messages[int(service.get(party.id).message_id)]
        service.execute(party.id, host, "edit", title="수정")
        msg.error = forbidden()
        await bot.presenter.refresh(party.id)
        assert service.get(party.id).dirty
        msg.error = None
        await bot.presenter.refresh(party.id)
        assert msg.embeds[0].title == "수정"
        assert not service.get(party.id).dirty

    asyncio.run(run())


def test_missing_source_closes_party_and_jobs(service, host, party):
    async def run():
        bot, channel = setup(service)
        await bot.presenter.refresh(party.id)
        channel.messages[int(service.get(party.id).message_id)].error = not_found()
        await bot.presenter.refresh(party.id)
        p = service.get(party.id)
        assert p.phase == "cancelled" and not p.accepting and p.next_reminder is None
        with service.db.engine.connect() as c:
            assert not list(
                c.execute(select(outbox).where(outbox.c.party_id == p.id, outbox.c.state == "pending"))
            )

    asyncio.run(run())


def test_concurrent_edit_does_not_mark_new_revision_clean(service, host, party):
    async def run():
        bot, channel = setup(service)
        await bot.presenter.refresh(party.id)
        msg = channel.messages[int(service.get(party.id).message_id)]
        msg.hook = lambda: service.execute(party.id, host, "edit", title="새로운 제목")
        await bot.presenter.refresh(party.id)
        assert service.get(party.id).dirty
        await bot.presenter.refresh(party.id)
        assert msg.embeds[0].title == "새로운 제목"

    asyncio.run(run())


def test_delete_cleans_all_reminders_when_autodelete_disabled(service, host):
    async def run():
        now = [2000000000.0]
        service.clock = lambda: now[0]
        bot, channel = setup(service)
        p = service.create(host, "20", "게임", "모집", 2)
        await bot.presenter.refresh(p.id)
        service.execute(p.id, host, "reminder", delete_previous=False)
        await bot.presenter.drain()
        for _ in range(3):
            now[0] += 61
            service.execute(p.id, host, "instant")
            await bot.presenter.drain()
        history = service.reminder_history(p.id)
        assert len(history) == 3
        service.execute(p.id, host, "delete")
        await bot.presenter.refresh(p.id)
        assert not service.reminder_history(p.id)
        assert all(channel.messages[int(r["message_id"])].deleted for r in history)

    asyncio.run(run())


def test_uncertain_delivery_is_not_replayed(service, host, party):
    async def run():
        bot, channel = setup(service)
        channel.error = OSError("network interrupted")
        await bot.presenter.drain()
        with service.db.engine.connect() as c:
            assert c.execute(select(outbox.c.state)).scalar_one() == "uncertain"
        channel.error = None
        await bot.presenter.drain()
        assert channel.calls == []

    asyncio.run(run())
