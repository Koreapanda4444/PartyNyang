from __future__ import annotations

import asyncio
import secrets
import time
from dataclasses import dataclass
from functools import wraps

import discord
from aiohttp import ClientError

from .components import Card, clipped
from .domain import Party, require


def extras(interaction):
    if not hasattr(interaction, "extras"):
        interaction.extras = {}
    return interaction.extras


def store(client):
    if not hasattr(client, "panels"):
        client.panels = PanelStore(client)
    return client.panels


def session(interaction):
    return extras(interaction).get("panel")


async def acknowledge(interaction, *, ephemeral=True):
    if not interaction.response.is_done():
        await interaction.response.defer(
            ephemeral=ephemeral, thinking=not bool(getattr(interaction, "message", None))
        )


@dataclass
class Frame:
    callback: object
    args: tuple
    kwargs: dict
    title: str

    def key(self):
        def identity(value):
            if isinstance(value, Party):
                return value.id
            try:
                hash(value)
                return value
            except TypeError:
                return repr(value)

        return (
            self.callback,
            tuple(identity(v) for v in self.args),
            tuple((k, identity(v)) for k, v in self.kwargs.items()),
        )

    async def run(self, interaction):
        service = interaction.client.service
        args = tuple(
            [
                await asyncio.to_thread(service.get, v.id, str(interaction.guild_id))
                if isinstance(v, Party)
                else v
                for v in self.args
            ]
        )
        extras(interaction)["panel_refresh"] = True
        kwargs = {
            k: await asyncio.to_thread(service.get, v.id, str(interaction.guild_id))
            if isinstance(v, Party)
            else v
            for k, v in self.kwargs.items()
        }
        return await self.callback(interaction, *args, **kwargs)


def screen(title):
    def decorate(callback):
        @wraps(callback)
        async def wrapped(interaction, *args, **kwargs):
            current = session(interaction)
            if current is None or current.closed:
                scope = callback.__name__
                if scope == "browse":
                    scope += ":" + kwargs.get("kind", "all")
                for arg in args:
                    if isinstance(arg, Party):
                        scope = "party:" + arg.id
                        break
                    if isinstance(arg, str) and len(arg) == 16 and all(c in "0123456789abcdef" for c in arg):
                        scope = "party:" + arg
                        break
                current = store(interaction.client).acquire(interaction, scope)
                current.current = None
                current.history.clear()
                current.home = None
            extras(interaction)["panel"] = current
            frame = Frame(wrapped, args, kwargs, title)
            current.enter(frame, remember=not extras(interaction).pop("panel_refresh", False))
            return await callback(interaction, *args, **kwargs)

        return wrapped

    return decorate


class PanelStore:
    def __init__(self, client):
        self.client = client
        self.sessions = {}
        self.keys = {}

    def acquire(self, interaction, scope):
        key = (str(interaction.guild_id), interaction.user.id, scope)
        old = self.sessions.get(self.keys.get(key))
        if old and not old.closed and time.monotonic() - old.touched < 600:
            return old
        if old:
            old.closed = True
            if old.view:
                old.view.stop()
        current = Panel(self, key)
        self.sessions[current.id] = current
        self.keys[key] = current.id
        self.prune()
        return current

    def prune(self):
        if len(self.sessions) > 512:
            for item in sorted(self.sessions.values(), key=lambda p: p.touched)[: len(self.sessions) - 512]:
                item.closed = True
                if item.view:
                    item.view.stop()
        for sid, item in list(self.sessions.items()):
            if time.monotonic() - item.touched > 900 or item.closed:
                self.sessions.pop(sid, None)
                if self.keys.get(item.key) == sid:
                    self.keys.pop(item.key, None)


