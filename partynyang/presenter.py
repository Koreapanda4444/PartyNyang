from __future__ import annotations

import asyncio
import logging
import time
from collections import defaultdict
from datetime import UTC, datetime

import discord
from aiohttp import ClientError
from sqlalchemy import delete, update

from .bumping import BumpPresenter
from .components import Card, matches_reminder, matches_source, safe
from .db import outbox, parties
from .domain import RuleError, has_confirmed_teams, require
from .interactions import party_view, reminder_view
from .messages import jump, stamp

log = logging.getLogger(__name__)
EVENT_LABELS = {
    "created": "새 모집",
    "full": "모집 인원이 모두 모였습니다",
    "capacity": "모집 인원 변경",
    "schedule": "시작 시간 변경",
    "promoted": "대기열에서 참가자로 충원되었습니다",
    "soon": "게임 시작 임박",
    "teams": "팀 편성이 확정되었습니다",
    "ready": "모든 참가자가 준비했습니다",
    "cancelled": "모집이 취소되었습니다",
}


class Presenter:
    def __init__(self, bot):
        self.bot, self.service = bot, bot.service
        self.locks = defaultdict(asyncio.Lock)
        self.reminder_checked = set()
        self.recovery_after = {}
        self.bumps = BumpPresenter(self)

    async def bump(self, party_id, actor, *, request_id=None, source_message_id=None):
        async with self.locks[party_id]:
            if source_message_id is not None:
                current = await asyncio.to_thread(self.service.get, party_id, actor.guild_id)
                require(
                    current.message_id == source_message_id,
                    "모집 위치가 변경되었습니다. /목록에서 최신 원본을 열어 주세요.",
                )
            p = await asyncio.to_thread(self.service.request_bump, party_id, actor, request_id=request_id)
            if p.bump_job:
                await self.bumps.process(party_id)
        await self.refresh(party_id)

    async def channel(self, channel_id, guild_id):
        channel = self.bot.get_channel(int(channel_id)) or await self.bot.fetch_channel(int(channel_id))
        require(
            getattr(channel, "guild", None) is not None and str(channel.guild.id) == guild_id,
            "같은 서버의 채널만 사용할 수 있습니다.",
        )
        require(hasattr(channel, "send"), "메시지를 보낼 수 없는 채널입니다.")
        return channel

    def orphan(self, party_id):
        with self.service.db.transaction() as c:
            p = self.service.get(party_id, conn=c)
            p.phase, p.accepting, p.next_reminder, p.dirty = "cancelled", False, None, False
            p.ended_at = self.service.clock()
            p.waiting = []
            c.execute(update(parties).where(parties.c.id == p.id).values(data=p.dump()))
            self.service.queue_result(c, "p:" + p.id, p)
            c.execute(delete(outbox).where(outbox.c.party_id == p.id, outbox.c.state == "pending"))

    async def refresh(self, party_id):
        async with self.locks[party_id]:
            p = await asyncio.to_thread(self.service.get, party_id)
            try:
                if p.bump_job:
                    await self.bumps.process(party_id)
                    p = await asyncio.to_thread(self.service.get, party_id)
                    if p.bump_job and p.bump_job["state"] != "cleanup":
                        return
                try:
                    channel = await self.channel(p.channel_id, p.guild_id)
                except discord.NotFound:
                    if p.phase != "deleted":
                        raise
                    channel = None
                if p.phase == "deleted":
                    if channel and p.message_id:
                        await self.delete_message(channel, p.message_id)
                elif p.message_id:
                    await channel.get_partial_message(int(p.message_id)).edit(
                        content=None,
                        embeds=[],
                        attachments=[],
                        view=party_view(p),
                        allowed_mentions=discord.AllowedMentions.none(),
                    )
                else:
                    recovered = None
                    async for msg in channel.history(
                        limit=None, after=datetime.fromtimestamp(p.created_at - 60, UTC)
                    ):
                        if msg.author.id == self.bot.user.id and matches_source(msg, p.id):
                            recovered = msg
                            break
                    if recovered:
                        await recovered.edit(
                            content=None,
                            embeds=[],
                            attachments=[],
                            view=party_view(p),
                            allowed_mentions=discord.AllowedMentions.none(),
                        )
                    role = None
                    if not recovered:
                        settings = await asyncio.to_thread(self.service.settings, p.guild_id)
                        target = settings["notification_channel"] or p.channel_id
                        if (
                            target == p.channel_id
                            and settings["events"].get("created", True)
                            and p.events.get("created", True)
                        ):
                            role = await self.mention_role(p, channel)
                    msg = recovered or await channel.send(
                        view=party_view(p, mention=role),
                        allowed_mentions=discord.AllowedMentions(
                            everyone=False, users=False, roles=[discord.Object(int(role))] if role else False
                        ),
                        nonce=int(p.id, 16),
                    )
                    await asyncio.to_thread(self.service.message_state, p.id, message_id=str(msg.id))
                if p.active and p.id not in self.reminder_checked:
                    await self.restore_reminder_views(p)
                    self.reminder_checked.add(p.id)
                if not p.active and not await self.delete_reminder(p):
                    return
                await self.bumps.refresh_links(p.id)
                await asyncio.to_thread(self.service.mark_clean, p.id, p.revision)
            except discord.NotFound:
                log.warning("원본 메시지 또는 채널이 삭제됨: %s", p.id)
                if p.active:
                    await asyncio.to_thread(self.orphan, p.id)
                if await self.delete_reminder(p):
                    await asyncio.to_thread(self.service.mark_clean, p.id, p.revision)
                else:
                    await asyncio.to_thread(self.service.message_state, p.id, dirty=True)
            except discord.Forbidden:
                log.warning("원본 메시지 접근 권한 없음: %s", p.id)
                await self.defer_bump(p.id)

            except RuleError:
                log.warning("모집 메시지 교체를 재시도합니다: %s", p.id, exc_info=True)
                await self.defer_bump(p.id)

            except (discord.HTTPException, OSError, ClientError):
                log.exception("모집 메시지 갱신 실패: %s", p.id)
                await self.defer_bump(p.id)

    async def defer_bump(self, party_id):
        p = await asyncio.to_thread(self.service.get, party_id)
        if p.bump_job:
            await asyncio.to_thread(
                self.service.update_bump, p.id, p.bump_job["token"], retry_after=self.service.clock() + 30
            )

    async def delete_message(self, channel, message_id):
        try:
            await channel.get_partial_message(int(message_id)).delete()
        except discord.NotFound:
            pass

    async def delete_reminder(self, p):
        history = await asyncio.to_thread(self.service.reminder_history, p.id)
        if p.reminder_message_id and not any(r["message_id"] == p.reminder_message_id for r in history):
            history.append({"message_id": p.reminder_message_id, "channel_id": p.reminder_message_channel})
        for row in history:
            if not row["channel_id"]:
                continue
            try:
                channel = await self.channel(row["channel_id"], p.guild_id)
                await self.delete_message(channel, row["message_id"])
            except discord.NotFound:
                pass
            except discord.Forbidden:
                log.warning("이전 리마인더 삭제 권한 없음: %s", row["message_id"])
                continue
            await asyncio.to_thread(self.service.forget_reminder, row["message_id"])
        remaining = await asyncio.to_thread(self.service.reminder_history, p.id)
        if not remaining:
            await asyncio.to_thread(
                self.service.message_state, p.id, reminder_message_id=None, reminder_message_channel=None
            )
        return not remaining

    async def mention_role(self, p, channel):
        role_id = await asyncio.to_thread(self.service.effective_role, p)
        role = channel.guild.get_role(int(role_id)) if role_id else None
        if role is None or role.is_default():
            return None
        bot_permissions = channel.permissions_for(channel.guild.me)
        if not role.mentionable and not bot_permissions.mention_everyone:
            return None
        registered = await asyncio.to_thread(self.service.game_role, p)
        if role_id == registered or role.mentionable:
            return role_id
        if p.mention_role_source == "custom" and p.mention_role_set_by:
            try:
                member = await channel.guild.fetch_member(int(p.mention_role_set_by))
            except (discord.NotFound, discord.Forbidden):
                return None
            if channel.permissions_for(member).mention_everyone:
                return role_id
        return None

    async def restore_reminder_views(self, p):
        complete = True
        rows = await asyncio.to_thread(self.service.reminder_history, p.id)
        if p.reminder_message_id and not any(r["message_id"] == p.reminder_message_id for r in rows):
            rows.append({"message_id": p.reminder_message_id, "channel_id": p.reminder_message_channel})
        for row in rows:
            if not row["channel_id"]:
                continue
            try:
                channel = await self.channel(row["channel_id"], p.guild_id)
                await channel.get_partial_message(int(row["message_id"])).edit(
                    content=None,
                    embeds=[],
                    attachments=[],
                    view=reminder_view(p),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
            except discord.NotFound:
                await asyncio.to_thread(self.service.forget_reminder, row["message_id"])
            except discord.Forbidden:
                complete = False
                log.debug("기존 리마인더의 표시를 변경할 수 없습니다: %s", row["message_id"])
        return complete

    async def recover_uncertain_reminders(self):
        grouped = defaultdict(list)
        for row in await asyncio.to_thread(self.service.reminder_recovery_jobs):
            grouped[row["party_id"]].append(row)
        for party_id, jobs in grouped.items():
            if time.monotonic() < self.recovery_after.get(party_id, 0):
                continue
            p = await asyncio.to_thread(self.service.get, party_id)
            settings = await asyncio.to_thread(self.service.settings, p.guild_id)
            channels = {p.reminder_channel or settings["notification_channel"] or p.channel_id}
            if p.reminder_message_channel:
                channels.add(p.reminder_message_channel)
            recovered = []
            complete = True
            for channel_id in channels:
                try:
                    channel = await self.channel(channel_id, p.guild_id)
                    async for message in channel.history(
                        limit=None, after=datetime.fromtimestamp(min(j["created"] for j in jobs) - 60, UTC)
                    ):
                        if message.author.id == self.bot.user.id and matches_reminder(message, p.id):
                            recovered.append((str(message.id), str(channel.id)))
                except discord.NotFound:
                    continue
                except (discord.HTTPException, OSError, ClientError):
                    complete = False
            if recovered:
                await asyncio.to_thread(self.service.recover_reminder_ids, p.id, recovered)
                self.reminder_checked.discard(p.id)
            if complete:
                for row in jobs:
                    await asyncio.to_thread(self.service.finish_event, row["id"], "reconciled")
                self.recovery_after.pop(p.id, None)
            else:
                self.recovery_after[p.id] = time.monotonic() + 60

    async def send_event(self, row):
        p = await asyncio.to_thread(self.service.get, row["party_id"])
        kind, payload = row["kind"], row["payload"]
        s = await asyncio.to_thread(self.service.settings, p.guild_id)
        if p.phase == "deleted" or (not p.active and kind != "cancelled"):
            return
        if kind == "reminder" and (
            not p.remindable or (not p.reminder_enabled and not payload.get("manual"))
        ):
            return
        if kind == "full" and len(p.participants) < p.capacity:
            return
        if kind == "teams" and not has_confirmed_teams(p):
            return
        if kind == "ready" and (
            not p.ready_active or not p.participants or set(p.ready) != set(p.participants)
        ):
            return
        if kind == "soon" and (p.phase != "lobby" or not p.starts_at or p.starts_at <= self.service.clock()):
            return
        if kind != "reminder" and (not s["events"].get(kind, True) or not p.events.get(kind, True)):
            return
        if kind == "reminder" and payload.get("mode", p.reminder_mode) == "bump":
            pending = await asyncio.to_thread(self.service.request_bump, p.id, automatic=True)
            if pending and pending.bump_job:
                await self.bumps.process(p.id)
            return
        target = (
            (p.reminder_channel if kind == "reminder" else None) or s["notification_channel"] or p.channel_id
        )
        if kind == "created":
            if not p.message_id:
                return False
            if target == p.channel_id:
                return

        try:
            channel = await self.channel(target, p.guild_id)
        except discord.NotFound:
            channel = await self.channel(p.channel_id, p.guild_id)
        role = (
            await self.mention_role(p, channel)
            if kind == "created" or (kind == "reminder" and p.repeat_mentions)
            else None
        )
        if kind == "reminder":
            if p.delete_previous:
                await self.delete_reminder(p)
            msg = await channel.send(
                view=reminder_view(p, mention=role),
                allowed_mentions=discord.AllowedMentions(
                    everyone=False, users=False, roles=[discord.Object(int(role))] if role else False
                ),
                nonce=f"r{row['id']}",
            )
            await asyncio.to_thread(self.service.record_reminder, p.id, str(msg.id), str(channel.id))
            return
        users = (
            payload.get("users", [])
            if kind == "promoted"
            else p.participants + p.deputies + ([p.leader] if p.leader else [])
        )
        if kind == "created":
            users = []
        users = list(dict.fromkeys(users))
        if kind == "promoted":
            users = [u for u in users if u in p.participants]
            if not users:
                return
        body = f"## {safe(p.title)}\n{safe(p.game)} · {p.status}\n**{len(p.participants)}/{p.capacity}명**"
        if kind in {"schedule", "soon"}:
            body += "\n시작 " + stamp(p.starts_at)
        for start in range(0, max(1, len(users)), 50):
            chunk = users[start : start + 50]
            card = Card(EVENT_LABELS.get(kind, "모집 알림")).text(body)
            mentions = " ".join(f"<@{u}>" for u in chunk)
            if role and start == 0:
                mentions += f" <@&{role}>"
            if mentions:
                card.text(mentions)
            if jump(p):
                card.controls(discord.ui.Button(label="원본 모집 보기", url=jump(p)))
            message = await channel.send(
                view=card,
                allowed_mentions=discord.AllowedMentions(
                    everyone=False,
                    users=[discord.Object(int(u)) for u in chunk],
                    roles=[discord.Object(int(role))] if role else False,
                ),
                nonce=f"e{row['id']}-{start}",
            )
            if p.message_id:
                await asyncio.to_thread(
                    self.service.record_source_link, p.id, str(message.id), str(channel.id), p.message_id
                )

    async def drain(self):
        blocked = []
        for _ in range(50):
            row = await asyncio.to_thread(self.service.claim_event, exclude=blocked)
            if row is None:
                return
            state = "done"
            try:
                async with self.locks[row["party_id"]]:
                    if await self.send_event(row) is False:
                        state = "pending"
                        blocked.append(row["id"])
            except (discord.Forbidden, discord.NotFound):
                state = "failed"
                log.exception("알림 대상에 접근할 수 없습니다: %s", row["id"])
            except Exception:
                state = "uncertain"
                log.exception("알림 전송 결과 불명확: %s", row["id"])
            await asyncio.to_thread(self.service.finish_event, row["id"], state)

    async def tick(self):
        await asyncio.to_thread(self.service.tick)
        await self.recover_uncertain_reminders()
        for p in await asyncio.to_thread(self.service.list, include_deleted=True):
            if (
                p.dirty
                or p.bump_job
                or any(link["source_id"] != p.message_id for link in p.linked_messages.values())
            ):
                try:
                    await self.refresh(p.id)
                except Exception:
                    log.exception("모집 정리를 다음 주기에 재시도합니다: %s", p.id)
                    await self.defer_bump(p.id)
        await self.drain()
