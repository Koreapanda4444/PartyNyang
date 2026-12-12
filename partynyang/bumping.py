from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime

import discord

from .components import custom_ids, matches_source
from .domain import require
from .interactions import party_view


class BumpPresenter:
    def __init__(self, presenter):
        self.presenter = presenter
        self.service = presenter.service

    async def get(self, party_id):
        return await asyncio.to_thread(self.service.get, party_id)

    def eligible(self, p, job):
        return p.active and (
            not job["automatic"] or p.remindable and p.reminder_enabled and p.reminder_mode == "bump"
        )

    def matches(self, message, p, token):
        return message.author.id == self.presenter.bot.user.id and f"pp:{p.id}:roster:{token}" in set(
            custom_ids(message)
        )

    async def find(self, channel, p, job):
        after = datetime.fromtimestamp((job["started"] or job["created"]) - 60, UTC)
        async for message in channel.history(limit=None, after=after):
            if self.matches(message, p, job["token"]):
                return message
        return None

    async def send(self, channel, p, job):
        role = await self.presenter.mention_role(p, channel) if p.repeat_mentions else None
        mentions = discord.AllowedMentions(
            everyone=False, users=False, roles=[discord.Object(int(role))] if role else False
        )
        return await channel.send(
            view=party_view(p, mention=role, source_token=job["token"]),
            allowed_mentions=mentions,
            nonce="b" + job["token"],
        )

    async def process(self, party_id, *, recover_only=False):
        p = await self.get(party_id)
        job = p.bump_job
        if job is None:
            return True
        if job["state"] == "pending" and not self.eligible(p, job):
            await asyncio.to_thread(self.service.clear_bump, p.id, job["token"])
            return True
        if job["retry_after"] > self.service.clock() and not recover_only:
            return False
        try:
            channel = await self.presenter.channel(job["channel_id"], p.guild_id)
        except discord.Forbidden:
            if job["state"] == "pending":
                await asyncio.to_thread(self.service.clear_bump, p.id, job["token"])
            raise
        token = job["token"]
        if job["state"] == "pending":
            if recover_only:
                return False
            permissions = channel.permissions_for(channel.guild.me)
            can_send = (
                permissions.send_messages_in_threads
                if isinstance(channel, discord.Thread)
                else permissions.send_messages
            )
            if not (
                permissions.view_channel
                and can_send
                and permissions.embed_links
                and permissions.read_message_history
            ):
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                require(False, "끌어올리기에는 채널 보기·메시지 전송·링크 첨부·기록 읽기 권한이 필요합니다.")
            try:
                await channel.fetch_message(int(job["old_message_id"]))
            except discord.NotFound:
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                await asyncio.to_thread(self.presenter.orphan, p.id)
                return True
            except discord.Forbidden:
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                raise
            p = await asyncio.to_thread(
                self.service.update_bump, p.id, token, state="sending", started=self.service.clock()
            )
            try:
                message = await self.send(channel, p, p.bump_job)
            except discord.HTTPException as error:
                if 400 <= error.status < 500 and error.status != 429:
                    await asyncio.to_thread(self.service.clear_bump, p.id, token)
                raise
            p = await asyncio.to_thread(
                self.service.update_bump, p.id, token, state="posted", new_message_id=str(message.id)
            )
        elif job["state"] == "sending":
            message = await self.find(channel, p, job)
            if message is None:
                if recover_only or self.service.clock() - job["started"] < 10:
                    return False
                try:
                    await channel.fetch_message(int(job["old_message_id"]))
                except discord.NotFound:
                    await asyncio.to_thread(self.service.clear_bump, p.id, token)
                    await asyncio.to_thread(self.presenter.orphan, p.id)
                    return True
                if not self.eligible(p, job):
                    await asyncio.to_thread(self.service.clear_bump, p.id, token)
                    return True
                message = await self.send(channel, p, job)
            p = await asyncio.to_thread(
                self.service.update_bump, p.id, token, state="posted", new_message_id=str(message.id)
            )
        job = p.bump_job
        if job["state"] == "posted":
            try:
                message = await channel.fetch_message(int(job["new_message_id"]))
            except discord.NotFound:
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                return False
            require(
                self.matches(message, p, token),
                "새 모집 메시지를 확인하지 못했습니다. 기존 원본을 유지합니다.",
            )
            if not self.eligible(p, job):
                await self.presenter.delete_message(channel, job["new_message_id"])
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                return True
            p = await asyncio.to_thread(self.service.adopt_bump, p.id, token)
        if p.bump_job["state"] == "cleanup":
            if not p.source_links_indexed and not p.bump_job.get("links_indexed"):
                await self.discover_links(channel, p)
                p = await asyncio.to_thread(self.service.update_bump, p.id, token, links_indexed=True)
            if not await self.presenter.restore_reminder_views(p):
                return False
            if not await self.refresh_links(p.id):
                return False
            await self.presenter.delete_message(channel, p.bump_job["old_message_id"])
            await asyncio.to_thread(self.service.clear_bump, p.id, token)
            self.presenter.reminder_checked.discard(p.id)
        return True

    async def discover_links(self, source, p):
        old_url = self.source_url(p, p.bump_job["old_message_id"])
        channels = {source.id: source}
        for channel in list(getattr(source.guild, "text_channels", ())) + list(
            getattr(source.guild, "threads", ())
        ):
            channels[channel.id] = channel
        for channel in channels.values():
            permissions = channel.permissions_for(channel.guild.me)
            if not permissions.view_channel or not permissions.read_message_history:
                continue
            try:
                async for message in channel.history(
                    limit=None, after=datetime.fromtimestamp(p.created_at - 60, UTC)
                ):
                    if message.author.id != self.presenter.bot.user.id or matches_source(message, p.id):
                        continue
                    data = [
                        message.content,
                        [c.to_dict() for c in message.components],
                        [e.to_dict() for e in message.embeds],
                    ]
                    if old_url in json.dumps(data, ensure_ascii=False):
                        await asyncio.to_thread(
                            self.service.record_source_link,
                            p.id,
                            str(message.id),
                            str(channel.id),
                            p.bump_job["old_message_id"],
                        )
            except (discord.NotFound, discord.Forbidden):
                continue

    def source_url(self, p, source_id):
        return f"https://discord.com/channels/{p.guild_id}/{p.channel_id}/{source_id}"

    async def refresh_links(self, party_id):
        p = await self.get(party_id)
        complete = True
        for message_id, link in p.linked_messages.items():
            if link["source_id"] == p.message_id:
                continue
            try:
                channel = await self.presenter.channel(link["channel_id"], p.guild_id)
                message = await channel.fetch_message(int(message_id))
                old, new = self.source_url(p, link["source_id"]), self.source_url(p, p.message_id)
                cls = discord.ui.LayoutView if message.flags.components_v2 else discord.ui.View
                view = cls.from_message(message, timeout=None)
                for item in view.walk_children():
                    if isinstance(item, discord.ui.TextDisplay):
                        item.content = item.content.replace(old, new)
                    elif isinstance(item, discord.ui.Button) and item.url:
                        item.url = item.url.replace(old, new)

                def replace(value):
                    if isinstance(value, str):
                        return value.replace(old, new)
                    if isinstance(value, dict):
                        return {k: replace(v) for k, v in value.items()}
                    if isinstance(value, list):
                        return [replace(v) for v in value]
                    return value

                await message.edit(
                    content=None if message.flags.components_v2 else replace(message.content),
                    embeds=[discord.Embed.from_dict(replace(e.to_dict())) for e in message.embeds],
                    view=view,
                    allowed_mentions=discord.AllowedMentions.none(),
                )
                await asyncio.to_thread(self.service.update_source_link, p.id, message_id, p.message_id)
            except discord.NotFound:
                await asyncio.to_thread(self.service.update_source_link, p.id, message_id, None, remove=True)
            except discord.Forbidden:
                complete = False
        return complete