class Panel:
    def __init__(self, registry, key):
        self.registry, self.key = registry, key
        self.id = secrets.token_hex(6)
        self.owner = key[1]
        self.guild_id = key[0]
        self.current = self.home = self.good_frame = None
        self.history = []
        self.notice = ""
        self.message_id = None
        self.editor = self.remover = None
        self.view = None
        self.content = ""
        self.closed = False
        self.sequence = 0
        self.touched = time.monotonic()
        self.lock = asyncio.Lock()
        self.action_lock = asyncio.Lock()

    def enter(self, frame, *, remember=True):
        if self.current and frame.key() != self.current.key() and remember:
            self.history.append(self.current)
            self.history = self.history[-25:]
            self.notice = ""
        self.current = frame
        if self.home is None:
            self.home = frame

    async def refresh(self, interaction):
        extras(interaction)["panel"] = self
        if self.current:
            return await self.current.run(interaction)

    async def show(self, interaction, view, content):
        require(
            interaction.user.id == self.owner and str(interaction.guild_id) == self.guild_id,
            "이 패널을 연 사용자만 조작할 수 있습니다.",
        )
        async with self.lock:
            if self.view and view.generation < self.view.generation:
                self.current = self.good_frame
                await acknowledge(interaction)
                return
            view.compose(content, self.notice)
            payload = dict(
                content=None,
                embeds=[],
                attachments=[],
                view=view,
                allowed_mentions=discord.AllowedMentions.none(),
            )
            incoming = getattr(interaction, "message", None)
            same = incoming is not None and incoming.id == self.message_id
            response_type = getattr(interaction.response, "type", None)
            if same:
                if not interaction.response.is_done():
                    await interaction.response.edit_message(**payload)
                elif response_type == discord.InteractionResponseType.deferred_channel_message:
                    if self.editor:
                        await self.editor(**payload)
                        await self._remove_loading(interaction)
                else:
                    await interaction.edit_original_response(**payload)
                if response_type != discord.InteractionResponseType.deferred_channel_message:
                    self.editor = interaction.edit_original_response
                    self.remover = interaction.delete_original_response
            else:
                reused = False
                if self.message_id is not None and self.editor:
                    await acknowledge(interaction)
                    try:
                        await self.editor(**payload)
                        await self._remove_loading(interaction)
                        reused = True
                    except discord.HTTPException as error:
                        if error.status not in {401, 403, 404}:
                            raise
                        self.message_id = None
                if not reused:
                    if not interaction.response.is_done():
                        await interaction.response.send_message(
                            view=view, ephemeral=True, allowed_mentions=discord.AllowedMentions.none()
                        )
                        message = await interaction.original_response()
                        self.editor, self.remover = (
                            interaction.edit_original_response,
                            interaction.delete_original_response,
                        )
                    elif (
                        getattr(interaction.response, "type", None)
                        == discord.InteractionResponseType.deferred_channel_message
                    ):
                        message = await interaction.edit_original_response(**payload)
                        self.editor, self.remover = (
                            interaction.edit_original_response,
                            interaction.delete_original_response,
                        )
                    else:
                        message = await interaction.followup.send(
                            view=view,
                            ephemeral=True,
                            wait=True,
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                        self.editor, self.remover = message.edit, message.delete
                    self.message_id = message.id
            self.content, self.view = content, view
            self.good_frame = self.current
            self.touched = time.monotonic()

    async def _remove_loading(self, interaction):
        if (
            getattr(interaction.response, "type", None)
            == discord.InteractionResponseType.deferred_channel_message
        ):
            try:
                await interaction.delete_original_response()
            except discord.NotFound:
                pass

    async def note(self, interaction, text, *, error=False):
        self.notice = clipped(text, 450)
        if (
            not error
            and self.current
            and self.current.callback.__name__
            in {"user_pick", "role_pick", "channel_pick", "choose_team", "transfer_confirmation"}
        ):
            while self.history:
                target = self.history.pop()
                if target.callback.__name__ not in {
                    "user_pick",
                    "role_pick",
                    "channel_pick",
                    "choose_team",
                    "transfer_confirmation",
                }:
                    self.current = target
                    break
        if error and self.good_frame:
            self.current = self.good_frame
        if error and self.view:
            return await self.show(interaction, self.view, self.content)
        return await self.refresh(interaction)

    async def close(self, interaction=None):
        if interaction:
            require(interaction.user.id == self.owner, "이 패널을 연 사용자만 닫을 수 있습니다.")
            await acknowledge(interaction)
        self.closed = True
        if self.view:
            self.view.stop()
        try:
            if self.remover:
                await self.remover()
        except (discord.HTTPException, OSError, ClientError):
            try:
                if self.editor:
                    await self.editor(
                        content=None,
                        embeds=[],
                        view=Card("닫힌 패널").text("명령어나 원본 모집에서 다시 열 수 있습니다."),
                    )
            except (discord.HTTPException, OSError, ClientError):
                pass


async def handle_panel_interaction(interaction):
    identifier = (interaction.data or {}).get("custom_id", "")
    if not identifier.startswith(("pn:panel:", "pn:modal:")):
        return
    parts = identifier.split(":")
    registry = store(interaction.client)
    current = registry.sessions.get(parts[2]) if len(parts) > 2 else None
    if current and time.monotonic() - current.touched >= 600:
        current.closed = True
        if current.view:
            current.view.stop()
    stale = current is None or current.closed
    if current and identifier.startswith("pn:panel:"):
        stale = stale or current.view is None or str(current.view.generation) != parts[3]
    if not stale:
        return
    if extras(interaction).get("panel_expired_handled"):
        return
    extras(interaction)["panel_expired_handled"] = True
    if current and not current.closed and current.owner == interaction.user.id:
        extras(interaction)["panel"] = current
        await current.note(interaction, "화면이 변경되었습니다. 최신 화면에서 다시 선택하세요.", error=True)
    else:
        from .interactions import reply

        await reply(
            interaction,
            view=Card("만료된 패널").text("원본 모집의 관리 버튼이나 같은 명령어로 패널을 다시 열어 주세요."),
        )
