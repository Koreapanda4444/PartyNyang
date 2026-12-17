from __future__ import annotations

import asyncio
import logging
import re
import uuid
from datetime import UTC, datetime

import discord

from .domain import Party, RuleError, require
from .interactions import actor, report_error
from .messages import voice_text
from .panels import acknowledge

log = logging.getLogger(__name__)


def result_payload(key, data, page=None):
    from .formation_menu import result_embed, result_pages

    p = Party.load(data["snapshot"])
    page = min(max(0, data["page"] if page is None else page), result_pages(p) - 1)
    embed = result_embed(p, page)
    if not data["active"]:
        embed.title = "팀 편성 종료"
    elif not data["valid"]:
        embed.title = "마지막 확정 팀 · 재확정 필요"
        embed.description = "참가자 또는 편성 조건이 변경되었습니다. 진행자가 다시 확정해야 합니다."
    rooms = voice_text(p, assigned_only=True)
    if rooms:
        embed.description = ((embed.description or "") + "\n\n" + rooms)[:4000]
    if data["ready_active"]:
        ready = set(data["ready"]) & set(p.targets)
        embed.description = ((embed.description or "") + f"\n\n준비 확인 {len(ready)}/{len(p.targets)}명")[
            :4096
        ]
    embed.set_footer(text=embed.footer.text + " · 편성 " + key)
    view = discord.ui.View(timeout=None)
    view.add_item(ResultButton(key, "manage", page, disabled=not data["active"]))
    if data["active"] and data["valid"] and data["ready_active"]:
        view.add_item(ResultButton(key, "ready", data["ready_round"]))
    if result_pages(p) > 1:
        view.add_item(ResultButton(key, "page", page - 1, label="이전", disabled=page == 0))
        view.add_item(ResultButton(key, "page", page + 1, label="다음", disabled=page + 1 >= result_pages(p)))
    return dict(embed=embed, view=view, allowed_mentions=discord.AllowedMentions.none())


class ResultButton(
    discord.ui.DynamicItem[discord.ui.Button],
    template=r"pn:result:(?P<kind>[sp]):(?P<id>[a-f0-9]{16}):(?P<action>manage|page|ready):(?P<page>\d+)",
):
    def __init__(self, key, action, page=0, *, label=None, disabled=False):
        self.key, self.action, self.page = key, action, max(0, page)
        super().__init__(
            discord.ui.Button(
                label=label or {"manage": "편성 관리", "ready": "준비 · 취소", "page": "페이지"}[action],
                custom_id=f"pn:result:{key}:{action}:{self.page}",
                disabled=disabled,
                style=discord.ButtonStyle.primary if action == "manage" else discord.ButtonStyle.secondary,
            )
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["kind"] + ":" + match["id"], match["action"], int(match["page"]))

    async def callback(self, i):
        try:
            await acknowledge(i)
            service = i.client.service
            data = await asyncio.to_thread(service.result, self.key, str(i.guild_id))
            require(
                str(i.message.id) == data["message_id"],
                "결과 메시지가 변경되었습니다. 최신 결과를 사용하세요.",
            )
            require(i.channel.permissions_for(i.user).view_channel, "결과 채널에 접근할 수 없습니다.")
            if self.action == "page":
                async with i.client.presenter.locks["result:" + self.key]:
                    data = await asyncio.to_thread(service.result, self.key, str(i.guild_id))
                    await i.message.edit(**result_payload(self.key, data, self.page))
                    await asyncio.to_thread(service.result_state, self.key, page=self.page)
                return
            require(data["active"], "종료된 편성입니다.")
            if self.action == "ready":
                require(
                    data["valid"] and data["ready_active"] and data["ready_round"] == self.page,
                    "준비 확인이 변경되었습니다. 최신 버튼을 사용하세요.",
                )
                if self.key.startswith("s:"):
                    await asyncio.to_thread(
                        service.formation_ready, actor(i), self.key[2:], str(i.id), self.page
                    )
                else:
                    from .interactions import perform

                    await perform(i, self.key[2:], "ready", round_id=self.page)
                await results_for(i.client).sync(self.key, channel=i.channel)
                return
            from .formation_menu import open_formation

            if self.key.startswith("s:"):
                await open_formation(i, session_id=self.key[2:])
            else:
                p = await asyncio.to_thread(service.get, self.key[2:], str(i.guild_id))
                settings = await asyncio.to_thread(service.settings, str(i.guild_id))
                service.authorize(p, actor(i), "manage", settings)
                require(p.active, "종료된 모집입니다.")
                await open_formation(i, party=p)
        except Exception as error:
            await report_error(i, error)


class ResultPresenter:
    def __init__(self, bot):
        self.bot, self.service = bot, bot.service

    async def sync(self, key, *, channel=None):
        async with self.bot.presenter.locks["result:" + key]:
            try:
                data = await asyncio.to_thread(self.service.result, key)
            except RuleError:
                return
            if not data["pending"]:
                return
            if channel is None or str(channel.id) != data["channel_id"]:
                channel = await self.bot.presenter.channel(data["channel_id"], data["snapshot"]["guild_id"])
            payload = result_payload(key, data)
            if data["message_id"]:
                try:
                    await channel.get_partial_message(int(data["message_id"])).edit(**payload)
                except discord.NotFound:
                    data = await asyncio.to_thread(
                        self.service.result_state, key, message_id=None, sending_at=None
                    )
                else:
                    await asyncio.to_thread(
                        self.service.result_state, key, expected=data["version"], pending=False
                    )
                    return
            message = None
            if data["sending_at"] is not None:
                require(
                    channel.permissions_for(channel.guild.me).read_message_history,
                    "공개 결과 복구를 위해 메시지 기록 보기 권한이 필요합니다.",
                )
                async for candidate in channel.history(
                    limit=None, after=datetime.fromtimestamp(data["sending_at"] - 60, UTC)
                ):
                    if candidate.author.id == self.bot.user.id and any(
                        embed.footer.text and embed.footer.text.endswith(" · 편성 " + key)
                        for embed in candidate.embeds
                    ):
                        message = candidate
                        break
            if message is None:
                if data["sending_at"] is None:
                    data = await asyncio.to_thread(
                        self.service.result_state,
                        key,
                        sending_at=self.service.clock(),
                        sending_nonce=uuid.uuid4().hex[:24],
                    )
                try:
                    message = await channel.send(**payload, nonce=data["sending_nonce"], enforce_nonce=True)
                except discord.HTTPException as error:
                    if 400 <= error.status < 500:
                        await asyncio.to_thread(self.service.result_state, key, sending_at=None)
                    raise
            await asyncio.to_thread(
                self.service.result_state,
                key,
                message_id=str(message.id),
                sending_at=None,
                pending=True,
            )
            latest = await asyncio.to_thread(self.service.result, key)
            await message.edit(**result_payload(key, latest))
            await asyncio.to_thread(self.service.result_state, key, expected=latest["version"], pending=False)

    async def tick(self):
        for key, data in await asyncio.to_thread(self.service.result_list, pending=True):
            try:
                await self.sync(key)
            except Exception:
                log.exception("팀 편성 공개 결과 동기화 실패: %s", key)


def results_for(bot):
    if not hasattr(bot, "team_results"):
        bot.team_results = ResultPresenter(bot)
    return bot.team_results
