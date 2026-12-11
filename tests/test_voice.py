import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from partyping.domain import Actor
from partyping.voice import move_members, voice_links


def test_voice_moves_only_connected_and_reports_failures(service, host, party, monkeypatch):
    for u in range(1, 5):
        service.execute(party.id, Actor(str(u), "10"), "join")
    p = service.execute(party.id, host, "voice", channel="99")
    allowed = SimpleNamespace(view_channel=True, connect=True, move_members=True)
    source = SimpleNamespace(id=88, permissions_for=lambda member: allowed)
    destination = SimpleNamespace(
        id=99,
        permissions_for=lambda member: SimpleNamespace(
            view_channel=True, connect=member.id != 4, move_members=True
        ),
    )
    members = {
        n: SimpleNamespace(id=n, voice=SimpleNamespace(channel=source), move_to=AsyncMock())
        for n in range(1, 5)
    }
    members[2].voice = None
    members[3].voice.channel = destination
    me = SimpleNamespace(id=999)
    guild = SimpleNamespace(id=10, me=me, get_member=lambda uid: members.get(uid), fetch_member=AsyncMock())
    i = SimpleNamespace(guild=guild, guild_id=10, user=members[1], client=SimpleNamespace(service=service))

    async def get_voice(i, channel_id):
        return destination

    monkeypatch.setattr("partyping.voice.get_voice", get_voice)
    monkeypatch.setattr("partyping.voice.actor", lambda i: host)

    async def run():
        result = await move_members(i, p)
        assert "이동 1명" in result and "미접속/이미 대상 채널 2명" in result and "실패 1명" in result
        members[1].move_to.assert_awaited_once_with(destination, reason=f"PartyPingBot 모집 {p.id}")
        for uid in [2, 3, 4]:
            members[uid].move_to.assert_not_awaited()

    asyncio.run(run())


def test_team_voice_requires_confirmed_allocation(service, host, party, monkeypatch):
    import pytest

    from partyping.domain import RuleError

    for u in range(1, 5):
        service.execute(party.id, Actor(str(u), "10"), "join")
    service.execute(party.id, host, "team_form", count=2, size=2)
    p = service.execute(party.id, host, "voice", team="0", channel="99")
    i = SimpleNamespace(guild_id=10, client=SimpleNamespace(service=service))
    monkeypatch.setattr("partyping.voice.actor", lambda i: host)

    async def run():
        with pytest.raises(RuleError, match="확정"):
            await move_members(i, p)

    asyncio.run(run())


def test_voice_links_skip_deleted_and_forbidden_channels(service, host, party, monkeypatch):
    service.execute(party.id, host, "join")
    service.execute(party.id, Actor("2", "10"), "join")
    service.execute(party.id, host, "team_form", count=2, size=1)
    service.execute(party.id, host, "voice", team="0", channel="99")
    p = service.execute(party.id, host, "voice", team="1", channel="100")
    permission = SimpleNamespace(view_channel=True, connect=True)

    async def get_voice(i, channel_id):
        if channel_id == "99":
            raise discord.Forbidden(SimpleNamespace(status=403, reason="Forbidden"), "접근 불가")
        return SimpleNamespace(permissions_for=lambda member: permission)

    monkeypatch.setattr("partyping.voice.get_voice", get_voice)
    captured = []

    async def reply(i, content, **kwargs):
        captured.append((content, kwargs))

    monkeypatch.setattr("partyping.voice.reply", reply)
    i = SimpleNamespace(
        user=SimpleNamespace(id=1),
        guild=SimpleNamespace(me=object()),
        response=SimpleNamespace(is_done=lambda: False, defer=AsyncMock()),
    )

    async def run():
        await voice_links(i, p)
        assert len(captured[0][1]["view"].children) == 1
        assert "1개" in captured[0][0]

    asyncio.run(run())
