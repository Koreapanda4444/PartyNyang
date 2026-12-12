from __future__ import annotations

import asyncio
from datetime import UTC, datetime

import discord
from discord.http import handle_message_parameters

from .components import custom_ids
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
        view = party_view(p, mention=role, source_token=job["token"])
        with handle_message_parameters(
            view=view, allowed_mentions=mentions, nonce="b" + job["token"]
        ) as params:
            params.payload["enforce_nonce"] = True
            data = await channel._state.http.send_message(channel.id, params=params)
        message = channel._state.create_message(channel=channel, data=data)
        if view.is_dispatchable() and not view.is_finished():
            channel._state.store_view(view, message.id)
        return message

    async def process(self, party_id, *, recover_only=False):
        p = await self.get(party_id)
        job = p.bump_job
        if job is None:
            return True
        if job["retry_after"] > self.service.clock() and not recover_only:
            return False
        channel = await self.presenter.channel(job["channel_id"], p.guild_id)
        token = job["token"]
        if job["state"] == "pending":
            if recover_only:
                return False
            if not self.eligible(p, job):
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                return True
            permissions = channel.permissions_for(channel.guild.me)
            can_send = (
                permissions.send_messages_in_threads
                if isinstance(channel, discord.Thread)
                else permissions.send_messages
            )
            require(
                permissions.view_channel
                and can_send
                and permissions.embed_links
                and permissions.read_message_history,
                "끌어올리기에는 채널 보기·메시지 전송·링크 첨부·기록 읽기 권한이 필요합니다.",
            )
            try:
                await channel.fetch_message(int(job["old_message_id"]))
            except discord.NotFound:
                await asyncio.to_thread(self.service.clear_bump, p.id, token)
                await asyncio.to_thread(self.presenter.orphan, p.id)
                return True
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
            if not await self.presenter.restore_reminder_views(p):
                return False
            await self.presenter.delete_message(channel, p.bump_job["old_message_id"])
            await asyncio.to_thread(self.service.clear_bump, p.id, token)
            self.presenter.reminder_checked.discard(p.id)
        return True
