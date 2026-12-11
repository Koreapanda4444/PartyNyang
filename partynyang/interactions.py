from __future__ import annotations

import asyncio
import logging
import re

import discord

from .domain import Actor, RuleError, has_confirmed_teams
from .messages import jump
from .panels import acknowledge, session

log = logging.getLogger(__name__)


def actor(interaction):
    if not interaction.guild or not isinstance(interaction.user, discord.Member):
        raise RuleError("서버에서 사용하세요.")
    return Actor(
        str(interaction.user.id),
        str(interaction.guild_id),
        interaction.user.guild_permissions.administrator,
        tuple(str(r.id) for r in interaction.user.roles),
        interaction.user.guild_permissions.mention_everyone,
        tuple(str(r.id) for r in interaction.guild.roles if r.mentionable and not r.is_default()),
    )


async def reply(interaction, content=None, **kwargs):
    panel = session(interaction)
    view = kwargs.get("view")
    if panel and hasattr(view, "compose"):
        return await panel.show(interaction, view, content)
    if panel and view is None and content is not None:
        return await panel.note(interaction, content)
    kwargs.setdefault("ephemeral", True)
    kwargs.setdefault("allowed_mentions", discord.AllowedMentions.none())
    if interaction.response.is_done():
        if (
            getattr(interaction.response, "type", None)
            == discord.InteractionResponseType.deferred_channel_message
        ):
            kwargs.pop("ephemeral", None)
            return await interaction.edit_original_response(content=content, **kwargs)
        return await interaction.followup.send(content, **kwargs)
    return await interaction.response.send_message(content, **kwargs)


async def report_error(interaction, error):
    if isinstance(error, (RuleError, ValueError)):
        text = str(error) if isinstance(error, RuleError) else "입력 형식을 확인하세요."
    elif isinstance(error, discord.Forbidden):
        text = "봇 또는 사용자의 채널·역할 권한을 확인하세요."
    elif isinstance(error, discord.NotFound):
        text = "메시지, 채널 또는 사용자를 찾을 수 없습니다. 메뉴를 다시 열어 주세요."
    else:
        log.error("상호작용 실패", exc_info=(type(error), error, error.__traceback__))
        text = "처리 중 오류가 발생했습니다. 잠시 후 다시 시도하세요."
    panel = session(interaction)
    if panel:
        await panel.note(interaction, text, error=True)
    else:
        await reply(interaction, text)


async def perform(interaction, party_id, action, **args):
    await acknowledge(interaction)
    bot = interaction.client
    async with bot.presenter.locks[party_id]:
        p = await asyncio.to_thread(
            bot.service.execute, party_id, actor(interaction), action, request_id=str(interaction.id), **args
        )
    await bot.presenter.refresh(p.id)
    return p


class ActionButton(
    discord.ui.DynamicItem[discord.ui.Button], template=r"pp:(?P<party>[a-f0-9]{16}):(?P<action>[a-z_]+)"
):
    def __init__(self, party_id, action, label=None, disabled=False):
        self.party_id, self.action = party_id, action
        super().__init__(
            discord.ui.Button(label=label or action, custom_id=f"pp:{party_id}:{action}", disabled=disabled)
        )

    @classmethod
    async def from_custom_id(cls, interaction, item, match: re.Match):
        return cls(match["party"], match["action"], item.label)

    async def callback(self, interaction):
        try:
            if self.action in {"join", "leave", "ready"}:
                p = await perform(interaction, self.party_id, self.action)
                text = (
                    f"대기열 {p.waiting.index(str(interaction.user.id)) + 1}번으로 등록했습니다."
                    if str(interaction.user.id) in p.waiting
                    else "반영했습니다."
                )
                await reply(interaction, text)
            else:
                from .menus import open_party_menu

                await open_party_menu(interaction, self.party_id, self.action)
        except Exception as exc:
            await report_error(interaction, exc)


def party_view(p):
    view = discord.ui.View(timeout=None)
    for action, label, disabled in [
        ("join", "참가하기", not p.active or not p.accepting),
        ("leave", "참가 취소", not p.active),
        ("teams", "팀 편성", not p.active),
        (
            "voice",
            "통화방 입장",
            not p.active or not p.voice or ("common" not in p.voice and not has_confirmed_teams(p)),
        ),
        ("manage", "관리", not p.active),
        ("roster", "전체 명단", False),
    ]:
        view.add_item(ActionButton(p.id, action, label, disabled))
    if p.ready_active and p.active:
        view.add_item(ActionButton(p.id, "ready", "준비 완료 / 취소"))
    return view


def reminder_view(p):
    view = discord.ui.View(timeout=None)
    view.add_item(ActionButton(p.id, "join", "참가하기", not p.active or not p.accepting))
    if url := jump(p):
        view.add_item(discord.ui.Button(label="원본 모집 보기", url=url))
    return view
