from __future__ import annotations

import asyncio
import logging
import os

import discord
from discord.ext import commands, tasks

from .catalog import Portal
from .commands import Commands
from .interactions import ActionButton
from .panels import PanelStore, handle_panel_interaction
from .presenter import Presenter
from .service import Service
from .team_results import ResultButton, results_for

log = logging.getLogger(__name__)


class PartyNyang(commands.Bot):
    def __init__(self, db):
        intents = discord.Intents.default()
        intents.members = True
        super().__init__(
            command_prefix=commands.when_mentioned,
            intents=intents,
            allowed_mentions=discord.AllowedMentions.none(),
            help_command=None,
            activity=discord.Game(name="게임할 사람을 모으는 중!"),
        )
        self.service = Service(db)
        self.presenter = Presenter(self)
        self.panels = PanelStore(self)
        self._restored_members = False

    async def setup_hook(self):
        await asyncio.to_thread(self.service.restore)
        self.add_dynamic_items(ActionButton, Portal, ResultButton)
        await self.add_cog(Commands(self))
        if dev_guild := os.getenv("DEV_GUILD_ID"):
            guild = discord.Object(id=int(dev_guild))
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
        else:
            await self.tree.sync()
        self.worker.start()

    async def on_ready(self):
        log.info("파티냥 로그인 완료: %s · 서버 %d개", self.user, len(self.guilds))

    @tasks.loop(seconds=10, reconnect=True)
    async def worker(self):
        try:
            if not self._restored_members:
                await self.reconcile_members()
                self._restored_members = True
            self.panels.prune()
            await self.presenter.tick()
            await results_for(self).tick()
        except Exception:
            log.exception("모집 복구·예약 작업 실패. 다음 주기에 재시도합니다.")

    @worker.before_loop
    async def before_worker(self):
        await self.wait_until_ready()

    async def reconcile_members(self):
        for guild in self.guilds:
            checked = set()
            for p in await asyncio.to_thread(self.service.list, str(guild.id), active=True):
                for user in [p.leader] + p.deputies + p.participants + p.waiting:
                    if not user or user in checked:
                        continue
                    checked.add(user)
                    if guild.get_member(int(user)) is not None:
                        continue
                    try:
                        await guild.fetch_member(int(user))
                    except discord.NotFound:
                        await asyncio.to_thread(self.service.member_departed, str(guild.id), user)
                    except discord.Forbidden:
                        log.warning("서버 멤버 복구 조회 권한 없음: %s", guild.id)
                        break
            for d in await asyncio.to_thread(self.service.list_formations, str(guild.id)):
                for user in d.participants:
                    if user in checked or guild.get_member(int(user)) is not None:
                        continue
                    checked.add(user)
                    try:
                        await guild.fetch_member(int(user))
                    except discord.NotFound:
                        await asyncio.to_thread(self.service.formation_member_departed, str(guild.id), user)
                    except discord.Forbidden:
                        break

    async def on_interaction(self, interaction):
        try:
            await handle_panel_interaction(interaction)
        except discord.HTTPException:
            log.debug("만료된 상호작용 안내를 전송할 수 없습니다.")

    async def on_member_remove(self, member):
        await asyncio.to_thread(self.service.member_departed, str(member.guild.id), str(member.id))
        await asyncio.to_thread(self.service.formation_member_departed, str(member.guild.id), str(member.id))

    async def on_raw_message_delete(self, payload):
        if payload.guild_id:
            await self.messages_deleted(payload.guild_id, {payload.message_id})

    async def on_raw_bulk_message_delete(self, payload):
        if payload.guild_id:
            await self.messages_deleted(payload.guild_id, payload.message_ids)

    async def messages_deleted(self, guild_id, message_ids):
        ids = {str(message_id) for message_id in message_ids}
        await asyncio.to_thread(self.service.result_deleted, str(guild_id), ids)
        for p in await asyncio.to_thread(self.service.list, str(guild_id), active=True):
            async with self.presenter.locks[p.id]:
                p = await asyncio.to_thread(self.service.get, p.id, str(guild_id))
                if not p.active:
                    continue
                if p.message_id in ids:
                    if p.bump_job and p.bump_job["state"] in {"sending", "posted"}:
                        await self.presenter.bumps.process(p.id, recover_only=True)
                        p = await asyncio.to_thread(self.service.get, p.id, str(guild_id))
                        if p.message_id not in ids or p.bump_job and p.bump_job["state"] != "cleanup":
                            continue
                    if p.bump_job and p.bump_job["state"] == "pending":
                        await asyncio.to_thread(self.service.clear_bump, p.id, p.bump_job["token"])
                    await asyncio.to_thread(self.presenter.orphan, p.id)
                    cleaned = await self.presenter.delete_reminder(p)
                    await asyncio.to_thread(self.service.message_state, p.id, dirty=not cleaned)
                elif p.reminder_message_id in ids:
                    await asyncio.to_thread(
                        self.service.message_state,
                        p.id,
                        reminder_message_id=None,
                        reminder_message_channel=None,
                    )

    async def on_guild_channel_delete(self, channel):
        affected = await asyncio.to_thread(self.service.list, str(channel.guild.id), active=True)
        await asyncio.to_thread(self.service.channel_deleted, str(channel.guild.id), str(channel.id))
        await asyncio.to_thread(
            self.service.formation_channel_deleted, str(channel.guild.id), str(channel.id)
        )
        for p in affected:
            if p.channel_id == str(channel.id):
                async with self.presenter.locks[p.id]:
                    cleaned = await self.presenter.delete_reminder(p)
                    await asyncio.to_thread(self.service.message_state, p.id, dirty=not cleaned)

    async def on_guild_role_delete(self, role):
        await asyncio.to_thread(self.service.role_deleted, str(role.guild.id), str(role.id))

    async def on_guild_remove(self, guild):
        for p in await asyncio.to_thread(self.service.list, str(guild.id), active=True):
            await asyncio.to_thread(self.presenter.orphan, p.id)

    async def close(self):
        if self.worker.is_running():
            task = self.worker.get_task()
            self.worker.cancel()
            if task:
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        await super().close()
        self.service.db.engine.dispose()
