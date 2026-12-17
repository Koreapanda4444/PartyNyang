from __future__ import annotations

import asyncio
import inspect
from collections import defaultdict
from itertools import count
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from partynyang.domain import default_settings
from partynyang.panels import PanelStore

IDS = count(100)


def permissions(**overrides):
    values = dict(
        view_channel=True,
        send_messages=True,
        embed_links=True,
        connect=True,
        move_members=True,
        manage_channels=True,
        administrator=False,
        mention_everyone=False,
        read_message_history=True,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


def member(user, guild, *, bot=False, voice=None):
    result = Mock(spec=discord.Member)
    result.id = int(user)
    result.guild = guild
    result.display_name = f"참가자 {user}"
    result.bot, result.voice = bot, voice
    result.guild_permissions = permissions()
    result.roles = []
    result.move_to = AsyncMock()
    return result


def voice_channel(channel_id, guild, members=(), **perms):
    channel = Mock(spec=discord.VoiceChannel)
    channel.id, channel.guild = int(channel_id), guild
    channel.members = list(members)
    channel.category = None
    channel.permissions_for.return_value = permissions(**perms)
    return channel


class Message:
    def __init__(self):
        self.id = next(IDS)
        self.edits = []
        self.deleted = False
        self.embeds = []

    async def edit(self, **payload):
        self.edits.append(payload)
        if "embed" in payload:
            self.embeds = [payload["embed"]]
        return self

    async def delete(self):
        self.deleted = True


class Response:
    def __init__(self, i):
        self.i = i
        self.done = False
        self.type = None

    def is_done(self):
        return self.done

    async def defer(self, *, ephemeral=True, thinking=False):
        self.done = True
        self.type = (
            discord.InteractionResponseType.deferred_channel_message
            if thinking
            else discord.InteractionResponseType.deferred_message_update
        )

    async def send_message(self, content=None, **payload):
        inspect.signature(discord.InteractionResponse.send_message).bind(self, content, **payload)
        self.done = True
        self.i.client.private_sends.append(payload)
        self.i.original = Message()
        await self.i.original.edit(**payload)

    async def edit_message(self, **payload):
        self.done = True
        await self.i.message.edit(**payload)

    async def send_modal(self, modal):
        self.done = True
        self.i.modal = modal


class Interaction:
    def __init__(self, client=None, *, user=1, message=None):
        if client is None:
            guild = SimpleNamespace(id=1, roles=[])
            guild.members_map, guild.channels_map = {}, {}
            guild.get_member = lambda n: guild.members_map.get(n)
            guild.get_channel = lambda n: guild.channels_map.get(n)
            guild.fetch_member = AsyncMock(side_effect=lambda n: guild.members_map[n])
            guild.me = member(999, guild, bot=True)
            for n in range(1, 51):
                guild.members_map[n] = member(n, guild)
            guild.create_voice_channel = AsyncMock()
            client = SimpleNamespace(
                guild=guild,
                intents=SimpleNamespace(voice_states=True),
                private_sends=[],
                followups=[],
                public_sends=[],
            )
            client.user = guild.me
            client.service = SimpleNamespace(
                settings=Mock(return_value=default_settings()), list=Mock(return_value=[])
            )
            client.presenter = SimpleNamespace(locks=defaultdict(asyncio.Lock), refresh=AsyncMock())
            client.panels = PanelStore(client)
        self.id = next(IDS)
        self.client, self.guild = client, client.guild
        self.guild_id = self.guild.id
        self.user = self.guild.get_member(user)
        if not hasattr(client, "text_channel"):
            client.messages = {}

            def partial(message_id):
                if message_id not in client.messages:
                    raise discord.NotFound(SimpleNamespace(status=404, reason="Not Found"), "missing")
                return client.messages[message_id]

            async def history(**kwargs):
                for message in list(client.messages.values()):
                    if not message.deleted:
                        yield message

            client.text_channel = SimpleNamespace(
                id=1000,
                guild=self.guild,
                get_partial_message=partial,
                history=history,
                permissions_for=Mock(return_value=permissions()),
                send=AsyncMock(side_effect=self.public_send),
            )
        self.channel = client.text_channel
        self.channel_id = 1000
        self.message = message
        self.original = message
        self.extras = {}
        self.response = Response(self)
        self.followup = SimpleNamespace(send=AsyncMock(side_effect=self.followup_send))
        self.data = {}

    async def public_send(self, **payload):
        self.client.public_sends.append(payload)
        message = Message()
        self.client.messages[message.id] = message
        message.author = self.client.user
        await message.edit(**payload)
        return message

    async def followup_send(self, *args, **payload):
        inspect.signature(discord.Webhook.send).bind(self, *args, **payload)
        self.client.followups.append(payload)
        return Message()

    async def original_response(self):
        return self.original

    async def edit_original_response(self, **payload):
        if self.original is None:
            self.original = Message()
            self.client.private_sends.append(payload)
        return await self.original.edit(**payload)

    async def delete_original_response(self):
        if self.original:
            await self.original.delete()
